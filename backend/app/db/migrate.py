# ruff: noqa: S608, E501
# S608: every interpolated value is a module constant (a fixed schema, table or role name).
"""Runner (nexoro-test, or an explicitly selected staging project) for the reviewed revisions ``ds1_0001``, ``tc1_0001``, ``ag1_0001`` (in that
order): applies and rolls back.

    python -m app.db.migrate render   --env test|staging [--from <rev|base>] [--to <rev>]
    python -m app.db.migrate apply    --env test|staging --confirm-ref <ref> [--from ..] [--to <rev>]
    python -m app.db.migrate rollback --env test|staging --confirm-ref <ref> [--from <rev>] [--to ..]

Selection is explicit and checked against the database, never guessed. ``apply`` runs the revisions
after ``--from`` (default ``base``, a fresh database) up to ``--to`` (default the head);
``rollback`` undoes the revisions from ``--from`` (default the head) down to ``--to`` (default ONE
step below ``--from``; ``base`` removes everything). A name that is not in ``REVISIONS``, a target
that is not strictly after (``apply``) or before (``rollback``) the start, and a recorded revision
that is not exactly ``--from`` are all refused before anything changes.

Why a runner and not ``alembic upgrade``. Online Alembic stays disabled (``alembic/env.py``,
Stage 1.1). It also could not work here: Alembic would create its version table in
``nexoro_migrations`` as ``postgres``, which has no privilege there (the schema belongs to
``nexoro_owner``). This runner runs the SAME reviewed statements as the revision
(``app.db.principal_sql``, the single source the revision file also uses) and writes the same
``alembic_version`` row as ``nexoro_owner``, so a later Alembic run sees an ordinary history.

Targeting is explicit and fails closed:

- ``--env`` accepts only ``test`` and ``staging``. There is no ``dev`` or production value, no
  ``--allow-dev``, and nothing is inferred from a URL. ``staging`` reads only ``backend/.env.staging``
  and never falls back to the test or dev file; ``test`` reads only ``backend/.env.test``.
- ``apply`` and ``rollback`` call ``app.db.bootstrap.authorize``: for ``test`` the Part C guard (needs
  ``ENVIRONMENT=test``, a ``postgres.<ref>`` username, a test ref that differs from the dev ref); for
  ``staging`` ``app.db.guard.require_staging_database`` (needs ``ENVIRONMENT=staging``, every database
  name bound once, a ref different from the test, dev and production refs); and ``--confirm-ref`` equal
  to the configured project ref. Both run before any engine is built.
- ``render`` never reads an env file and never connects: the statements are fixed text.

Safety: pre-checks and every statement run in ONE transaction on the shared admin engine (TLS
verify-full, libpq-environment guard, hidden parameters). Any failure rolls everything back, so a
half-applied migration cannot exist. Pre-checks: current user ``postgres``; the amended bootstrap
(all five roles and schemas) is present; for ``apply`` every Nexoro schema is still empty; for
``rollback`` the version row is exactly ``ds1_0001``. After them, and before the first statement,
the T9 DDL-hook gate (``app.db.hook_gate``) re-checks the event triggers inside the same
transaction and refuses unless every hook matches a reviewed approval. Output and errors carry
names, step labels and SQLSTATEs only.
"""

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.engine import Connection

