# ruff: noqa: E501, S608
"""The automatic backup (S8-T10): a real copy by a read-only login, locked, stored in a stand-in for
Amazon S3, opened with the private key and restored into a second database."""

import base64
import hashlib
import io
import json
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError

from app.backup import copying, job
from app.backup.copying import DrillError
from tests.pg_support import Cluster, pg_bin, provisioned_cluster, scalar, wait_until
from tests.test_restore_hosted import connection, supabase_like
from tools import backup_login, backup_open
from tools import restore_hosted as drill

BIN = pg_bin()
needs_pg = pytest.mark.skipif(BIN is None, reason="set NEXORO_IT_PG_BIN")
PING = "https://watch.example/secret-address"
LOGIN_PASSWORD = "it-backup-password-0123456789-abcdef"


class Store:
    """Amazon's real client with only the network replaced. ``answers`` are the upload statuses, the
    last one repeats; ``read`` is the answer when the job tries to read its copy back."""

    def __init__(self, *answers: int, read: int = 403) -> None:
        self.answers, self.read = list(answers or (200,)), read
        self.uploads: list[Any] = []

    def __call__(self, environ: Mapping[str, str]) -> Any:
        client = job.storage(environ)
        client.meta.events.register("before-send.s3", self.answer)
        return client

    def answer(self, request: Any, **_: Any) -> AWSResponse:
        status = self.read
        if request.method == "PUT":
            self.uploads.append(request)
            status = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        body = b"" if status == 200 else b"<Error><Code>Refused</Code><Message>m</Message></Error>"
        return AWSResponse(request.url, status, {}, Raw(body))


class Raw(io.BytesIO):
    def stream(self, *_: Any, **__: Any) -> Iterator[bytes]:
        yield self.read()


def environ(public: str) -> dict[str, str]:
    return {
        "ENVIRONMENT": "staging",
        job.ALERT: PING,
        job.PASSWORD: "pw-secret",
        job.PUBLIC_KEY: public,
        job.STORE_KEY_ID: "id",
        job.STORE_KEY: "store-secret",
        job.STORE_BUCKET: "bucket-1",
        job.STORE_REGION: "ap-southeast-1",
        job.PG_BIN: str(BIN),
    }


@pytest.fixture(scope="module")
def source() -> Iterator[Cluster]:
    assert BIN is not None
    cluster = provisioned_cluster(BIN)
    try:
        supabase_like(cluster)
        with cluster.admin() as conn:
            conn.execute("RESET ROLE")
        with psycopg.connect(**{**connection(cluster), "user": "boss"}, autocommit=True) as conn:
            conn.execute("GRANT pg_read_all_data TO postgres WITH ADMIN TRUE")
            conn.execute("GRANT nexoro_owner TO boss")
        # as Supabase's ``postgres``, which is not a superuser
        with cluster.admin() as conn:
            conn.execute(backup_login.statements(LOGIN_PASSWORD).encode())
        with psycopg.connect(**{**connection(cluster), "user": "boss"}) as conn:
            for _ in range(2):
                user, tenant = uuid4(), uuid4()
                conn.execute("INSERT INTO nexoro.users (id) VALUES (%s)", [user])
                conn.execute("INSERT INTO nexoro.tenants (id) VALUES (%s)", [tenant])
                conn.execute("INSERT INTO auth.users VALUES (%s, 'a@example.test', 'hash')", [user])
                conn.execute(
                    "INSERT INTO auth.identities VALUES (%s, %s, 'email')", [uuid4(), user]
                )
            conn.execute("SET session_replication_role = replica")  # a picture without its task
            conn.execute(
                "INSERT INTO nexoro.task_pictures (id, tenant_id, task_id, number, moment, width, "
                "height, size_bytes, image) VALUES (%s, %s, %s, 1, 'seen', 1, 1, 3, 'png')",
                [uuid4(), tenant, uuid4()],
            )
        yield cluster
    finally:
        cluster.stop()


def reader(cluster: Cluster) -> dict[str, Any]:
    return {**connection(cluster), "user": job.LOGIN}


