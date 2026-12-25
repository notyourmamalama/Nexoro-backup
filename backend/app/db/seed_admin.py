# ruff: noqa: S608, E501
# S608: every interpolated value is a module constant or a validated UUID. E501: fixed SQL text.
"""Seed the FIRST platform administrator on STAGING, once (S8-T04, ``docs/S8-T04_SEED_ADMIN_DESIGN.md``).

    python -m app.db.seed_admin render --user-id <uuid>
    python -m app.db.seed_admin apply  --user-id <uuid> --confirm-ref <staging project ref>

Why it exists. Every way to create a workspace needs an existing active platform admin, and nothing in
the database can create the first one: ``nexoro.users`` has FORCE RLS, its only INSERT policy belongs to
the tenant-creation function (id only), and ``rl1_users_update`` forbids every update. This tool writes
that one row, plus one audit row, and nothing else.

How. The same pattern the migrations use: ``SET LOCAL ROLE nexoro_owner`` in ONE transaction through
``bootstrap._run_in_transaction`` (so the T9 hook gate runs first and nothing commits on any failure).
FORCE RLS is switched off on ``users`` and ``audit_logs`` only inside that transaction (the table lock is
held to commit, so no other session sees them unforced), the two rows are inserted, FORCE RLS is
switched back on, and the post-conditions are asserted. No policy, grant or function is created or changed.

Guards: staging only (there is no ``--env``; the test project is unreachable here), ``--confirm-ref`` must
be the staging project ref, ``render`` connects to nothing, and the transaction refuses if any platform admin
already exists or the user row exists (once only; it never promotes or demotes an existing user). The audit
row is part of the transaction: if it cannot be written, nothing is. It cannot know whether the user exists
in the sign-in provider.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from app.admin.tenant_sql import AUDIT
from app.core.env_files import BACKEND_DIR, EnvFileMissingError
from app.db.bootstrap import (
    BootstrapError,
    EngineFactory,
    Resolve,
    _engine_kwargs,
    _run_in_transaction,
)
from app.db.bootstrap_sql import Statement
from app.db.engine import create_admin_engine
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.migrate import HEAD, _authorized_settings, precheck_for_apply
from app.db.names import OWNER_ROLE
from app.db.principal_sql import _USERS

FUNCTION: str = "seed_first_platform_admin"
POLICIES_KEY = (
    "nexoro.seed_policies"  # transaction-local setting holding the policy list before the change
)
_TABLES = f"('{_USERS.split('.')[-1]}', '{AUDIT.split('.')[-1]}')"
_POLICY_LIST = (
    "(SELECT COALESCE(pg_catalog.string_agg(p.tablename || '.' || p.policyname, ',' ORDER BY p.tablename, p.policyname), '') "
    f"FROM pg_catalog.pg_policies AS p WHERE p.schemaname = 'nexoro' AND p.tablename IN {_TABLES})"
)


def _s(label: str, sql: str) -> Statement:
    return Statement(label, sql)


def _do(label: str, body: str) -> Statement:
    return _s(label, f"DO $seed$\nBEGIN\n{body}\nEND\n$seed$")


def seed_statements(user: UUID) -> list[Statement]:
    """The whole write, in order. ``user`` is a parsed UUID, so only hex digits and hyphens are rendered."""
    u = f"'{user}'::uuid"
    return [
        _s(f"act as {OWNER_ROLE}", f"SET LOCAL ROLE {OWNER_ROLE}"),
        _s(
            "remember the policies on the two tables",
            f"SELECT pg_catalog.set_config('{POLICIES_KEY}', {_POLICY_LIST}, true)",
        ),
        _s(
            "users: leave FORCE RLS off until commit",
            f"ALTER TABLE {_USERS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s(
            "audit log: leave FORCE RLS off until commit",
            f"ALTER TABLE {AUDIT} NO FORCE ROW LEVEL SECURITY",
        ),
        _do(
            "refuse if a platform admin already exists",
            f"IF EXISTS (SELECT 1 FROM {_USERS} WHERE is_platform_admin) THEN RAISE EXCEPTION 'a platform admin already exists' USING ERRCODE = '42501'; END IF;",
        ),
        _do(
            "refuse if the user row already exists",
            f"IF EXISTS (SELECT 1 FROM {_USERS} WHERE id = {u}) THEN RAISE EXCEPTION 'the user row already exists' USING ERRCODE = '23505'; END IF;",
        ),
        _s(
            "create the platform admin user",
            f"INSERT INTO {_USERS} (id, is_platform_admin) VALUES ({u}, true)",
        ),
        _s(
            "audit the seeding",
            f"INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce) VALUES ({u}, '{FUNCTION}', "
            f"pg_catalog.jsonb_build_object('user', {u}, 'env', 'staging', 'tool', 'app.db.seed_admin'), pg_catalog.gen_random_uuid())",
        ),
        _do(
            "assert exactly this one platform admin and one audit row",
            f"IF (SELECT pg_catalog.count(*) FROM {_USERS} WHERE is_platform_admin) <> 1 "
            f"OR NOT EXISTS (SELECT 1 FROM {_USERS} WHERE id = {u} AND is_platform_admin AND is_active) "
            f"OR (SELECT pg_catalog.count(*) FROM {AUDIT} WHERE function = '{FUNCTION}') <> 1 "
            "THEN RAISE EXCEPTION 'the seeded rows are not as expected' USING ERRCODE = '42501'; END IF;",
        ),
        _s("users: FORCE RLS back on", f"ALTER TABLE {_USERS} FORCE ROW LEVEL SECURITY"),
        _s("audit log: FORCE RLS back on", f"ALTER TABLE {AUDIT} FORCE ROW LEVEL SECURITY"),
        _do(
            "assert RLS is enabled and forced again and the policies are unchanged",
            "IF (SELECT pg_catalog.count(*) FROM pg_catalog.pg_class AS c "
            f"WHERE c.oid IN ('{_USERS}'::pg_catalog.regclass, '{AUDIT}'::pg_catalog.regclass) AND c.relrowsecurity AND c.relforcerowsecurity) <> 2 "
            "THEN RAISE EXCEPTION 'RLS is not enabled and forced on both tables' USING ERRCODE = '42501'; END IF; "
            f"IF {_POLICY_LIST} IS DISTINCT FROM pg_catalog.current_setting('{POLICIES_KEY}') "
            "THEN RAISE EXCEPTION 'the policies changed' USING ERRCODE = '42501'; END IF;",
        ),
        _s("back to the migration role", "RESET ROLE"),
    ]


def render(user: UUID) -> list[str]:
    """Dry run. Fixed text: no env file is read and nothing connects."""
    return [s.redacted() for s in seed_statements(user)]


def apply(
    user: UUID,
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(
        confirm_ref, bdir, "staging"
    )  # refuses before any engine exists
    statements = seed_statements(user)
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    # The database must be at the head revision (users, audit_logs and the policies this relies on exist).
    _run_in_transaction(engine, precheck_for_apply(HEAD), statements, "staging")
    return len(statements)


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise argparse.ArgumentTypeError("the user id must be a UUID") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.seed_admin", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "apply"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--user-id", required=True, type=_uuid)
        if name == "apply":
            cmd.add_argument("--confirm-ref", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "render":
            for line in render(args.user_id):
                print(line)
        else:
            count = apply(args.user_id, confirm_ref=args.confirm_ref)
            print(f"First platform admin seeded on staging: {count} statements, one tx")
    except (
        BootstrapError,
        DatabaseConfigError,
        TestIsolationError,
        StagingIsolationError,
        EnvFileMissingError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