from app.admin import agent_stop_sql as admin_agent_stop_sql
from app.admin import configure_sql as admin_configure_sql
from app.admin import contract_sql as admin_contract_sql
from app.admin import dispatch_sql as admin_dispatch_sql
from app.admin import entitlement_sql as admin_entitlement_sql
from app.admin import global_stop_sql as admin_global_stop_sql
from app.admin import integrations_sql as admin_integrations_sql
from app.admin import lead_sql as admin_lead_sql
from app.admin import member_sql as admin_member_sql
from app.admin import monitor_sql as admin_monitor_sql
from app.admin import name_sql as admin_name_sql
from app.admin import notice_sql as admin_notice_sql
from app.admin import people_sql as admin_people_sql
from app.admin import permission_sql as admin_permission_sql
from app.admin import plan_sql as admin_plan_sql
from app.admin import skill_sql as admin_skill_sql
from app.admin import specialist_sql as admin_specialist_sql
from app.admin import status_sql as admin_status_sql
from app.admin import tenant_sql as admin_tenant_sql
from app.agents import backfill_sql as backfill_sql
from app.agents import coordinator_sql as coordinator_sql
from app.agents import sql as agents_sql
from app.agents import tier_sql as tier_sql
from app.agents import version_sql as version_sql
from app.comms import draft_audit_sql as draft_audit_sql
from app.comms import draft_sql as draft_sql
from app.comms import inbound_sql as inbound_sql
from app.comms import kinds_sql as kinds_sql
from app.comms import phone_sql as phone_sql
from app.comms import relink_sql as relink_sql
from app.comms import reply_sql as reply_sql
from app.comms import sql as comms_sql
from app.connectors import grants_sql as grants_sql
from app.connectors import lifecycle_sql as lifecycle_sql
from app.connectors import refusal_sql as refusal_sql
from app.connectors import sql as connectors_sql
from app.continuity import sql as continuity_sql
from app.core.env_files import BACKEND_DIR, EnvFileMissingError, env_file_path, read_env_file
from app.db import principal_sql, role_write_sql, tenant_sql
from app.db.bootstrap import (
    BootstrapError,
    EngineFactory,
    Resolve,
    _engine_kwargs,
    _require_bootstrap_role,
    _run_in_transaction,
    _scalars,
    authorize,
)
from app.db.bootstrap_sql import (
    NEXORO_ROLE_NAMES,
    PRECHECK_EXISTING_ROLES,
    PRECHECK_EXISTING_SCHEMAS,
    PRECHECK_FUNCTIONS_IN_SCHEMAS,
    PRECHECK_OBJECTS_IN_SCHEMAS,
    Statement,
    pin_search_path,
)
from app.db.engine import create_admin_engine
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.guard import require_staging_database
from app.db.names import ALL_NEXORO_SCHEMAS, OWNER_ROLE, SCHEMA_MIGRATIONS
from app.db.settings import (
    DATABASE_SETTING_KEYS,
    DatabaseSettings,
    database_settings_from_mapping,
)
from app.evaluation import sql as evaluation_sql
from app.files import sql as files_sql
from app.knowledge import sql as knowledge_sql
from app.memory import conversation_sql as conversation_sql
from app.memory import sql as memory_sql
from app.memory import title_sql
from app.sandbox import desktop_sql as sandbox_desktop_sql
from app.sandbox import sql as sandbox_sql
from app.skills import sql as skills_sql
from app.tasks import approval_sql as approval_sql
from app.tasks import evidence_sql as task_evidence_sql
from app.tasks import pause_sql as pause_sql
from app.tasks import scope_sql as scope_sql
from app.tasks import sql as tasks_sql
from app.usage import budget_sql as budget_sql
from app.usage import platform_sql as platform_sql
from app.usage import sql as usage_sql

MigrationEnv = Literal["test", "staging"]
VERSION_TABLE = f"{SCHEMA_MIGRATIONS}.alembic_version"
PRECHECK_VERSION_TABLE = f"SELECT pg_catalog.to_regclass('{VERSION_TABLE}') IS NOT NULL"
PRECHECK_VERSIONS = f"SELECT version_num FROM {VERSION_TABLE}"


@dataclass(frozen=True)
class Revision:
    id: str
    upgrade: Callable[[], list[Statement]]
    downgrade: Callable[[], list[Statement]]