@needs_pg
def test_the_backup_login_reads_everything_and_writes_nothing(source: Cluster) -> None:
    for sql in (
        "INSERT INTO nexoro.users (id) VALUES (gen_random_uuid())",
        "DELETE FROM nexoro.tenants",
        "UPDATE auth.users SET encrypted_password = 'x'",
        "CREATE TABLE nexoro.mine (a int)",
        "SET ROLE nexoro_owner",
        "ALTER ROLE backup_reader CREATEROLE",
    ):
        with (
            psycopg.connect(**reader(source)) as conn,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            conn.execute(sql.encode())
    assert "no-select" not in copying.fingerprint(reader(source))


@needs_pg
def test_the_printed_sql_sets_the_shown_password_and_not_a_masked_one(source: Cluster) -> None:
    assert LOGIN_PASSWORD not in backup_login.statements(LOGIN_PASSWORD)
    hba = source.data / "pg_hba.conf"
    trusting = hba.read_text()
    try:
        hba.write_text(f"host all backup_reader 127.0.0.1/32 scram-sha-256\n{trusting}")
        with psycopg.connect(**{**connection(source), "user": "boss"}, autocommit=True) as boss:
            boss.execute("SELECT pg_reload_conf()")
        assert wait_until(lambda: not signs_in(source, "**********"))
        assert signs_in(source, LOGIN_PASSWORD)
    finally:
        hba.write_text(trusting)
        with psycopg.connect(**{**connection(source), "user": "boss"}, autocommit=True) as boss:
            boss.execute("SELECT pg_reload_conf()")
        assert wait_until(lambda: signs_in(source, "anything"))


def signs_in(cluster: Cluster, password: str) -> bool:
    try:
        psycopg.connect(**reader(cluster), password=password).close()
    except psycopg.OperationalError:
        return False
    return True


@needs_pg
def test_the_login_check_passes_and_notices_any_right_to_change(
    source: Cluster, capsys: Any
) -> None:
    assert BIN is not None
    assert backup_login.check(reader(source), BIN)
    boss = {**connection(source), "user": "boss"}
    for grant, undo, shown in (
        (
            "GRANT UPDATE (email) ON auth.users TO backup_reader",
            "REVOKE UPDATE (email) ON auth.users FROM backup_reader",
            "table auth.users",
        ),
        (
            "GRANT CREATE ON SCHEMA nexoro TO backup_reader",
            "REVOKE CREATE ON SCHEMA nexoro FROM backup_reader",
            "schema nexoro",
        ),
        (
            "GRANT nexoro_owner TO backup_reader",
            "REVOKE nexoro_owner FROM backup_reader",
            "member of nexoro_owner",
        ),
    ):
        with psycopg.connect(**boss, autocommit=True) as conn:
            conn.execute(grant.encode())
            try:
                assert not backup_login.check(reader(source), BIN)
            finally:
                conn.execute(undo.encode())
        assert shown in capsys.readouterr().out


@needs_pg
def test_a_stored_copy_opens_with_the_private_key_and_restores(
    source: Cluster, tmp_path: Path, capsys: Any
) -> None:
    assert BIN is not None
    secret, public = backup_open.new_key()
    store, pings = Store(), []
    code = job.main(
        environ(public),
        lambda _: reader(source),
        store,
        lambda url, body: pings.append((url, body)),
    )
    assert code == 0
    assert pings[0][0] == PING and pings[0][1].startswith("copied=")
    (upload,) = store.uploads
    sent = {
        name.lower(): value.decode() if isinstance(value, bytes) else str(value)
        for name, value in upload.headers.items()
    }
    locked = upload.body if isinstance(upload.body, bytes) else upload.body.getvalue()
    assert sent["x-amz-object-lock-mode"] == "COMPLIANCE"
    until = datetime.fromisoformat(sent["x-amz-object-lock-retain-until-date"])
    assert timedelta(days=29) < until - datetime.now(UTC) <= job.KEEP
    assert sent["x-amz-sdk-checksum-algorithm"] == "SHA256"
    assert base64.b64decode(sent["x-amz-checksum-sha256"]) == hashlib.sha256(locked).digest()
    assert "x-amz-object-lock-mode" in sent["authorization"]  # the lock is part of what is signed
    assert upload.url.startswith("https://bucket-1.s3.ap-southeast-1.amazonaws.com/staging/20")
    assert b"example.test" not in locked and b"nexoro" not in locked
    with pytest.raises(DrillError, match="does not open"):
        backup_open.open_copy(locked, backup_open.new_key()[0], tmp_path / "wrong")
    backup_open.open_copy(locked, secret, tmp_path / "copy")
    target = Cluster(BIN)
    try:
        target.start()
        supabase_like(target)
        assert drill.restore(connection(target), BIN, tmp_path / "copy")
        assert scalar(target, "SELECT count(*) FROM auth.users") == 2
        assert scalar(source, "SELECT count(*) FROM nexoro.task_pictures") == 1
        assert scalar(target, "SELECT count(*) FROM nexoro.task_pictures") == 0  # not in copies
    finally:
        target.stop()
    shown = capsys.readouterr().out
    assert not any(word in shown for word in ("secret", secret, "example.test"))


@needs_pg
def test_a_copy_is_one_moment_while_people_keep_working(source: Cluster, tmp_path: Path) -> None:
    assert BIN is not None
    stop = threading.Event()

    def work() -> None:
        with psycopg.connect(**{**connection(source), "user": "boss"}, autocommit=True) as conn:
            while not stop.is_set():
                conn.execute(
                    "WITH u AS (INSERT INTO auth.users VALUES (gen_random_uuid(), 'w@example.test', 'h') RETURNING id) "
                    "INSERT INTO nexoro.users (id) SELECT id FROM u"
                )

    before = scalar(source, "SELECT count(*) FROM nexoro.users")
    worker = threading.Thread(target=work)
    worker.start()
    try:
        copying.dump(reader(source), BIN, tmp_path)
    finally:
        stop.set()
        worker.join()
    after = scalar(source, "SELECT count(*) FROM nexoro.users")
    sql = copying.run_tool(
        BIN, "pg_restore", {}, "-a", "-t", "users", "-f", "-", str(tmp_path / "nexoro.dump")
    )
    people = sql.split(b"COPY nexoro.users", 1)[1].split(b"\\.", 1)[0].count(b"\n") - 1
    accounts = (tmp_path / "accounts.sql").read_bytes().split(b"COPY auth.users", 1)[1].split(
        b"\\.", 1
    )[0].count(b"\n") - 1
    counted = int(
        (tmp_path / "fingerprint.txt").read_text().split("l_accounts|auth.users|")[1].split("\n")[0]
    )
    # one person in the source has a sign-in account each, so all three must agree
    assert before < after and people == accounts == counted


@needs_pg
def test_a_login_that_cannot_see_the_clients_is_refused(source: Cluster, tmp_path: Path) -> None:
    assert BIN is not None
    with source.admin() as conn:
        conn.execute("ALTER ROLE backup_reader NOBYPASSRLS")
    try:
        with pytest.raises(DrillError, match="no client"):
            copying.dump(reader(source), BIN, tmp_path)
    finally:
        with source.admin() as conn:
            conn.execute("ALTER ROLE backup_reader BYPASSRLS")


def send(store: Store) -> None:
    job.store(store(environ("")), "bucket-1", "n", b"data", datetime.now(UTC))


def test_a_storage_key_that_can_read_the_copy_back_fails_the_run() -> None:
    with pytest.raises(DrillError, match="can read it"):
        send(Store(read=200))
    with pytest.raises(ClientError):
        send(Store(read=404))


def test_a_busy_store_is_tried_again_and_a_refusal_is_not(monkeypatch: Any) -> None:
    monkeypatch.setattr("botocore.endpoint.time.sleep", lambda _: None)
    busy, down, refused = Store(503, 200), Store(503), Store(403)
    send(busy)
    for store in (down, refused):
        with pytest.raises(ClientError):
            send(store)
    assert [len(s.uploads) for s in (busy, down, refused)] == [2, 3, 1]


def test_the_storage_key_may_only_add_files_and_lock_them_for_a_month() -> None:
    policy = json.loads((Path(job.__file__).parent / "backup_store_policy.json").read_text())
    allow, deny = policy["Statement"]
    assert allow["Effect"] == "Allow" and deny["Effect"] == "Deny"
    assert allow["Action"] == ["s3:PutObject", "s3:PutObjectRetention"]
    longest = deny["Condition"]["NumericGreaterThan"]["s3:object-lock-remaining-retention-days"]
    assert int(longest) == job.KEEP.days + 1


def test_a_failure_is_reported_without_details(capsys: Any) -> None:
    pings: list[tuple[str, str]] = []

    def broken(_: Any) -> Any:
        raise RuntimeError("pw-secret")

    def refused(_: Any) -> Any:
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "secret"}}, "PutObject")

    values = environ(backup_open.new_key()[1])
    assert job.main(values, refused, Store(), lambda *_: None) == 1
    assert job.main(values, broken, Store(), lambda *sent: pings.append(sent)) == 1
    assert pings == [(f"{PING}/fail", "")]
    del values[job.STORE_KEY]
    assert job.main(values, broken, Store(), lambda *sent: pings.append(sent)) == 1
    shown = capsys.readouterr().out
    assert job.STORE_KEY in shown and "RuntimeError" in shown and "secret" not in shown
    assert "the store refused: AccessDenied" in shown


def test_the_job_signs_in_as_the_read_only_login_with_the_app_s_connection_safety() -> None:
    from app.db.engine import _ENFORCED_CONNECT_ARGS

    ref = "abcdefghijklmnopqrst"
    made = job.source(
        {
            "ENVIRONMENT": "staging",
            "SUPABASE_PROJECT_REF": ref,
            "DATABASE_ADMIN_URL": f"postgresql://postgres.{ref}:unused@x.pooler.supabase.com:5432/postgres",
            "DATABASE_SSL_ROOT_CERT": "certs/supabase-staging-ca.crt",
            job.PASSWORD: "pw",
        }
    )
    assert (made["user"], made["password"]) == (f"backup_reader.{ref}", "pw")
    assert _ENFORCED_CONNECT_ARGS.items() <= made.items()
    assert "unused" not in json.dumps(made)
