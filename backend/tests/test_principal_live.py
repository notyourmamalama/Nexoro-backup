# ruff: noqa: E501, S608
# A live-database test: long SQL literals are clearer unwrapped, and every f-string SQL below only
# interpolates fixed table or column names from this file, never input.
"""DS-1 against a REAL PostgreSQL: the amended bootstrap, the migration, RLS, grants and the signed
principal context, executed.

This module is skipped unless ``NEXORO_LOCAL_PG_URL`` points at a THROWAWAY server on this machine,
for example ``postgresql://supabase_admin@127.0.0.1:55432/postgres`` (a superuser, trust
authentication). Three guards, all enforced before anything runs:

1. the host must be a loopback address (never Supabase, never any remote host);
2. the connecting role must be a superuser of that server;
3. the test only ever creates, uses and drops the database ``nexoro_ds1_test`` and the roles
   ``nexoro_*``, ``postgres``, ``anon``, ``authenticated``, ``service_role``, ``nobody_role``, which
   it removes at the end. Run it on a server that has none of them, or accept that it deletes them.

What this is NOT: a Supabase environment. Supabase's role attributes, ``extensions`` schema ACLs,
pooler and event triggers (``rls_auto_enable``) are modelled or absent. DECISIONS V11 (grant rights
on the ``extensions`` schema), V14 (event triggers) and the pooler part of V15 still need the real
project. Everything else here (V12, V13 and the grant matrix of V15) is exercised on real PostgreSQL.
"""

import os
import re
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
import pytest
from psycopg import sql as psql
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.bootstrap import RENDER_PLACEHOLDER_VERIFIER
from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.bootstrap_sql import render_bootstrap
from app.db.catalog import (
    Q_DEFAULT_ACL,
    Q_MEMBERSHIPS,
    Q_ROLES,
    Q_SCHEMA_ACL,
    check_default_privileges,
    check_memberships,
    check_roles,
    check_schemas,
)
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, OWNER_ROLES
from app.db.principal_context import ContextKey, PrincipalContextSigner
from app.db.principal_sql import downgrade_statements, upgrade_statements

URL = os.environ.get("NEXORO_LOCAL_PG_URL")
pytestmark = pytest.mark.skipif(
    not URL, reason="live PostgreSQL test: set NEXORO_LOCAL_PG_URL to a throwaway local server"
)

DB = "nexoro_ds1_test"
EXTRA_ROLES = ("postgres", "anon", "authenticated", "service_role", "nobody_role")
REJECTED = "principal context rejected"

SECRET_1 = b"live-test-signing-key-one-0000000000"  # test-only
SECRET_2 = b"live-test-signing-key-two-0000000000"
SECRET_3 = b"live-test-signing-key-three-00000000"
SECRET_WRONG = b"live-test-signing-key-wrong-00000000"

A = UUID(
    "00000000-0000-4000-8000-000000000001"
)  # owner of T1, viewer of T2, member of T3 (suspended)
B = UUID("00000000-0000-4000-8000-000000000002")  # owner of T4: someone else
ADMIN = UUID("00000000-0000-4000-8000-0000000000ff")
OFF = UUID("00000000-0000-4000-8000-000000000013")  # deactivated, still has a membership row
GHOST = UUID("00000000-0000-4000-8000-0000000000ee")  # not in the users table
T1, T2, T3, T4 = (UUID(f"00000000-0000-4000-8000-0000000000a{i}") for i in range(1, 5))


# ------------------------------------------------------------------------------ the harness


def _url(user: str | None = None, database: str | None = None) -> str:
    assert URL is not None
    parts = urlsplit(URL)
    host = parts.hostname or ""
    netloc = (
        f"{user or parts.username}@{host}:{parts.port}"
        if parts.port
        else f"{user or parts.username}@{host}"
    )
    return parts._replace(netloc=netloc, path=f"/{database or parts.path.lstrip('/')}").geturl()


def _require_loopback() -> None:
    host = urlsplit(URL or "").hostname or ""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        addresses = set()
    if not addresses or not all(a in ("127.0.0.1", "::1") for a in addresses):
        pytest.exit("NEXORO_LOCAL_PG_URL must be a loopback address; refusing to run", returncode=2)


def _run(conn: psycopg.Connection[Any], statements: list[Any]) -> None:
    for statement in statements:
        params = tuple(p.get_secret_value() for p in statement.params) or None
        conn.execute(statement.sql, params)


def _drop_everything() -> None:
    with psycopg.connect(_url(), autocommit=True) as admin:
        admin.execute(
            psql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(psql.Identifier(DB))
        )
        for role in (*ALL_NEXORO_ROLES, *EXTRA_ROLES):
            admin.execute(psql.SQL("DROP ROLE IF EXISTS {}").format(psql.Identifier(role)))