# Oldest first. Each revision's Alembic ``down_revision`` is the one before it (a test compares).
REVISIONS: tuple[Revision, ...] = (
    Revision(
        principal_sql.REVISION, principal_sql.upgrade_statements, principal_sql.downgrade_statements
    ),
    Revision(tenant_sql.REVISION, tenant_sql.upgrade_statements, tenant_sql.downgrade_statements),
    Revision(agents_sql.REVISION, agents_sql.upgrade_statements, agents_sql.downgrade_statements),
    Revision(skills_sql.REVISION, skills_sql.upgrade_statements, skills_sql.downgrade_statements),
    Revision(memory_sql.REVISION, memory_sql.upgrade_statements, memory_sql.downgrade_statements),
    Revision(tasks_sql.REVISION, tasks_sql.upgrade_statements, tasks_sql.downgrade_statements),
    Revision(
        connectors_sql.REVISION,
        connectors_sql.upgrade_statements,
        connectors_sql.downgrade_statements,
    ),
    Revision(grants_sql.REVISION, grants_sql.upgrade_statements, grants_sql.downgrade_statements),
    Revision(scope_sql.REVISION, scope_sql.upgrade_statements, scope_sql.downgrade_statements),
    Revision(
        approval_sql.REVISION, approval_sql.upgrade_statements, approval_sql.downgrade_statements
    ),
    Revision(
        evaluation_sql.REVISION,
        evaluation_sql.upgrade_statements,
        evaluation_sql.downgrade_statements,
    ),
    Revision(
        knowledge_sql.REVISION, knowledge_sql.upgrade_statements, knowledge_sql.downgrade_statements
    ),
    Revision(
        version_sql.REVISION, version_sql.upgrade_statements, version_sql.downgrade_statements
    ),
    Revision(
        backfill_sql.REVISION,
        backfill_sql.upgrade_statements,
        backfill_sql.downgrade_statements,
    ),
    Revision(
        continuity_sql.REVISION,
        continuity_sql.upgrade_statements,
        continuity_sql.downgrade_statements,
    ),
    Revision(usage_sql.REVISION, usage_sql.upgrade_statements, usage_sql.downgrade_statements),
    Revision(
        sandbox_sql.REVISION, sandbox_sql.upgrade_statements, sandbox_sql.downgrade_statements
    ),
    Revision(tier_sql.REVISION, tier_sql.upgrade_statements, tier_sql.downgrade_statements),
    Revision(
        conversation_sql.REVISION,
        conversation_sql.upgrade_statements,
        conversation_sql.downgrade_statements,
    ),
    Revision(budget_sql.REVISION, budget_sql.upgrade_statements, budget_sql.downgrade_statements),
    Revision(
        coordinator_sql.REVISION,
        coordinator_sql.upgrade_statements,
        coordinator_sql.downgrade_statements,
    ),
    Revision(comms_sql.REVISION, comms_sql.upgrade_statements, comms_sql.downgrade_statements),
    Revision(
        inbound_sql.REVISION, inbound_sql.upgrade_statements, inbound_sql.downgrade_statements
    ),
    Revision(reply_sql.REVISION, reply_sql.upgrade_statements, reply_sql.downgrade_statements),
    Revision(
        lifecycle_sql.REVISION,
        lifecycle_sql.upgrade_statements,
        lifecycle_sql.downgrade_statements,
    ),
    Revision(
        platform_sql.REVISION, platform_sql.upgrade_statements, platform_sql.downgrade_statements
    ),
    Revision(files_sql.REVISION, files_sql.upgrade_statements, files_sql.downgrade_statements),
    Revision(draft_sql.REVISION, draft_sql.upgrade_statements, draft_sql.downgrade_statements),
    Revision(
        draft_audit_sql.REVISION,
        draft_audit_sql.upgrade_statements,
        draft_audit_sql.downgrade_statements,
    ),
    Revision(kinds_sql.REVISION, kinds_sql.upgrade_statements, kinds_sql.downgrade_statements),
    Revision(phone_sql.REVISION, phone_sql.upgrade_statements, phone_sql.downgrade_statements),
    Revision(
        refusal_sql.REVISION, refusal_sql.upgrade_statements, refusal_sql.downgrade_statements
    ),
    Revision(relink_sql.REVISION, relink_sql.upgrade_statements, relink_sql.downgrade_statements),
    Revision(
        admin_tenant_sql.REVISION,
        admin_tenant_sql.upgrade_statements,
        admin_tenant_sql.downgrade_statements,
    ),
    Revision(
        admin_status_sql.REVISION,
        admin_status_sql.upgrade_statements,
        admin_status_sql.downgrade_statements,
    ),
    Revision(
        admin_agent_stop_sql.REVISION,
        admin_agent_stop_sql.upgrade_statements,
        admin_agent_stop_sql.downgrade_statements,
    ),
    Revision(
        admin_global_stop_sql.REVISION,
        admin_global_stop_sql.upgrade_statements,
        admin_global_stop_sql.downgrade_statements,
    ),
    Revision(
        admin_lead_sql.REVISION,
        admin_lead_sql.upgrade_statements,
        admin_lead_sql.downgrade_statements,
    ),
    Revision(
        admin_specialist_sql.REVISION,
        admin_specialist_sql.upgrade_statements,
        admin_specialist_sql.downgrade_statements,
    ),
    Revision(
        admin_configure_sql.REVISION,
        admin_configure_sql.upgrade_statements,
        admin_configure_sql.downgrade_statements,
    ),
    Revision(
        admin_skill_sql.REVISION,
        admin_skill_sql.upgrade_statements,
        admin_skill_sql.downgrade_statements,
    ),
    Revision(
        admin_integrations_sql.REVISION,
        admin_integrations_sql.upgrade_statements,
        admin_integrations_sql.downgrade_statements,
    ),
    Revision(
        admin_permission_sql.REVISION,
        admin_permission_sql.upgrade_statements,
        admin_permission_sql.downgrade_statements,
    ),
    Revision(
        admin_entitlement_sql.REVISION,
        admin_entitlement_sql.upgrade_statements,
        admin_entitlement_sql.downgrade_statements,
    ),
    Revision(
        admin_monitor_sql.REVISION,
        admin_monitor_sql.upgrade_statements,
        admin_monitor_sql.downgrade_statements,
    ),
    Revision(
        role_write_sql.REVISION,
        role_write_sql.upgrade_statements,
        role_write_sql.downgrade_statements,
    ),
    Revision(
        admin_dispatch_sql.REVISION,
        admin_dispatch_sql.upgrade_statements,
        admin_dispatch_sql.downgrade_statements,
    ),
    Revision(
        sandbox_desktop_sql.REVISION,
        sandbox_desktop_sql.upgrade_statements,
        sandbox_desktop_sql.downgrade_statements,
    ),
    Revision(
        admin_plan_sql.REVISION,
        admin_plan_sql.upgrade_statements,
        admin_plan_sql.downgrade_statements,
    ),
    Revision(pause_sql.REVISION, pause_sql.upgrade_statements, pause_sql.downgrade_statements),
    Revision(
        task_evidence_sql.REVISION,
        task_evidence_sql.upgrade_statements,
        task_evidence_sql.downgrade_statements,
    ),
    Revision(
        admin_contract_sql.REVISION,
        admin_contract_sql.upgrade_statements,
        admin_contract_sql.downgrade_statements,
    ),
    Revision(
        admin_name_sql.REVISION,
        admin_name_sql.upgrade_statements,
        admin_name_sql.downgrade_statements,
    ),
    Revision(
        admin_member_sql.REVISION,
        admin_member_sql.upgrade_statements,
        admin_member_sql.downgrade_statements,
    ),
    Revision(
        admin_people_sql.REVISION,
        admin_people_sql.upgrade_statements,
        admin_people_sql.downgrade_statements,
    ),
    Revision(
        admin_notice_sql.REVISION,
        admin_notice_sql.upgrade_statements,
        admin_notice_sql.downgrade_statements,
    ),
    Revision(
        title_sql.REVISION,
        title_sql.upgrade_statements,
        title_sql.downgrade_statements,
    ),
)
BASE = "base"  # no revision applied
HEAD = REVISIONS[-1].id
if len({r.id for r in REVISIONS}) != len(REVISIONS) or any(len(r.id) > 32 for r in REVISIONS):
    raise ValueError("revision ids must be unique and fit the VARCHAR(32) version column")


