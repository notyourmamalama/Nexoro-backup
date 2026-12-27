# ruff: noqa: E501, S608
"""The hosted restore drill (S8-T08), against two throwaway local PostgreSQL clusters. The target copies
the limit that matters on Supabase: ``postgres`` is NOT a superuser there."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.backup import copying
from tests.pg_support import Cluster, add_member, pg_bin, provisioned_cluster, scalar
from tools import restore_hosted as drill

BIN = pg_bin()
needs_pg = pytest.mark.skipif(BIN is None, reason="set NEXORO_IT_PG_BIN")
NEW_REF = "abcdefghijklmnopqrst"

_AUTH = """
CREATE ROLE supabase_auth_admin NOLOGIN;
CREATE SCHEMA auth AUTHORIZATION supabase_auth_admin;
CREATE TABLE auth.users (id uuid PRIMARY KEY, email text, encrypted_password text);
CREATE TABLE auth.identities (id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES auth.users(id), provider text,
  email text GENERATED ALWAYS AS (lower(provider)) STORED);
CREATE TABLE auth.sessions (id uuid PRIMARY KEY, user_id uuid);
ALTER TABLE auth.users OWNER TO supabase_auth_admin;
ALTER TABLE auth.identities OWNER TO supabase_auth_admin;
ALTER TABLE auth.users ENABLE ROW LEVEL SECURITY;
"""


def connection(cluster: Cluster) -> dict[str, Any]:
    return {"host": "127.0.0.1", "port": cluster.port, "user": "postgres", "dbname": cluster.dbname}


def supabase_like(cluster: Cluster) -> None:
    """Demote ``postgres`` to what it is on Supabase, with the same rights on ``auth``."""
    with cluster.admin(autocommit=True) as conn:
        conn.execute(_AUTH.encode())
        conn.execute("CREATE ROLE boss SUPERUSER LOGIN")
    import psycopg

    with psycopg.connect(**{**connection(cluster), "user": "boss"}, autocommit=True) as conn:
        conn.execute("ALTER ROLE postgres RENAME TO supabase_admin")
        conn.execute("CREATE ROLE postgres LOGIN CREATEROLE CREATEDB BYPASSRLS")
        conn.execute("GRANT pg_read_all_data TO postgres")
        conn.execute(f"ALTER DATABASE {cluster.dbname} OWNER TO postgres".encode())
        conn.execute("GRANT USAGE ON SCHEMA auth, extensions TO postgres WITH GRANT OPTION")
        conn.execute("GRANT ALL ON ALL TABLES IN SCHEMA auth TO postgres")


@pytest.fixture(scope="module")
def copied(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Cluster, Cluster, Path]]:
    assert BIN is not None
    out = tmp_path_factory.mktemp("copy")
    source, target = provisioned_cluster(BIN), Cluster(BIN)
    try:
        with source.admin() as conn:
            conn.execute(_AUTH.encode())
        for _ in range(2):
            member = add_member(source)
            with source.admin() as conn:
                conn.execute(
                    "INSERT INTO auth.users VALUES (%s, 'a@example.test', 'hash')", [member.user]
                )
                conn.execute(
                    "INSERT INTO auth.identities VALUES (%s, %s, 'email')", [uuid4(), member.user]
                )
                conn.execute("INSERT INTO auth.sessions VALUES (%s, %s)", [uuid4(), member.user])
        target.start()
        supabase_like(target)
        copying.dump(connection(source), BIN, out)
        accounts = (out / "accounts.sql").read_bytes()
        (out / "accounts.sql").write_bytes(accounts + b"\nSELECT 1 FROM auth.missing;\n")
        with pytest.raises(copying.DrillError, match="missing"):
            drill.restore(connection(target), BIN, out)
        (out / "accounts.sql").write_bytes(accounts)
        # a failed run leaves nothing behind, so the same command works the second time
        assert drill.restore(connection(target), BIN, out)
        yield source, target, out
    finally:
        source.stop()
        target.stop()


@needs_pg
def test_the_copy_is_complete_and_brings_accounts_but_no_sessions(copied: Any) -> None:
    source, target, _ = copied
    assert scalar(target, "SELECT rolsuper FROM pg_roles WHERE rolname = 'postgres'") is False
    for table in ("nexoro.memberships", "auth.users", "auth.identities"):
        assert scalar(target, f"SELECT count(*) FROM {table}") == 2
    assert scalar(source, "SELECT count(*) FROM auth.sessions") == 2
    assert scalar(target, "SELECT count(*) FROM auth.sessions") == 0


@needs_pg
def test_nothing_is_dropped_because_supabase_refuses_it_on_missing_tables(copied: Any) -> None:
    assert BIN is not None
    assert not re.search(rb"^DROP |^CREATE SCHEMA", drill.restore_script(BIN, copied[2]), re.M)


@needs_pg
def test_the_temporary_rights_are_taken_back_and_the_app_cannot_sign_in(copied: Any) -> None:
    _, target, _ = copied
    inherits = "SELECT count(*) FROM pg_auth_members WHERE member = 'postgres'::regrole AND roleid::regrole::text ~ '^nexoro' AND inherit_option"
    assert scalar(target, inherits) == 0
    assert (
        scalar(
            target,
            "SELECT count(*) FROM pg_auth_members WHERE roleid = 'nexoro_app'::regrole AND set_option",
        )
        == 0
    )


@needs_pg
def test_a_second_restore_is_refused_and_a_difference_is_noticed(copied: Any, capsys: Any) -> None:
    source, target, out = copied
    with pytest.raises(copying.DrillError, match="already holds"):
        drill.restore(connection(target), BIN, out)  # type: ignore[arg-type]
    before = copying.fingerprint(connection(source))
    add_member(source)
    assert not drill.compare(before, copying.fingerprint(connection(source)))
    assert "DIFFERENT" in capsys.readouterr().out


@needs_pg
def test_one_extra_grant_is_noticed(copied: Any) -> None:
    source, _, _ = copied
    before = copying.fingerprint(connection(source))
    with source.admin() as conn:
        conn.execute("GRANT SELECT ON nexoro.users TO anon")
    assert not drill.compare(before, copying.fingerprint(connection(source)))


@needs_pg
def test_sign_in_is_matched_to_the_person_s_clients(copied: Any, capsys: Any) -> None:
    _, target, _ = copied
    user = str(scalar(target, "SELECT id FROM auth.users LIMIT 1"))

    def good(*_: Any, **__: Any) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "tok-secret", "user": {"id": user}})

    def bad(*_: Any, **__: Any) -> httpx.Response:
        return httpx.Response(400, json={"error_code": "invalid_credentials", "msg": "secret"})

    args = (connection(target), "https://x.example", "key-secret", "a@example.test", "pw-secret")
    assert drill.sign_in(*args, post=good) and not drill.sign_in(*args, post=bad)
    shown = capsys.readouterr().out
    assert "invalid_credentials" in shown and "secret" not in shown


@pytest.mark.parametrize(
    "ref", ["duddzxdyknwjbxcfnhwr", "gilgovyarovgkwjxoaea", "qerahvviwqyadsipafnp", "short"]
)
def test_existing_projects_are_refused_before_any_password_is_asked(
    ref: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drill, "getpass", lambda *_: pytest.fail("asked for a password"))
    with pytest.raises(copying.DrillError):
        drill.hosted_target(ref, "aws-0-ap-southeast-2.pooler.supabase.com")


def test_a_host_outside_supabase_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drill, "getpass", lambda *_: pytest.fail("asked for a password"))
    for host in ("evil.example", "x.pooler.supabase.com.evil.example"):
        with pytest.raises(copying.DrillError):
            drill.hosted_target(NEW_REF, host)


def test_a_dump_never_lands_in_the_repository() -> None:
    with pytest.raises(copying.DrillError, match="outside"):
        copying.dump({}, Path("x"), Path(__file__).parent / "copy")


def test_the_copy_tools_use_every_connection_safety_setting_the_app_enforces() -> None:
    from app.db.engine import _ENFORCED_CONNECT_ARGS

    assert _ENFORCED_CONNECT_ARGS.keys() <= copying._ENV.keys()