def _provision(
    *, extensions: str = "grant-option", event_sql: str = "", upgrade: bool = True
) -> psycopg.Error | None:
    """Rebuild the throwaway database: roles, pgcrypto, optional event triggers, the amended
    bootstrap, then the DS-1 upgrade. Returns the database error the upgrade raised, if any.

    ``extensions`` models who may use pgcrypto (DECISIONS V11; Supabase's ACLs are undocumented):
    ``grant-option``: nobody but ``postgres``, which may pass it on;
    ``public``: the schema and function are open to PUBLIC, ``postgres`` has no grant option;
    ``none``: only ``postgres`` holds it, WITHOUT grant option (a GRANT by it only warns).
    """
    _require_loopback()
    _drop_everything()
    with psycopg.connect(_url(), autocommit=True) as admin:
        assert admin.execute("SELECT current_setting('is_superuser')").fetchone() == ("on",)
        for role in ("anon", "authenticated", "service_role", "nobody_role"):
            admin.execute(psql.SQL("CREATE ROLE {} NOLOGIN").format(psql.Identifier(role)))
        # Supabase's ``postgres``: not a superuser, may create roles and databases, bypasses RLS.
        admin.execute("CREATE ROLE postgres LOGIN CREATEROLE CREATEDB BYPASSRLS NOSUPERUSER")
        admin.execute(psql.SQL("CREATE DATABASE {} OWNER postgres").format(psql.Identifier(DB)))
    with psycopg.connect(_url(database=DB), autocommit=True) as boot:
        boot.execute("CREATE SCHEMA extensions")
        boot.execute("CREATE EXTENSION pgcrypto SCHEMA extensions")
        hmac = "FUNCTION extensions.hmac(bytea, bytea, text)"
        if extensions == "public":
            boot.execute("GRANT USAGE ON SCHEMA extensions TO PUBLIC")
        else:
            boot.execute(f"REVOKE EXECUTE ON {hmac} FROM PUBLIC")
            option = " WITH GRANT OPTION" if extensions == "grant-option" else ""
            boot.execute(f"GRANT USAGE ON SCHEMA extensions TO postgres{option}")
            boot.execute(f"GRANT EXECUTE ON {hmac} TO postgres{option}")
        if event_sql:
            boot.execute(event_sql)
    with psycopg.connect(_url("postgres", DB)) as migrator:  # one transaction: bootstrap
        config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7"})
        _run(migrator, render_bootstrap(config, RENDER_PLACEHOLDER_VERIFIER))
    if not upgrade:
        return None
    try:
        with psycopg.connect(_url("postgres", DB)) as migrator:  # one transaction: DS-1 upgrade
            _run(migrator, upgrade_statements())
    except psycopg.Error as error:
        return error
    return None


@pytest.fixture(scope="module")
def cluster() -> Iterator[None]:
    assert _provision() is None
    seed()
    yield
    _drop_everything()


def seed() -> None:
    """Identity data and signing keys, written as the superuser (it bypasses RLS and grants)."""
    with psycopg.connect(_url(database=DB), autocommit=True) as db:
        db.execute("TRUNCATE nexoro.memberships, nexoro.tenants, nexoro.users")
        db.execute("DELETE FROM nexoro_sec.context_keys")
        for kid, secret, status in (
            ("k1", SECRET_1, "active"),
            ("k2", SECRET_2, "retiring"),
            ("k3", SECRET_3, "revoked"),
        ):
            db.execute(
                "INSERT INTO nexoro_sec.context_keys (kid, secret, status) VALUES (%s, %s, %s)",
                (kid, secret, status),
            )
        for uid, active, admin in (
            (A, True, False),
            (B, True, False),
            (ADMIN, True, True),
            (OFF, False, False),
        ):
            db.execute(
                "INSERT INTO nexoro.users (id, is_active, is_platform_admin) VALUES (%s, %s, %s)",
                (uid, active, admin),
            )
        for tid, status in ((T1, "active"), (T2, "active"), (T3, "suspended"), (T4, "active")):
            db.execute("INSERT INTO nexoro.tenants (id, status) VALUES (%s, %s)", (tid, status))
        for uid, tid, role in (
            (A, T1, "owner"),
            (A, T2, "viewer"),
            (A, T3, "member"),
            (B, T4, "owner"),
            (OFF, T1, "owner"),
        ):
            db.execute(
                "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) "
                "VALUES (%s, %s, %s, 'active')",
                (uid, tid, role),
            )


@pytest.fixture
def conn(cluster: None) -> Iterator[psycopg.Connection[Any]]:
    """A superuser session in ONE transaction that is always rolled back."""
    with psycopg.connect(_url(database=DB)) as connection:
        yield connection
        connection.rollback()


@contextmanager
def as_role(conn: psycopg.Connection[Any], role: str) -> Iterator[None]:
    """Act as ``role`` the way a login would: its identity and its (empty) search path."""
    conn.execute(psql.SQL("SET SESSION AUTHORIZATION {}").format(psql.Identifier(role)))
    conn.execute("SET search_path = ''")
    try:
        yield
    finally:
        conn.execute("RESET SESSION AUTHORIZATION")
        conn.execute("RESET search_path")