def _position(revision: str) -> int:
    """Index in ``REVISIONS``; ``base`` is -1; anything else is refused."""
    if revision == BASE:
        return -1
    for index, known in enumerate(REVISIONS):
        if known.id == revision:
            return index
    raise BootstrapError(
        f"Refusing: not a known revision (known: {BASE}, {', '.join(r.id for r in REVISIONS)})"
    )


def upgrade_path(from_revision: str, to_revision: str) -> list[Revision]:
    start, end = _position(from_revision), _position(to_revision)
    if end <= start:
        raise BootstrapError("Refusing: the target is not after the starting revision")
    return list(REVISIONS[start + 1 : end + 1])


def downgrade_path(from_revision: str, to_revision: str | None) -> list[Revision]:
    """Newest first. ``to_revision=None`` is one step below ``from_revision``."""
    start = _position(from_revision)
    if start < 0:
        raise BootstrapError("Refusing: there is nothing to roll back from base")
    end = start - 1 if to_revision is None else _position(to_revision)
    if end >= start:
        raise BootstrapError("Refusing: the target is not before the starting revision")
    return list(reversed(REVISIONS[end + 1 : start + 1]))


def _as_owner(*statements: Statement) -> list[Statement]:
    return [
        Statement(f"act as {OWNER_ROLE}", f"SET LOCAL ROLE {OWNER_ROLE}"),
        *statements,
        Statement("back to the migration role", "RESET ROLE"),
    ]


