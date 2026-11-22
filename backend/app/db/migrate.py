# ruff: noqa: S608
# S608: every interpolated value is a module constant (a fixed schema, table or role name).
"""TEST-only runner for the DS-1 migration ``ds1_0001`` (applies and rolls back).

    python -m app.db.migrate render   --env test
    python -m app.db.migrate apply    --env test --confirm-ref <ref>
    python -m app.db.migrate rollback --env test --confirm-ref <ref>

Why a runner and not ``alembic upgrade``. Online Alembic stays disabled (``alembic/env.py``,
Stage 1.1). It also could not work here: Alembic would create its version table in
``nexoro_migrations`` as ``postgres``, which has no privilege there (the schema belongs to
``nexoro_owner``). This runner runs the SAME reviewed statements as the revision
(``app.db.principal_sql``, the single source the revision file also uses) and writes the same
``alembic_version`` row as ``nexoro_owner``, so a later Alembic run sees an ordinary history.

Targeting is TEST-only and fails closed:

- ``--env`` accepts only ``test``. There is no ``dev`` or production value and no ``--allow-dev``.
- ``apply`` and ``rollback`` call ``app.db.bootstrap.authorize``: the Part C guard (reads only
  ``backend/.env.test``, needs ``ENVIRONMENT=test``, a ``postgres.<ref>`` username, a test ref that
  differs from the dev ref) and ``--confirm-ref`` equal to the configured project ref. Both run
  before any engine is built.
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
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.engine import Connection

from app.core.env_files import BACKEND_DIR, EnvFileMissingError, env_file_path, read_env_file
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
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.names import ALL_NEXORO_SCHEMAS, OWNER_ROLE, SCHEMA_MIGRATIONS
from app.db.principal_sql import REVISION, downgrade_statements, upgrade_statements
from app.db.settings import (
    DATABASE_SETTING_KEYS,
    DatabaseSettings,
    database_settings_from_mapping,
)

VERSION_TABLE = f"{SCHEMA_MIGRATIONS}.alembic_version"
PRECHECK_VERSION_TABLE = f"SELECT pg_catalog.to_regclass('{VERSION_TABLE}') IS NOT NULL"
PRECHECK_VERSIONS = f"SELECT version_num FROM {VERSION_TABLE}"


def _as_owner(*statements: Statement) -> list[Statement]:
    return [
        Statement(f"act as {OWNER_ROLE}", f"SET LOCAL ROLE {OWNER_ROLE}"),
        *statements,
        Statement("back to the migration role", "RESET ROLE"),
    ]


def stamp_statements() -> list[Statement]:
    """The version table and row as Alembic itself would write them, as ``nexoro_owner``."""
    return _as_owner(
        Statement(
            "create the version table",
            f"CREATE TABLE {VERSION_TABLE} (version_num VARCHAR(32) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))",
        ),
        Statement(
            f"record revision {REVISION}",
            f"INSERT INTO {VERSION_TABLE} (version_num) VALUES ('{REVISION}')",
        ),
    )


def unstamp_statements() -> list[Statement]:
    """Remove the version table so the migration schema is empty again (teardown needs that)."""
    return _as_owner(Statement("drop the version table", f"DROP TABLE {VERSION_TABLE}"))


def apply_statements() -> list[Statement]:
    return [
        *pin_search_path(),  # M2: transaction-local, before the first statement of the revision
        *upgrade_statements(),
        *stamp_statements(),
    ]


def rollback_statements() -> list[Statement]:
    return [
        *pin_search_path(),  # M2: transaction-local, before the first statement of the revision
        *downgrade_statements(),
        *unstamp_statements(),
    ]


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


def precheck_rollback(conn: Connection) -> None:
    _require_amended_bootstrap(conn)
    # Everything that names ``nexoro_migrations`` runs as its owner. ``postgres`` has no USAGE on
    # that schema, and PostgreSQL checks USAGE even when resolving a name with ``to_regclass``, so
    # looking the table up as ``postgres`` would fail with "permission denied" on a healthy DB.
    conn.exec_driver_sql(f"SET LOCAL ROLE {OWNER_ROLE}")
    if conn.exec_driver_sql(PRECHECK_VERSION_TABLE).scalar() is not True:
        raise BootstrapError("Refusing: no version table, the migration is not recorded as applied")
    versions = _scalars(conn, PRECHECK_VERSIONS, ())
    conn.exec_driver_sql("RESET ROLE")
    if versions != [REVISION]:
        raise BootstrapError(f"Refusing: the recorded revision is not exactly {REVISION}")


# ---------------------------------------------------------------- commands


def render() -> list[str]:
    """Dry run. Fixed text: no env file is read and nothing connects."""
    return [s.redacted() for s in apply_statements()]


def _authorized_settings(confirm_ref: str | None, backend_dir: Path) -> DatabaseSettings:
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
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir)  # refuses before any engine exists
    statements = apply_statements()
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_apply, statements)
    return len(statements)


def rollback(
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir)
    statements = rollback_statements()
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_rollback, statements)
    return len(statements)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.migrate", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "apply", "rollback"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--env", choices=("test",), required=True)  # TEST only, by construction
        if name != "render":
            cmd.add_argument("--confirm-ref", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "render":
            for line in render():
                print(line)
        elif args.command == "apply":
            count = apply(confirm_ref=args.confirm_ref)
            print(f"Migration {REVISION} applied to nexoro-test: {count} statements, one tx")
        else:
            count = rollback(confirm_ref=args.confirm_ref)
            print(f"Migration {REVISION} rolled back on nexoro-test: {count} statements, one tx")
    except (BootstrapError, DatabaseConfigError, TestIsolationError, EnvFileMissingError) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