def signer(secret: bytes = SECRET_1, kid: str = "k1", offset: float = 0) -> PrincipalContextSigner:
    return PrincipalContextSigner(ContextKey(kid, secret), clock=lambda: time.time() + offset)


def txid(conn: psycopg.Connection[Any]) -> int:
    row = conn.execute("SELECT pg_catalog.txid_current()").fetchone()
    assert row is not None
    return int(row[0])


def set_context(conn: psycopg.Connection[Any], token: str | None) -> None:
    conn.execute("SELECT pg_catalog.set_config('app.ctx', %s, true)", (token if token else "",))


def principal(conn: psycopg.Connection[Any], user: UUID, **kwargs: Any) -> None:
    set_context(conn, signer(**kwargs).sign(user, txid(conn)))


def rows(conn: psycopg.Connection[Any], query: str, *params: Any) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute(query, params or None).fetchall()]


def get_user(conn: psycopg.Connection[Any], uid: UUID) -> list[tuple[Any, ...]]:
    return rows(
        conn,
        "SELECT user_id, is_active, is_platform_admin FROM nexoro_auth.get_active_user(%s)",
        uid,
    )


def resolve(conn: psycopg.Connection[Any], uid: UUID, tid: UUID) -> list[tuple[Any, ...]]:
    return rows(
        conn, "SELECT tenant_id, role FROM nexoro_auth.resolve_membership(%s, %s)", uid, tid
    )


def listing(conn: psycopg.Connection[Any], uid: UUID) -> list[tuple[Any, ...]]:
    return rows(conn, "SELECT tenant_id, role FROM nexoro_auth.list_active_memberships(%s)", uid)


def rejected(conn: psycopg.Connection[Any], call: Any) -> psycopg.errors.InsufficientPrivilege:
    with pytest.raises(psycopg.errors.InsufficientPrivilege) as raised, conn.transaction():
        call()
    return raised.value


def assert_clean(error: psycopg.Error, *secrets: str) -> None:
    diag = error.diag
    text = " ".join(
        str(x)
        for x in (
            diag.message_primary,
            diag.message_detail,
            diag.message_hint,
            diag.context,
            diag.statement_position,
        )
        if x
    )
    for secret in secrets:
        assert secret not in text


# ------------------------------------------------------------------------------ lookups work