def stamp_statements(from_revision: str = BASE, to_revision: str = HEAD) -> list[Statement]:
    """Record ``to_revision`` as Alembic itself would, as ``nexoro_owner``: create the version table
    from ``base``, otherwise move the single row."""
    if from_revision == BASE:
        return _as_owner(
            Statement(
                "create the version table",
                f"CREATE TABLE {VERSION_TABLE} (version_num VARCHAR(32) NOT NULL, "
                "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))",
            ),
            Statement(
                f"record revision {to_revision}",
                f"INSERT INTO {VERSION_TABLE} (version_num) VALUES ('{to_revision}')",
            ),
        )
    return _as_owner(_move_row(from_revision, to_revision))


def _move_row(from_revision: str, to_revision: str) -> Statement:
    return Statement(
        f"record revision {to_revision}",
        f"UPDATE {VERSION_TABLE} SET version_num = '{to_revision}' "
        f"WHERE version_num = '{from_revision}'",
    )


def unstamp_statements(from_revision: str = HEAD, to_revision: str = BASE) -> list[Statement]:
    """Back to ``base``: drop the version table (teardown needs the schema empty); otherwise move
    the single row down."""
    if to_revision == BASE:
        return _as_owner(Statement("drop the version table", f"DROP TABLE {VERSION_TABLE}"))
    return _as_owner(_move_row(from_revision, to_revision))


def apply_statements(from_revision: str = BASE, to_revision: str = HEAD) -> list[Statement]:
    path = upgrade_path(from_revision, to_revision)
    return [
        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision
        *(s for revision in path for s in revision.upgrade()),
        *stamp_statements(from_revision, to_revision),
    ]


def rollback_statements(
    from_revision: str = HEAD, to_revision: str | None = None
) -> list[Statement]:
    path = downgrade_path(from_revision, to_revision)
    target = to_revision if to_revision is not None else _below(from_revision)
    return [
        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision
        *(s for revision in path for s in revision.downgrade()),
        *unstamp_statements(from_revision, target),
    ]


def _below(revision: str) -> str:
    index = _position(revision) - 1
    return REVISIONS[index].id if index >= 0 else BASE


# ---------------------------------------------------------------- pre-checks


def _require_amended_bootstrap(conn: Connection) -> None:
    _require_bootstrap_role(conn)
    roles = set(_scalars(conn, PRECHECK_EXISTING_ROLES, (NEXORO_ROLE_NAMES,)))
    schemas = set(_scalars(conn, PRECHECK_EXISTING_SCHEMAS, (list(ALL_NEXORO_SCHEMAS),)))
    if roles != set(NEXORO_ROLE_NAMES) or schemas != set(ALL_NEXORO_SCHEMAS):
        raise BootstrapError(
            "Refusing: the amended bootstrap (all five Nexoro roles and schemas) is not applied"
        )


def precheck_apply(conn: Connection) -> None:
    _require_amended_bootstrap(conn)
    schemas = list(ALL_NEXORO_SCHEMAS)
    objects = conn.exec_driver_sql(PRECHECK_OBJECTS_IN_SCHEMAS, (schemas,)).scalar()
    functions = conn.exec_driver_sql(PRECHECK_FUNCTIONS_IN_SCHEMAS, (schemas,)).scalar()
    if objects or functions:
        raise BootstrapError("Refusing: the Nexoro schemas are not empty (already migrated?)")


def precheck_rollback(conn: Connection, revision: str) -> None:
    _require_amended_bootstrap(conn)
    # Everything that names ``nexoro_migrations`` runs as its owner. ``postgres`` has no USAGE on
    # that schema, and PostgreSQL checks USAGE even when resolving a name with ``to_regclass``, so
    # looking the table up as ``postgres`` would fail with "permission denied" on a healthy DB.
    conn.exec_driver_sql(f"SET LOCAL ROLE {OWNER_ROLE}")
    if conn.exec_driver_sql(PRECHECK_VERSION_TABLE).scalar() is not True:
        raise BootstrapError("Refusing: no version table, the migration is not recorded as applied")
    versions = _scalars(conn, PRECHECK_VERSIONS, ())
    conn.exec_driver_sql("RESET ROLE")
    if versions != [revision]:
        raise BootstrapError(f"Refusing: the recorded revision is not exactly {revision}")


