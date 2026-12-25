# ruff: noqa: S608, E501
# S608: every interpolated value is a module constant or a validated UUID. E501: fixed SQL text.
"""Give ONE staging client its viewer service identity, once (S8-T09, ``docs/S8-T09_SERVICE_IDENTITY_DESIGN.md``).

    python -m app.db.seed_viewer render --tenant-id <uuid> --user-id <new uuid>
    python -m app.db.seed_viewer apply  --tenant-id <uuid> --user-id <new uuid> --confirm-ref <staging project ref>

The inbound worker makes a finished email draft reviewable only as a service identity named in
``NEXORO_WEBHOOK_TARGETS``: an active, non-admin user whose membership in that client is exactly ``viewer``. Nothing
else creates one. This writes that user, that membership and one audit row, and nothing else.

Same runner, guards and FORCE RLS handling as ``app.db.seed_admin``: staging only, the hook gate and the head
revision are checked first, and everything is one transaction. It refuses an unknown or suspended client, a user id
that already exists, a client that already has a viewer, and a database without exactly one active platform admin
(the audit row names that admin).

shortcut: one client by hand, then a variable and a redeploy. Upgrade to a staff function that enrols every client
(as ``enroll_dispatch`` does for the worker) before the first real client.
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
from app.db.principal_sql import _MEMBERSHIPS, _TENANTS, _USERS
from app.db.seed_admin import _do, _s, _uuid

FUNCTION: str = "seed_viewer_identity"
POLICIES_KEY = "nexoro.seed_policies"  # transaction-local: the policy list before the change
TABLES = (_TENANTS, _USERS, _MEMBERSHIPS, AUDIT)
_NAMES = ", ".join(f"'{t.split('.')[-1]}'" for t in TABLES)
_POLICY_LIST = (
    "(SELECT COALESCE(pg_catalog.string_agg(p.tablename || '.' || p.policyname, ',' ORDER BY p.tablename, p.policyname), '') "
    f"FROM pg_catalog.pg_policies AS p WHERE p.schemaname = 'nexoro' AND p.tablename IN ({_NAMES}))"
)


def _refuse_if(label: str, condition: str, message: str) -> Statement:
    return _do(
        label,
        f"IF {condition} THEN RAISE EXCEPTION '{message}' USING ERRCODE = '42501'; END IF;",
    )


def seed_statements(tenant: UUID, user: UUID) -> list[Statement]:
    """The whole write, in order. Both ids are parsed UUIDs, so only hex digits and hyphens are rendered."""
    t, u = f"'{tenant}'::uuid", f"'{user}'::uuid"
    regclasses = ", ".join(f"'{name}'::pg_catalog.regclass" for name in TABLES)
    return [
        _s(f"act as {OWNER_ROLE}", f"SET LOCAL ROLE {OWNER_ROLE}"),
        _s(
            "remember the policies on the tables",
            f"SELECT pg_catalog.set_config('{POLICIES_KEY}', {_POLICY_LIST}, true)",
        ),
        *[
            _s(
                f"{name}: leave FORCE RLS off until commit",
                f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY",
            )
            for name in TABLES
        ],
        _refuse_if(
            "refuse an unknown or suspended client",
            f"NOT EXISTS (SELECT 1 FROM {_TENANTS} WHERE id = {t} AND status = 'active')",
            "the client does not exist or is not active",
        ),
        _refuse_if(
            "refuse if the user row already exists",
            f"EXISTS (SELECT 1 FROM {_USERS} WHERE id = {u})",
            "the user row already exists",
        ),
        _refuse_if(
            "refuse if the client already has a viewer",
            f"EXISTS (SELECT 1 FROM {_MEMBERSHIPS} WHERE tenant_id = {t} AND role = 'viewer')",
            "the client already has a viewer",
        ),
        _refuse_if(
            "refuse without exactly one active platform admin to name in the audit row",
            f"(SELECT pg_catalog.count(*) FROM {_USERS} WHERE is_platform_admin AND is_active) <> 1",
            "exactly one active platform admin is required",
        ),
        _s("create the service user", f"INSERT INTO {_USERS} (id) VALUES ({u})"),
        _s(
            "make it a viewer of this client only",
            f"INSERT INTO {_MEMBERSHIPS} (user_id, tenant_id, role, status) VALUES ({u}, {t}, 'viewer', 'active')",
        ),
        _s(
            "audit the seeding",
            f"INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce) SELECT a.id, '{FUNCTION}', "
            f"pg_catalog.jsonb_build_object('tenant_id', {t}, 'service_user', {u}, 'env', 'staging', 'tool', 'app.db.seed_viewer'), "
            f"pg_catalog.gen_random_uuid() FROM {_USERS} AS a WHERE a.is_platform_admin AND a.is_active",
        ),
        _refuse_if(
            "assert exactly this viewer, its one membership and its audit row",
            f"NOT EXISTS (SELECT 1 FROM {_USERS} WHERE id = {u} AND is_active AND NOT is_platform_admin) "
            f"OR (SELECT pg_catalog.count(*) FROM {_MEMBERSHIPS} WHERE user_id = {u}) <> 1 "
            f"OR (SELECT pg_catalog.count(*) FROM {_MEMBERSHIPS} WHERE tenant_id = {t} AND user_id = {u} AND role = 'viewer' AND status = 'active') <> 1 "
            f"OR (SELECT pg_catalog.count(*) FROM {AUDIT} WHERE function = '{FUNCTION}' AND detail->>'service_user' = '{user}') <> 1",
            "the seeded rows are not as expected",
        ),
        *[
            _s(f"{name}: FORCE RLS back on", f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
            for name in TABLES
        ],
        _refuse_if(
            "assert RLS is enabled and forced again",
            f"(SELECT pg_catalog.count(*) FROM pg_catalog.pg_class AS c WHERE c.oid IN ({regclasses}) "
            f"AND c.relrowsecurity AND c.relforcerowsecurity) <> {len(TABLES)}",
            "RLS is not enabled and forced on every table",
        ),
        _refuse_if(
            "assert the policies are unchanged",
            f"{_POLICY_LIST} IS DISTINCT FROM pg_catalog.current_setting('{POLICIES_KEY}')",
            "the policies changed",
        ),
        _s("back to the migration role", "RESET ROLE"),
    ]


def render(tenant: UUID, user: UUID) -> list[str]:
    """Dry run. Fixed text: no env file is read and nothing connects."""
    return [s.redacted() for s in seed_statements(tenant, user)]


def apply(
    tenant: UUID,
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
    statements = seed_statements(tenant, user)
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_for_apply(HEAD), statements, "staging")
    return len(statements)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.seed_viewer", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "apply"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--tenant-id", required=True, type=_uuid)
        cmd.add_argument("--user-id", required=True, type=_uuid)
        if name == "apply":
            cmd.add_argument("--confirm-ref", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "render":
            for line in render(args.tenant_id, args.user_id):
                print(line)
        else:
            count = apply(args.tenant_id, args.user_id, confirm_ref=args.confirm_ref)
            print(f"Viewer service identity seeded on staging: {count} statements, one tx")
            print(f"NEXORO_WEBHOOK_TARGETS={args.tenant_id}:{args.user_id}")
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