def test_an_authorized_principal_can_look_itself_up_through_the_functions(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        assert get_user(conn, A) == [(A, True, False)]
        assert resolve(conn, A, T1) == [(T1, "owner")]
        assert resolve(conn, A, T2) == [(T2, "viewer")]
        assert listing(conn, A) == [(T1, "owner"), (T2, "viewer")]


def test_platform_admin_status_comes_from_the_stored_flag_only(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, ADMIN)
        assert get_user(conn, ADMIN) == [(ADMIN, True, True)]
        assert listing(conn, ADMIN) == []  # an admin has no tenant access by being an admin
        assert resolve(conn, ADMIN, T1) == []


def test_each_lookup_is_isolated_between_tenants(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        assert resolve(conn, A, T4) == []  # B's tenant
        assert [t for t, _ in listing(conn, A)] == [T1, T2]
    with as_role(conn, "nexoro_app"):
        principal(conn, B)  # the same transaction can switch principal: txid is the same
        assert listing(conn, B) == [(T4, "owner")]
        assert resolve(conn, B, T1) == []


def test_a_deactivated_user_and_an_unknown_user_have_no_identity_and_no_memberships(
    conn: Any,
) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, OFF)
        assert get_user(conn, OFF) == []
        assert resolve(conn, OFF, T1) == [] and listing(conn, OFF) == []
        principal(conn, GHOST)
        assert get_user(conn, GHOST) == [] and listing(conn, GHOST) == []


@pytest.mark.parametrize("status", ["pending", "suspended", "revoked"])
def test_memberships_that_are_not_active_do_not_resolve(conn: Any, status: str) -> None:
    conn.execute(
        "UPDATE nexoro.memberships SET status = %s WHERE user_id = %s AND tenant_id = %s",
        (status, A, T1),
    )
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        assert resolve(conn, A, T1) == []
        assert T1 not in [t for t, _ in listing(conn, A)]
        assert resolve(conn, A, T2) == [(T2, "viewer")]  # the others are untouched


def test_a_suspended_tenant_does_not_resolve_and_is_not_listed(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        assert resolve(conn, A, T3) == [] and T3 not in [t for t, _ in listing(conn, A)]
    conn.execute("UPDATE nexoro.tenants SET status = 'suspended' WHERE id = %s", (T1,))
    with as_role(conn, "nexoro_app"):
        assert resolve(conn, A, T1) == []


def test_removal_applies_to_the_very_next_lookup(conn: Any) -> None:
    conn.execute("DELETE FROM nexoro.memberships WHERE user_id = %s AND tenant_id = %s", (A, T2))
    conn.execute("UPDATE nexoro.users SET is_active = false WHERE id = %s", (A,))
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        assert get_user(conn, A) == [] and listing(conn, A) == []


# ------------------------------------------------------------------------------ the principal binding


def test_no_context_means_zero_rows_from_every_function(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        assert get_user(conn, A) == [] and resolve(conn, A, T1) == [] and listing(conn, A) == []
        set_context(conn, "")
        assert get_user(conn, A) == []


def test_a_context_for_one_user_cannot_be_used_to_ask_about_another(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        for call in (
            lambda: get_user(conn, ADMIN),
            lambda: get_user(conn, B),
            lambda: resolve(conn, B, T4),
            lambda: listing(conn, B),
        ):
            error = rejected(conn, call)
            assert error.diag.message_primary == REJECTED and error.sqlstate == "42501"


def _tampered(token: str) -> str:
    head, body, signature = token.split(".")
    return f"{head}.{body[:-2]}AA.{signature}"


def _bad_tokens(conn: Any) -> dict[str, str]:
    tx = txid(conn)
    return {
        "garbage": "garbage",
        "empty parts": "v1..",
        "wrong version": signer().sign(A, tx).replace("v1.", "v2.", 1),
        "tampered payload": _tampered(signer().sign(A, tx)),
        "other key": signer(SECRET_WRONG).sign(A, tx),
        "unknown kid": signer(kid="nope").sign(A, tx),
        "revoked kid": signer(SECRET_3, "k3").sign(A, tx),
        "wrong transaction": signer().sign(A, tx + 1),
        "expired": signer(offset=-3600).sign(A, tx),
        "too far ahead": signer(offset=3600).sign(A, tx),
    }


def test_every_invalid_context_is_refused_with_one_fixed_message(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        for name, token in _bad_tokens(conn).items():
            set_context(conn, token)
            for call in (
                lambda: get_user(conn, A),
                lambda: resolve(conn, A, T1),
                lambda: listing(conn, A),
            ):
                error = rejected(conn, call)
                assert error.sqlstate == "42501", name
                assert error.diag.message_primary == REJECTED, name
                assert error.diag.message_detail is None and error.diag.message_hint is None
                assert_clean(error, token, SECRET_1.decode(), SECRET_WRONG.decode())


def test_a_token_from_another_transaction_is_useless(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        old = signer().sign(A, txid(conn))
    conn.commit()  # a new transaction starts: a new txid
    with as_role(conn, "nexoro_app"):
        set_context(conn, old)
        rejected(conn, lambda: get_user(conn, A))


def test_a_retiring_key_still_verifies_and_a_tenant_style_token_is_not_a_principal(
    conn: Any,
) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A, secret=SECRET_2, kid="k2")
        assert get_user(conn, A) == [(A, True, False)]
        import base64
        import hashlib
        import hmac
        import json

        def b64(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

        payload = {
            "exp": int(time.time()) + 30,
            "kid": "k1",
            "kind": "tenant",
            "txid": str(txid(conn)),
            "user_id": str(A),
        }
        body = b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        message = f"v1.{body}"
        forged = f"{message}.{b64(hmac.new(SECRET_1, message.encode(), hashlib.sha256).digest())}"
        set_context(conn, forged)  # correct signature and transaction; wrong ``kind``
        rejected(conn, lambda: get_user(conn, A))


def test_a_raw_unsigned_user_setting_gives_nothing(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        conn.execute("SELECT pg_catalog.set_config('app.user_id', %s, true)", (str(A),))
        assert get_user(conn, A) == [] and listing(conn, A) == []  # S2: placeholders prove nothing


# ------------------------------------------------------------------------------ grants


@pytest.mark.parametrize(
    "role",
    [
        "anon",
        "authenticated",
        "service_role",
        "nobody_role",
        "nexoro_owner",
        "nexoro_sec_owner",
        "nexoro_admin_definer",
    ],
)
def test_nobody_but_the_application_role_can_execute_the_lookups(conn: Any, role: str) -> None:
    with as_role(conn, role):
        principal(conn, A)
        for call in (
            lambda: get_user(conn, A),
            lambda: resolve(conn, A, T1),
            lambda: listing(conn, A),
        ):
            error = rejected(conn, call)
            assert "permission denied" in (error.diag.message_primary or "")


def test_the_application_role_cannot_reach_the_tables_the_keys_or_the_verifier(conn: Any) -> None:
    with as_role(conn, "nexoro_app"):
        principal(conn, A)
        for query in (
            "SELECT * FROM nexoro.users",
            "SELECT id FROM nexoro.users",
            "SELECT * FROM nexoro.memberships",
            "SELECT * FROM nexoro.tenants",
            "SELECT * FROM nexoro_sec.context_keys",
            "SELECT nexoro_sec.verified_principal()",
            "INSERT INTO nexoro.users (id) VALUES (gen_random_uuid())",
            "UPDATE nexoro.users SET is_platform_admin = true",
            "DELETE FROM nexoro.memberships",
            "SET ROLE nexoro_auth_definer",
            "SET ROLE nexoro_sec_owner",
        ):
            error = rejected(conn, lambda q=query: conn.execute(q))
            assert "permission denied" in (error.diag.message_primary or ""), query


# ------------------------------------------------------------------------------ RLS and recursion


def test_the_lookup_role_sees_only_the_verified_principals_rows(conn: Any) -> None:
    with as_role(conn, "nexoro_auth_definer"):
        principal(conn, A)
        assert rows(conn, "SELECT id FROM nexoro.users") == [(A,)]
        assert sorted(rows(conn, "SELECT user_id, tenant_id FROM nexoro.memberships")) == sorted(
            [(A, T1), (A, T2), (A, T3)]
        )
        assert {r[0] for r in rows(conn, "SELECT id FROM nexoro.tenants")} == {T1, T2, T3}
        principal(conn, B)
        assert rows(conn, "SELECT id FROM nexoro.users") == [(B,)]
        assert rows(conn, "SELECT id FROM nexoro.tenants") == [(T4,)]


def test_the_lookup_role_sees_nothing_without_a_context_and_fails_on_an_invalid_one(
    conn: Any,
) -> None:
    with as_role(conn, "nexoro_auth_definer"):
        for table in ("nexoro.users", "nexoro.memberships", "nexoro.tenants"):
            assert rows(conn, f"SELECT count(*) FROM {table}") == [(0,)]
        set_context(conn, "v1.garbage.garbage")
        for column, table in (
            ("id", "nexoro.users"),
            ("user_id", "nexoro.memberships"),
            ("id", "nexoro.tenants"),
        ):
            error = rejected(conn, lambda c=column, t=table: conn.execute(f"SELECT {c} FROM {t}"))
            assert error.diag.message_primary == REJECTED


def test_the_policies_do_not_recurse_when_the_three_tables_are_joined(conn: Any) -> None:
    with as_role(conn, "nexoro_auth_definer"):
        principal(conn, A)
        joined = rows(
            conn,
            "SELECT t.id, m.role FROM nexoro.tenants t JOIN nexoro.memberships m ON m.tenant_id = t.id "
            "JOIN nexoro.users u ON u.id = m.user_id ORDER BY t.id",
        )
        assert [r[0] for r in joined] == [T1, T2, T3]


def test_the_lookup_role_is_read_only_and_limited_to_the_columns_it_returns(conn: Any) -> None:
    with as_role(conn, "nexoro_auth_definer"):
        principal(conn, A)
        for query in (
            "SELECT created_at FROM nexoro.users",
            "SELECT * FROM nexoro.users",
            "INSERT INTO nexoro.users (id) VALUES (gen_random_uuid())",
            "UPDATE nexoro.users SET is_platform_admin = true",
            "DELETE FROM nexoro.memberships",
            "SELECT * FROM nexoro_sec.context_keys",
        ):
            error = rejected(conn, lambda q=query: conn.execute(q))
            assert "permission denied" in (error.diag.message_primary or ""), query


def test_the_table_owner_is_subject_to_force_rls_and_sees_nothing(conn: Any) -> None:
    with as_role(conn, "nexoro_owner"):
        principal(conn, A)
        for table in ("nexoro.users", "nexoro.memberships", "nexoro.tenants"):
            assert rows(conn, f"SELECT count(*) FROM {table}") == [(0,)]


# ------------------------------------------------------------------------------ catalog (V15)


def test_the_catalog_matches_the_design(conn: Any) -> None:
    def one(query: str) -> Any:
        row = conn.execute(query).fetchone()
        return row[0]

    for name in (
        "nexoro_auth.get_active_user",
        "nexoro_auth.resolve_membership",
        "nexoro_auth.list_active_memberships",
        "nexoro_sec.verified_principal",
    ):
        row = conn.execute(
            "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.proconfig FROM pg_proc p "
            "WHERE p.oid = ANY(SELECT oid FROM pg_proc WHERE pronamespace::regnamespace::text || '.' || proname = %s)",
            (name,),
        ).fetchone()
        owner = "nexoro_sec_owner" if name.startswith("nexoro_sec") else "nexoro_auth_definer"
        assert row == (True, owner, ["search_path=pg_catalog, pg_temp"]), name
    execute = {
        (role, fn): conn.execute(
            "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, fn)
        ).fetchone()[0]
        for role in (
            "nexoro_app",
            "anon",
            "authenticated",
            "service_role",
            "nobody_role",
            "nexoro_owner",
        )
        for fn in (
            "nexoro_auth.get_active_user(uuid)",
            "nexoro_auth.resolve_membership(uuid, uuid)",
            "nexoro_auth.list_active_memberships(uuid)",
            "nexoro_sec.verified_principal()",
        )
    }
    for (role, fn), allowed in execute.items():
        assert allowed == (role == "nexoro_app" and fn.startswith("nexoro_auth")), (role, fn)
    assert conn.execute(
        "SELECT has_function_privilege('nexoro_auth_definer', 'nexoro_sec.verified_principal()', 'EXECUTE')"
    ).fetchone()[0]
    for table in (
        "nexoro.users",
        "nexoro.tenants",
        "nexoro.memberships",
        "nexoro_sec.context_keys",
    ):
        for privilege in (
            "SELECT",
            "INSERT",
            "UPDATE",
            "DELETE",
            "TRUNCATE",
            "REFERENCES",
            "TRIGGER",
        ):
            assert not conn.execute(
                "SELECT has_table_privilege('nexoro_app', %s, %s)", (table, privilege)
            ).fetchone()[0]
    for table in ("nexoro.users", "nexoro.tenants", "nexoro.memberships"):
        assert conn.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            (table,),
        ).fetchone() == (True, True)
    policies = conn.execute(
        "SELECT tablename, cmd, roles FROM pg_policies WHERE schemaname = 'nexoro' ORDER BY tablename"
    ).fetchall()
    assert policies == [
        ("memberships", "SELECT", ["nexoro_auth_definer"]),
        ("tenants", "SELECT", ["nexoro_auth_definer"]),
        ("users", "SELECT", ["nexoro_auth_definer"]),
    ]
    # The temporary grants for creating the policies are gone.
    assert not one("SELECT has_schema_privilege('nexoro_owner', 'nexoro_sec', 'USAGE')")
    assert not one(
        "SELECT has_function_privilege('nexoro_owner', 'nexoro_sec.verified_principal()', 'EXECUTE')"
    )
    assert one("SELECT has_schema_privilege('nexoro_sec_owner', 'extensions', 'USAGE')")


def test_the_phase_1_catalog_checks_pass_on_the_bootstrapped_server(conn: Any) -> None:
    names = list(ALL_NEXORO_ROLES)
    config_limit = 7

    def dict_rows(query: str, *params: Any) -> list[dict[str, Any]]:
        cur = conn.execute(query, params or None)
        keys = [c.name for c in cur.description]
        return [dict(zip(keys, r, strict=True)) for r in cur.fetchall()]

    results = [
        *check_roles(dict_rows(Q_ROLES, names), config_limit),
        *check_memberships(dict_rows(Q_MEMBERSHIPS, names, names)),
        *check_schemas(dict_rows(Q_SCHEMA_ACL, list(ALL_NEXORO_SCHEMAS))),
        *check_default_privileges(dict_rows(Q_DEFAULT_ACL, list(OWNER_ROLES))),
    ]
    failed = [(r.name, r.detail) for r in results if not r.passed]
    assert failed == []


# ------------------------------------------------------------------------------ the Python path


def _engine(role: str = "nexoro_app") -> Engine:
    assert URL is not None
    parts = urlsplit(_url(database=DB))
    url = f"postgresql+psycopg://{parts.netloc}{parts.path}"
    return create_engine(url, connect_args={"options": f"-c role={role} -c search_path="})


def test_the_python_directories_work_end_to_end_on_the_real_functions(cluster: None) -> None:
    engine = _engine()
    users = PostgresUserDirectory(engine, signer())
    memberships = PostgresMembershipDirectory(engine, signer())
    record = users.get_active(A)
    assert record is not None and record.user_id == A and not record.is_platform_admin
    assert users.get_active(OFF) is None and users.get_active(GHOST) is None
    scope = memberships.resolve(A, T1)
    assert scope is not None and scope.role == "owner" and scope.tenant_id == T1
    assert memberships.resolve(A, T4) is None and memberships.resolve(A, T3) is None
    assert [s.tenant_id for s in memberships.list_active(A)] == [T1, T2]
    engine.dispose()


def test_the_wiring_factory_and_the_http_app_work_on_the_real_database(cluster: None) -> None:
    """``load_context_key`` -> ``build_directories`` -> ``create_app(directories=...)``, end to end,
    with the key read from a mapping and the real functions behind it."""
    import base64

    from fastapi.testclient import TestClient

    from app.api import deps
    from app.core.config import Settings
    from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE, build_directories, load_context_key
    from app.main import create_app
    from tests.rbac_support import FakeTokenVerifier

    key = load_context_key(
        {KEY_ID_VARIABLE: "k1", KEY_VARIABLE: base64.urlsafe_b64encode(SECRET_1).decode()}
    )
    assert key is not None
    engine = _engine()
    app = create_app(
        Settings(_env_file=None, environment="test"), directories=build_directories(engine, key)
    )
    verifier = FakeTokenVerifier()
    app.dependency_overrides[deps.get_token_verifier] = lambda: verifier
    client = TestClient(app)

    def get(path: str, user: UUID) -> Any:
        return client.get(path, headers={"Authorization": f"Bearer {verifier.issue(user)}"})

    assert get("/api/v1/me", A).status_code == 200
    assert get(f"/api/v1/client/tenants/{T1}/me", A).json()["role"] == "owner"
    assert get(f"/api/v1/client/tenants/{T4}/me", A).status_code == 404  # another tenant
    assert get(f"/api/v1/client/tenants/{T3}/me", A).status_code == 404  # suspended tenant
    assert get("/api/v1/admin/me", A).status_code == 403
    assert get("/api/v1/admin/me", ADMIN).status_code == 200
    assert get(f"/api/v1/client/tenants/{T1}/me", ADMIN).status_code == 404  # no bypass
    assert get("/api/v1/me", OFF).status_code == 401  # deactivated
    engine.dispose()


def test_a_wrong_or_revoked_key_fails_closed_as_a_503_not_a_denial(cluster: None) -> None:
    engine = _engine()
    for bad in (signer(SECRET_WRONG), signer(SECRET_3, "k3"), signer(offset=-3600)):
        users = PostgresUserDirectory(engine, bad)
        with pytest.raises(InfrastructureUnavailableError) as raised:
            users.get_active(A)
        assert raised.value.reason is InfrastructureReason.PRINCIPAL_REJECTED
    engine.dispose()


def test_the_error_the_python_layer_raises_carries_no_database_text(cluster: None) -> None:
    engine = _engine()
    with pytest.raises(InfrastructureUnavailableError) as raised:
        PostgresUserDirectory(engine, signer(SECRET_WRONG)).get_active(A)
    text = str(raised.value) + repr(raised.value)
    assert not re.search(r"nexoro_|42501|permission|principal|SELECT", text, re.I)
    engine.dispose()


# ------------------------------------------------------------------------------ rollback (last)


def _objects(conn: Any) -> dict[str, int]:
    query = (
        "SELECT (SELECT count(*) FROM pg_class WHERE relnamespace IN ('nexoro'::regnamespace, 'nexoro_sec'::regnamespace) AND relkind = 'r'),"
        "       (SELECT count(*) FROM pg_proc WHERE pronamespace IN ('nexoro_sec'::regnamespace, 'nexoro_auth'::regnamespace)),"
        "       (SELECT count(*) FROM pg_policy)"
    )
    tables, functions, policies = conn.execute(query).fetchone()
    return {"tables": tables, "functions": functions, "policies": policies}


def test_zz_rollback_refuses_while_data_exists_then_reverses_and_reapplies(cluster: None) -> None:
    designed = {"tables": 4, "functions": 4, "policies": 3}
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == designed
    # 1. With data present the rollback refuses, and the failed transaction changes nothing.
    with pytest.raises(psycopg.errors.RaiseException) as refused:
        with psycopg.connect(_url("postgres", DB)) as migrator:
            _run(migrator, downgrade_statements())
    assert "rollback refused" in (refused.value.diag.message_primary or "")
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == designed
        assert probe.execute(
            "SELECT relforcerowsecurity FROM pg_class WHERE oid = 'nexoro.users'::regclass"
        ).fetchone() == (True,)
    # 2. Remove the data and the keys: the rollback runs and removes everything it created.
    with psycopg.connect(_url(database=DB), autocommit=True) as admin:
        admin.execute("TRUNCATE nexoro.memberships, nexoro.tenants, nexoro.users")
        admin.execute("DELETE FROM nexoro_sec.context_keys")
    with psycopg.connect(_url("postgres", DB)) as migrator:
        _run(migrator, downgrade_statements())
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == {"tables": 0, "functions": 0, "policies": 0}
        assert probe.execute(
            "SELECT has_schema_privilege('nexoro_sec_owner', 'extensions', 'USAGE')"
        ).fetchone() == (False,)
        assert probe.execute(
            "SELECT has_function_privilege('nexoro_sec_owner', 'extensions.hmac(bytea, bytea, text)', 'EXECUTE')"
        ).fetchone() == (False,)
    # 3. It can be applied again, and the lookups work again.
    with psycopg.connect(_url("postgres", DB)) as migrator:
        _run(migrator, upgrade_statements())
    seed()
    engine = _engine()
    try:
        assert PostgresUserDirectory(engine, signer()).get_active(A) is not None
    finally:
        engine.dispose()


# ------------------------------------------------------------------------------ Supabase scenarios
# Everything below REBUILDS the database (so it runs after the tests above) and MODELS what Supabase
# may look like. A pass here is evidence about the migration's behavior under that model, not
# evidence about Supabase. The real facts are the UNKNOWN rows of DS1_SUPABASE_COMPATIBILITY.md.

DOCUMENTED_RLS_AUTO_ENABLE = """
CREATE FUNCTION public.rls_auto_enable() RETURNS event_trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE cmd record;
BEGIN
  FOR cmd IN SELECT * FROM pg_event_trigger_ddl_commands()
    WHERE command_tag IN ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
      AND object_type IN ('table', 'partitioned table')
  LOOP
    IF cmd.schema_name IN ('public') THEN
      EXECUTE format('alter table if exists %s enable row level security', cmd.object_identity);
    ELSE
      RAISE LOG 'rls_auto_enable: skip %', cmd.object_identity;
    END IF;
  END LOOP;
END $fn$;
ALTER FUNCTION public.rls_auto_enable() OWNER TO postgres;
CREATE EVENT TRIGGER ensure_rls ON ddl_command_end
  WHEN TAG IN ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
  EXECUTE FUNCTION public.rls_auto_enable();
"""

EVERY_SCHEMA_RLS_AUTO_ENABLE = DOCUMENTED_RLS_AUTO_ENABLE.replace(
    "IF cmd.schema_name IN ('public') THEN", "IF cmd.schema_name NOT IN ('pg_catalog') THEN"
)

WATCH_TRIGGERS = """
CREATE FUNCTION extensions.watch_ddl() RETURNS event_trigger LANGUAGE plpgsql
SET search_path = '' AS $fn$
DECLARE cmd record;
BEGIN
  FOR cmd IN SELECT * FROM pg_catalog.pg_event_trigger_ddl_commands() LOOP PERFORM 1; END LOOP;
END $fn$;
CREATE FUNCTION extensions.watch_drop() RETURNS event_trigger LANGUAGE plpgsql
SET search_path = '' AS $fn$
DECLARE obj record;
BEGIN
  FOR obj IN SELECT * FROM pg_catalog.pg_event_trigger_dropped_objects() LOOP PERFORM 1; END LOOP;
END $fn$;
CREATE EVENT TRIGGER pgrst_ddl_watch ON ddl_command_end EXECUTE FUNCTION extensions.watch_ddl();
CREATE EVENT TRIGGER pgrst_drop_watch ON sql_drop EXECUTE FUNCTION extensions.watch_drop();
"""


def _designed(error: psycopg.Error | None) -> None:
    assert error is None, error
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == {"tables": 4, "functions": 4, "policies": 3}
        for table in ("nexoro.users", "nexoro.tenants", "nexoro.memberships"):
            assert probe.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
                (table,),
            ).fetchone() == (True, True)


def test_zz_pgcrypto_open_to_public_without_grant_option_still_works(cluster: None) -> None:
    """V11, case 2: the GRANT only warns, yet access exists through PUBLIC, and the check passes."""
    _designed(_provision(extensions="public"))


def test_zz_pgcrypto_without_any_way_to_pass_it_on_fails_closed_and_clearly(cluster: None) -> None:
    """V11, case 3: ``postgres`` holds hmac but cannot grant it. PostgreSQL only WARNS and carries
    on; the effective-privilege check turns that into a clear failure and rolls everything back."""
    error = _provision(extensions="none")
    assert isinstance(error, psycopg.errors.RaiseException)
    assert "cannot use pgcrypto hmac" in (error.diag.message_primary or "")
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == {"tables": 0, "functions": 0, "policies": 0}


def test_zz_the_documented_rls_auto_enable_example_does_not_disturb_the_migration(
    cluster: None,
) -> None:
    """V14 under the DOCUMENTED form of the trigger (public schema only, ENABLE only)."""
    _designed(_provision(event_sql=DOCUMENTED_RLS_AUTO_ENABLE))
    with psycopg.connect(_url("postgres", DB)) as postgres:  # the trigger itself is live
        postgres.execute("CREATE TABLE public.canary (id int)")
        assert postgres.execute(
            "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.canary'::regclass"
        ).fetchone() == (True,)


def test_zz_a_trigger_acting_on_every_schema_would_abort_the_migration_but_leave_nothing(
    cluster: None,
) -> None:
    """V14, the risk: if the real ``rls_auto_enable`` also acts on non-public schemas, it runs as
    ``postgres``, which has neither USAGE on ``nexoro_sec`` nor ownership through ``nexoro_owner``
    (``INHERIT FALSE``), so its ALTER TABLE fails inside the trigger and aborts the CREATE TABLE.
    The migration then fails closed with nothing left behind. This models the risk; the real
    function body is the open question (compatibility row 8)."""
    error = _provision(event_sql=EVERY_SCHEMA_RLS_AUTO_ENABLE)
    assert isinstance(error, psycopg.errors.InsufficientPrivilege)
    assert "rls_auto_enable" in (error.diag.context or "")  # it was the trigger that refused
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == {"tables": 0, "functions": 0, "policies": 0}


def test_zz_all_command_watch_triggers_do_not_block_the_upgrade_or_the_rollback(
    cluster: None,
) -> None:
    """V14/V15 model of ``pgrst_ddl_watch`` (every ddl_command_end) and ``pgrst_drop_watch``
    (every sql_drop) with ``search_path = ''``: the upgrade and the rollback both run."""
    _designed(_provision(event_sql=WATCH_TRIGGERS))
    with psycopg.connect(_url("postgres", DB)) as migrator:  # no data, so the rollback may run
        _run(migrator, downgrade_statements())
    with psycopg.connect(_url(database=DB)) as probe:
        assert _objects(probe) == {"tables": 0, "functions": 0, "policies": 0}