def precheck_for_apply(from_revision: str) -> Callable[[Connection], None]:
    """From ``base`` the schemas must be empty; otherwise the recorded revision must be exactly
    ``from_revision`` (the same check a rollback makes)."""
    if from_revision == BASE:
        return precheck_apply

    def check(conn: Connection) -> None:
        _require_amended_bootstrap(conn)
        precheck_rollback(conn, from_revision)
        # A recorded revision with empty schemas is inconsistent state: refuse, never build on it.
        schemas = list(ALL_NEXORO_SCHEMAS)
        objects = conn.exec_driver_sql(PRECHECK_OBJECTS_IN_SCHEMAS, (schemas,)).scalar()
        functions = conn.exec_driver_sql(PRECHECK_FUNCTIONS_IN_SCHEMAS, (schemas,)).scalar()
        if not objects and not functions:
            raise BootstrapError(
                "Refusing: a revision is recorded but the Nexoro schemas are empty"
            )

    return check


# ---------------------------------------------------------------- commands


def render(from_revision: str = BASE, to_revision: str = HEAD) -> list[str]:
    """Dry run. Fixed text: no env file is read and nothing connects."""
    return [s.redacted() for s in apply_statements(from_revision, to_revision)]


def _authorized_settings(
    confirm_ref: str | None, backend_dir: Path, env: MigrationEnv = "test"
) -> DatabaseSettings:
    if env not in ("test", "staging"):  # never "whatever is not staging is test"
        raise BootstrapError("Refusing: the environment must be 'test' or 'staging'")
    if env == "staging":
        staged = require_staging_database(
            backend_dir
        )  # its own file and guard; never the test file
        authorize(
            "staging", staged, mutating=True, confirm_ref=confirm_ref, allow_dev=False,
            backend_dir=backend_dir,
        )  # fmt: skip
        return staged
    # Fail closed: the Part C guard compares the test project ref with the dev ref ONLY if
    # ``backend/.env`` exists, and silently skips the comparison otherwise. A mutating runner must
    # never run with that check switched off, so the dev file has to be present (its content is
    # compared by the guard, never printed here).
    if not env_file_path("dev", backend_dir).is_file():
        raise TestIsolationError(
            "Refusing: backend/.env is missing, so the test project cannot be proven different "
            "from the dev project"
        )
    settings = database_settings_from_mapping(
        read_env_file("test", backend_dir, DATABASE_SETTING_KEYS)
    )
    authorize(
        "test",
        settings,
        mutating=True,
        confirm_ref=confirm_ref,
        allow_dev=False,
        backend_dir=backend_dir,
    )
    return settings


def apply(
    *,
    confirm_ref: str | None,
    from_revision: str = BASE,
    to_revision: str = HEAD,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
    env: MigrationEnv = "test",
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir, env)  # refuses before any engine exists
    statements = apply_statements(from_revision, to_revision)  # refuses a bad selection
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_for_apply(from_revision), statements, env)
    return len(statements)


def rollback(
    *,
    confirm_ref: str | None,
    from_revision: str = HEAD,
    to_revision: str | None = None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
    env: MigrationEnv = "test",
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir, env)
    statements = rollback_statements(from_revision, to_revision)  # refuses a bad selection
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(
        engine, lambda conn: precheck_rollback(conn, from_revision), statements, env
    )
    return len(statements)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.migrate", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "apply", "rollback"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "--env", choices=("test", "staging"), required=True
        )  # explicit; never inferred
        if name != "render":
            cmd.add_argument("--confirm-ref", required=True)
        if name == "rollback":
            cmd.add_argument("--from", dest="from_revision", default=HEAD)
            cmd.add_argument("--to", dest="to_revision", default=None)  # default: one step down
        else:
            cmd.add_argument("--from", dest="from_revision", default=BASE)
            cmd.add_argument("--to", dest="to_revision", default=HEAD)
    return parser


def _target(env: str) -> str:
    return "staging" if env == "staging" else "nexoro-test"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "render":
            for line in render(args.from_revision, args.to_revision):
                print(line)
        elif args.command == "apply":
            count = apply(
                confirm_ref=args.confirm_ref,
                from_revision=args.from_revision,
                to_revision=args.to_revision,
                env=args.env,
            )
            print(f"Migrations applied to {_target(args.env)}: {count} statements, one tx")
        else:
            count = rollback(
                confirm_ref=args.confirm_ref,
                from_revision=args.from_revision,
                to_revision=args.to_revision,
                env=args.env,
            )
            print(f"Migrations rolled back on {_target(args.env)}: {count} statements, one tx")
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
