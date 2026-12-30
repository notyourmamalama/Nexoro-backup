# ruff: noqa: T201 - a scheduled command; its few output lines hold no data and no secret
"""The scheduled backup (S8-T10): copy, lock, store, report. One run, then exit.

    python -m app.backup.job

- Copy: ``app.backup.copying``, signed in as ``backup_reader``, which can read and never write.
- Lock: HPKE from ``cryptography`` with the PUBLIC key. Only the private key, which the owner keeps
  and no server holds, opens a copy (``tools/backup_open.py``).
- Store: Amazon S3. Every file carries a compliance lock that no user can shorten. A key that can
  read the copy back fails the run; its other limits are in ``backup_store_policy.json``.
- Report: the watcher hears of success and of failure, and notices when nothing is heard.

shortcut: the copy is locked in memory; at about 100 MB move to a bigger instance or a stream.
"""

import base64
import binascii
import hashlib
import io
import os
import sys
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.session import get_session
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from app.backup.copying import FILES, Connection, DrillError, dump
from app.core.env_files import BACKEND_DIR
from app.db.engine import check_libpq_environment, connect_args
from app.db.errors import DatabaseConfigError
from app.db.settings import DATABASE_SETTING_KEYS, database_settings_from_mapping
from app.db.url import build_admin_url
from app.monitoring.alerts import ping_address, post

LOGIN = "backup_reader"
KEEP = timedelta(days=30)
PASSWORD, PUBLIC_KEY = "NEXORO_BACKUP_DB_PASSWORD", "NEXORO_BACKUP_PUBLIC_KEY"  # noqa: S105 - names
STORE_KEY_ID, STORE_KEY = "NEXORO_BACKUP_STORE_KEY_ID", "NEXORO_BACKUP_STORE_KEY"
STORE_BUCKET, STORE_REGION = "NEXORO_BACKUP_STORE_BUCKET", "NEXORO_BACKUP_STORE_REGION"
ALERT = "NEXORO_ALERT_BACKUP_URL"
PG_BIN = "NEXORO_PG_BIN"
SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
PURPOSE = b"nexoro.backup.v1"


def key_bytes(text: str) -> bytes:
    """32 bytes from base64url. The error never repeats what was typed."""
    try:
        value = base64.b64decode(text.strip(), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        value = b""
    if len(value) != 32:
        raise DrillError("the backup key is not base64url of exactly 32 bytes")
    return value


def lock(folder: Path, public_key: X25519PublicKey) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        for name in FILES:
            tar.add(folder / name, arcname=name)
    return SUITE.encrypt(packed.getvalue(), public_key, info=PURPOSE)


def storage(environ: Mapping[str, str]) -> Any:
    """Amazon's own client: it signs every request and tries again when the store is busy."""
    return get_session().create_client(
        "s3",
        region_name=environ[STORE_REGION],
        aws_access_key_id=environ[STORE_KEY_ID],
        aws_secret_access_key=environ[STORE_KEY],
        config=Config(
            connect_timeout=20,
            read_timeout=120,
            retries={"mode": "standard", "total_max_attempts": 3},
        ),
    )


def store(client: Any, bucket: str, name: str, data: bytes, until: datetime) -> None:
    client.put_object(
        Bucket=bucket,
        Key=name,
        Body=data,
        ContentType="application/octet-stream",
        # the store refuses the file when what arrives differs
        ChecksumAlgorithm="SHA256",
        ChecksumSHA256=base64.b64encode(hashlib.sha256(data).digest()).decode(),
        ObjectLockMode="COMPLIANCE",
        ObjectLockRetainUntilDate=until,
    )
    try:
        client.get_object(Bucket=bucket, Key=name)
    except ClientError as refused:
        if refused.response["ResponseMetadata"]["HTTPStatusCode"] == 403:
            return
        raise
    raise DrillError("the copy is stored, but the storage key can read it: use an add-only key")


def source(environ: Mapping[str, str]) -> Connection:
    """The same project, pooler and verified TLS as the application, as the read-only login."""
    check_libpq_environment(environ)
    settings = database_settings_from_mapping(
        {name: environ[name] for name in DATABASE_SETTING_KEYS if name in environ}
    )
    admin = build_admin_url(settings)
    return {
        **connect_args(settings, BACKEND_DIR),
        "host": admin.host,
        "port": admin.port,
        "dbname": admin.database,
        "user": f"{LOGIN}.{settings.supabase_project_ref}",
        "password": environ[PASSWORD],
    }


def run(environ: Mapping[str, str], connection: Connection, client: Any) -> str:
    public_key = X25519PublicKey.from_public_bytes(key_bytes(environ[PUBLIC_KEY]))
    now = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="nexoro-backup-") as folder:
        size = dump(connection, Path(environ[PG_BIN]), Path(folder))
        data = lock(Path(folder), public_key)
    name = f"{environ['ENVIRONMENT']}/{now:%Y-%m-%dT%H%M%SZ}.tar.hpke"
    store(client, environ[STORE_BUCKET], name, data, now + KEEP)
    return f"copied={size} stored={len(data)}"


def main(
    environ: Mapping[str, str] = os.environ,
    connect: Callable[[Mapping[str, str]], Connection] = source,
    open_store: Callable[[Mapping[str, str]], Any] = storage,
    send: Callable[[str, str], None] = post,
) -> int:
    address = ""
    try:
        address = ping_address(environ, ALERT)
        needed = (
            ALERT, PASSWORD, PUBLIC_KEY, PG_BIN,
            STORE_KEY_ID, STORE_KEY, STORE_BUCKET, STORE_REGION,
        )  # fmt: skip
        missing = [name for name in needed if not environ.get(name, "").strip()]
        if missing:
            raise DrillError(f"not set: {', '.join(missing)}")
        result = run(environ, connect(environ), open_store(environ))
        ok = True
    except (DrillError, DatabaseConfigError) as refused:  # written to be safe to show
        ok, result = False, str(refused)
    except ClientError as refused:  # only Amazon's short code: the message can name the account
        ok, result = False, f"the store refused: {refused.response['Error']['Code']}"
    except Exception as error:  # the message could quote an address, a row or a password
        ok, result = False, type(error).__name__
    print(f"backup {'stored' if ok else 'FAILED'}: {result}")
    if address:
        try:
            # a failure sends no reason: it stays in the job's own log
            send(address if ok else f"{address}/fail", result if ok else "")
        except Exception:
            print("the watcher was not reached")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
