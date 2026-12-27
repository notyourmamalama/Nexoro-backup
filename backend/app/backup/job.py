# ruff: noqa: T201 - a scheduled command; its few output lines hold no data and no secret
"""The scheduled backup (S8-T10): copy, lock, store, report. One run, then exit.

    python -m app.backup.job

- Copy: ``app.backup.copying``, signed in as ``backup_reader``, which can read and never write.
- Lock: HPKE from ``cryptography`` with the PUBLIC key. Only the private key, which the owner keeps
  and no server holds, opens a copy (``tools/backup_open.py``).
- Store: Backblaze B2. Every file carries a compliance lock that no user can shorten; a key that
  could read, delete or unlock files is refused.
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
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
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
ALERT = "NEXORO_ALERT_BACKUP_URL"
PG_BIN = "NEXORO_PG_BIN"
SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
PURPOSE = b"nexoro.backup.v1"
AUTHORIZE = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"
_NEEDED = {"writeFiles", "writeFileRetentions"}
_REFUSED = {
    "bypassGovernance", "deleteBuckets", "deleteFiles", "readFiles", "writeBucketRetentions",
    "writeKeys",
}  # fmt: skip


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


def store(
    client: httpx.Client, key_id: str, key: str, name: str, data: bytes, until: datetime,
    *, wait: Callable[[float], None] = time.sleep,
) -> None:  # fmt: skip
    account = client.get(AUTHORIZE, auth=(key_id, key)).raise_for_status().json()
    api = account["apiInfo"]["storageApi"]
    can = set(api["allowed"]["capabilities"])
    buckets = api["allowed"]["buckets"] or []
    if not can >= _NEEDED or can & _REFUSED or len(buckets) != 1:
        raise DrillError(
            "the storage key must only add and lock files, in one bucket; "
            f"missing: {sorted(_NEEDED - can)}, too much: {sorted(can & _REFUSED)}, "
            f"buckets: {len(buckets)}"
        )
    checksum = hashlib.sha1(data, usedforsecurity=False).hexdigest()
    for attempt in range(1, 4):
        try:
            place = client.get(
                f"{api['apiUrl']}/b2api/v4/b2_get_upload_url",
                params={"bucketId": buckets[0]["id"]},
                headers={"Authorization": account["authorizationToken"]},
            )
            address = place.raise_for_status().json()
            reply = client.post(
                address["uploadUrl"],
                content=data,
                headers={
                    "Authorization": address["authorizationToken"],
                    "X-Bz-File-Name": name,
                    "Content-Type": "application/octet-stream",
                    "X-Bz-Content-Sha1": checksum,
                    "X-Bz-File-Retention-Mode": "compliance",
                    "X-Bz-File-Retention-Retain-Until-Timestamp": str(
                        int(until.timestamp() * 1000)
                    ),
                },
            )
            if reply.raise_for_status().json()["contentSha1"] != checksum:
                raise DrillError("the store received something else than was sent")
            return
        except httpx.HTTPError as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else 0
            if attempt == 3 or (400 <= status < 500 and status not in (401, 408, 429)):
                raise
            wait(10.0 * attempt)  # a full or slow store: a new upload address, then again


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


def run(environ: Mapping[str, str], connection: Connection, client: httpx.Client) -> str:
    public_key = X25519PublicKey.from_public_bytes(key_bytes(environ[PUBLIC_KEY]))
    now = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="nexoro-backup-") as folder:
        size = dump(connection, Path(environ[PG_BIN]), Path(folder))
        data = lock(Path(folder), public_key)
    name = f"{environ['ENVIRONMENT']}/{now:%Y-%m-%dT%H%M%SZ}.tar.hpke"
    store(client, environ[STORE_KEY_ID], environ[STORE_KEY], name, data, now + KEEP)
    return f"copied={size} stored={len(data)}"


def main(
    environ: Mapping[str, str] = os.environ,
    connect: Callable[[Mapping[str, str]], Connection] = source,
    transport: httpx.BaseTransport | None = None,
    send: Callable[[str, str], None] = post,
) -> int:
    address = ""
    try:
        address = ping_address(environ, ALERT)
        needed = (ALERT, PASSWORD, PUBLIC_KEY, STORE_KEY_ID, STORE_KEY, PG_BIN)
        missing = [name for name in needed if not environ.get(name, "").strip()]
        if missing:
            raise DrillError(f"not set: {', '.join(missing)}")
        with httpx.Client(timeout=120, transport=transport) as client:
            result = run(environ, connect(environ), client)
        ok = True
    except (DrillError, DatabaseConfigError) as refused:  # written to be safe to show
        ok, result = False, str(refused)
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
