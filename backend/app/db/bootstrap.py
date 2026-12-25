"""Stage 1.2 bootstrap command-line tool (decision D1).

    python -m app.db.bootstrap render   --env test|dev|staging
    python -m app.db.bootstrap apply    --env staging --confirm-ref <ref>
    python -m app.db.bootstrap apply    --env test --confirm-ref <ref>
    python -m app.db.bootstrap apply    --env dev  --confirm-ref <ref> --allow-dev
    python -m app.db.bootstrap verify   --env test|dev|staging
    python -m app.db.bootstrap teardown --env test --confirm-ref <ref>

Safety rules:
- ``render`` is the dry run: it never connects and never reads the password; bound parameters are
  shown as ``[REDACTED]``.
- ``apply``/``teardown`` need ``--confirm-ref`` equal to the configured project ref. ``test`` must
  pass the Part C guard; ``dev`` needs ``--allow-dev`` (a separate director approval). Teardown is
  test-only.
- All changes run in **one transaction** after pre-checks (current user is ``postgres``; no Nexoro
  role or schema exists for apply; nothing but empty schemas for teardown). Any error rolls
  everything back.
- Output and errors contain names, step labels and SQLSTATEs only, never credentials or verifiers.
- Connections use the shared admin engine: TLS verify-full, libpq-environment guard, hidden
  parameters.
"""

import argparse
import contextlib
import logging
import re
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.core.env_files import (
    BACKEND_DIR,
    EnvFileAmbiguousError,
    EnvFileMissingError,
    EnvKind,
    read_env_file,
)
from app.db.approval_records import PolicyEnv
from app.db.bootstrap_config import (
    AppRoleSettings,
    BootstrapConfig,
    app_role_settings_from_mapping,
    bootstrap_config_from_mapping,
)
from app.db.bootstrap_sql import (
    NEXORO_ROLE_NAMES,
    PRECHECK_CURRENT_USER,
    PRECHECK_EXISTING_ROLES,
    PRECHECK_EXISTING_SCHEMAS,
    PRECHECK_FUNCTIONS_IN_SCHEMAS,
    PRECHECK_OBJECTS_IN_SCHEMAS,
    PRECHECK_SCHEMA_DEPENDENTS,
    PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES,
    REQUIRED_EXISTING_ROLES,
    Statement,
    render_bootstrap,
    render_teardown,
)
from app.db.catalog import (
    Q_DEFAULT_ACL,
    Q_MEMBERSHIPS,
    Q_MIGRATION_PRIVILEGES,
    Q_ROLE_SETTINGS,
    Q_ROLES,
    Q_SCHEMA_ACL,
    CheckResult,
    check_app_settings,
    check_default_privileges,
    check_memberships,
    check_migration_isolation,
    check_roles,
    check_schemas,
)
from app.db.engine import create_admin_engine, read_only_transaction
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.guard import require_staging_database, require_test_database
from app.db.hook_gate import hook_gate_refusal
from app.db.inspection import _is_ip, resolve_addresses
from app.db.names import (
    ALL_NEXORO_SCHEMAS,
    APP_ROLE,
    BOOTSTRAP_ROLE,
    OWNER_ROLES,
    SCHEMA_MIGRATIONS,
)
from app.db.scram import ScramError, scram_sha256_verifier
from app.db.settings import DatabaseSettings, database_settings_from_mapping
from app.db.url import build_admin_url

EngineFactory = Callable[..., Engine]
Resolve = Callable[[str, int], list[str]]


def pinned_address(settings: DatabaseSettings, resolve: Resolve | None = None) -> str:
    """One IP address of the pooler, so libpq cannot fall back to a second address.

    The host name stays in the connection (verify-full still checks the certificate against it).
    Refuses, before any engine exists, when the name cannot be resolved to an IP address.
    """
    admin = build_admin_url(settings)
    try:
        addresses = (resolve or resolve_addresses)(str(admin.host), int(admin.port or 0))
    except OSError:
        raise DatabaseConfigError("Refusing: the pooler address could not be resolved") from None
    address = next((a for a in addresses if _is_ip(a)), None)
    if address is None:
        raise DatabaseConfigError("Refusing: the pooler address could not be resolved")
    return address


def _engine_kwargs(
    settings: DatabaseSettings, engine_factory: EngineFactory | None, resolve: Resolve | None
) -> dict[str, Any]:
    """The real engine is pinned to one address; an injected factory (tests) is left alone."""
    kwargs: dict[str, Any] = {"for_migrations": True}
    if engine_factory is None:
        kwargs["hostaddr"] = pinned_address(settings, resolve)
    return kwargs


# A format-valid placeholder used only by ``render``; it is never sent anywhere.
RENDER_PLACEHOLDER_VERIFIER = SecretStr(
    "SCRAM-SHA-256$4096:" + "A" * 22 + "==$" + "A" * 43 + "=:" + "A" * 43 + "="
)


class BootstrapError(RuntimeError):
    """The bootstrap refused or failed. Messages never contain credentials."""


def load_context(
    kind: EnvKind, backend_dir: Path = BACKEND_DIR
) -> tuple[DatabaseSettings, AppRoleSettings, BootstrapConfig]:
    values = read_env_file(kind, backend_dir)
    return (
        database_settings_from_mapping(values),
        app_role_settings_from_mapping(values),
        bootstrap_config_from_mapping(values),
    )


def authorize(
    kind: EnvKind,
    settings: DatabaseSettings,
    *,
    mutating: bool,
    confirm_ref: str | None,
    allow_dev: bool,
    backend_dir: Path = BACKEND_DIR,
) -> None:
    """Refuse unless the target is provably the intended, approved project."""
    if kind == "test":
        guarded = require_test_database(backend_dir)  # Part C guard
        if guarded.supabase_project_ref != settings.supabase_project_ref:
            raise BootstrapError("Refusing: guarded test settings differ from the loaded settings")
    elif kind == "staging":
        if allow_dev:
            raise BootstrapError("Refusing: --allow-dev does not apply to staging")
        guarded = require_staging_database(backend_dir)  # its own file, its own guard
        if guarded.supabase_project_ref != settings.supabase_project_ref:
            raise BootstrapError(
                "Refusing: guarded staging settings differ from the loaded settings"
            )
    else:
        if settings.environment != "development":
            raise BootstrapError("Refusing: backend/.env must have ENVIRONMENT=development")
        if mutating and not allow_dev:
            raise BootstrapError(
                "Refusing: changes to nexoro-dev require --allow-dev (separate director approval)"
            )
    if mutating and confirm_ref != settings.supabase_project_ref:
        raise BootstrapError("Refusing: --confirm-ref does not match the configured project ref")


def _scalars(conn: Connection, sql: str, params: tuple[Any, ...]) -> list[Any]:
    return list(conn.exec_driver_sql(sql, params).scalars().all())


def _require_bootstrap_role(conn: Connection) -> None:
    if conn.exec_driver_sql(PRECHECK_CURRENT_USER).scalar() != BOOTSTRAP_ROLE:
        raise BootstrapError(f"Refusing: must run as {BOOTSTRAP_ROLE}")


def precheck_apply(conn: Connection) -> None:
    _require_bootstrap_role(conn)
    existing_roles = _scalars(conn, PRECHECK_EXISTING_ROLES, (NEXORO_ROLE_NAMES,))
    if existing_roles:
        raise BootstrapError(
            f"Refusing: Nexoro roles already exist ({', '.join(sorted(existing_roles))})"
        )
    existing_schemas = _scalars(conn, PRECHECK_EXISTING_SCHEMAS, (list(ALL_NEXORO_SCHEMAS),))
    if existing_schemas:
        raise BootstrapError(
            f"Refusing: Nexoro schemas already exist ({', '.join(sorted(existing_schemas))})"
        )
    present = set(_scalars(conn, PRECHECK_EXISTING_ROLES, (list(REQUIRED_EXISTING_ROLES),)))
    missing = sorted(set(REQUIRED_EXISTING_ROLES) - present)
    if missing:
        raise BootstrapError(f"Refusing: required roles are missing ({', '.join(missing)})")


def precheck_teardown(conn: Connection) -> None:
    """Refuse unless the database holds exactly what the Stage 1.2 bootstrap created.

    ``DROP OWNED BY`` drops everything a role owns in this database, so teardown first proves the
    owner roles own nothing but the (empty) Nexoro schemas and their global default privileges,
    that no Nexoro role owns or holds privileges in any other database, and that role memberships
    are exactly as designed (DROP ROLE would silently remove any others).
    """
    _require_bootstrap_role(conn)
    existing = set(_scalars(conn, PRECHECK_EXISTING_ROLES, (NEXORO_ROLE_NAMES,)))
    if existing != set(NEXORO_ROLE_NAMES):
        raise BootstrapError("Refusing: the expected Nexoro roles are not all present")
    schemas = list(ALL_NEXORO_SCHEMAS)
    objects = conn.exec_driver_sql(PRECHECK_OBJECTS_IN_SCHEMAS, (schemas,)).scalar()
    functions = conn.exec_driver_sql(PRECHECK_FUNCTIONS_IN_SCHEMAS, (schemas,)).scalar()
    dependents = conn.exec_driver_sql(PRECHECK_SCHEMA_DEPENDENTS, (schemas,)).scalar()
    if objects or functions or dependents:
        raise BootstrapError("Refusing: Nexoro schemas are not empty (Stage 1.2 teardown only)")
    unexpected = conn.exec_driver_sql(
        PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES, (NEXORO_ROLE_NAMES, schemas, list(OWNER_ROLES))
    ).scalar()
    if unexpected:
        raise BootstrapError(
            "Refusing: Nexoro roles own or hold privileges on objects outside the Nexoro schemas"
        )
    names = NEXORO_ROLE_NAMES
    members = conn.exec_driver_sql(Q_MEMBERSHIPS, (names, names)).mappings().all()
    bad = [r.name for r in check_memberships(members) if not r.passed]
    if bad:
        raise BootstrapError(f"Refusing: unexpected role memberships ({'; '.join(bad)})")


def _sqlstate(exc: SQLAlchemyError) -> str | None:
    value = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return value if isinstance(value, str) else None


_INNER_FAILURE = re.compile(r"(?:step=([a-z_]{1,24}) )?sqlstate=([0-9A-Z]{5})")


def _inner_failure(exc: SQLAlchemyError) -> str | None:
    """``step=.. sqlstate=..`` from a nested block's DETAIL: a short code, never server text."""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    detail = getattr(diag, "message_detail", None)
    match = _INNER_FAILURE.fullmatch(detail) if isinstance(detail, str) else None
    if match is None:
        return None
    step, state = match.groups()
    return f"step={step} sqlstate={state}" if step else f"sqlstate={state}"


def execute_statements(conn: Connection, statements: Sequence[Statement]) -> None:
    """Run ``statements`` in order on ``conn``; stop at the first failure.

    Parameterless statements are sent with ``no_parameters`` so the driver never scans their text
    for placeholders. Bound parameters (the verifier) go to the driver only. On failure the error
    is raised *outside* the ``except`` block, so it has no ``__context__``: the driver exception
    (which holds the parameter values) is not reachable from the error that callers see.
    """
    failure: tuple[int, str, str | None, str | None] | None = None
    for index, statement in enumerate(statements, 1):
        try:
            if statement.params:
                conn.exec_driver_sql(
                    statement.sql, tuple(p.get_secret_value() for p in statement.params)
                )
            else:
                conn.exec_driver_sql(statement.sql, execution_options={"no_parameters": True})
        except SQLAlchemyError as exc:
            failure = (index, statement.label, _sqlstate(exc), _inner_failure(exc))
            break
    if failure is not None:
        index, label, sqlstate, inner = failure
        cause = f"; nested {inner}" if inner else ""
        raise BootstrapError(
            f"Step {index} ({label}) failed (sqlstate={sqlstate}{cause}); "
            "the transaction was rolled back"
        )


_DRIVER_LOGGER_PREFIXES = ("sqlalchemy", "psycopg")


@contextlib.contextmanager
def quiet_driver_logs() -> Iterator[None]:
    """Hold SQLAlchemy and psycopg loggers at WARNING or above while the bootstrap runs.

    ``hide_parameters`` hides bound values in SQLAlchemy's statement logs and exception text, but
    when a driver error is classified as a disconnect, SQLAlchemy logs the driver error text at INFO
    ("Invalidate connection ... (reason: ...)"). psycopg error text is libpq's full message,
    including the server's DETAIL and CONTEXT lines; a connection-ending error raised while the
    setter's internal ALTER ROLE runs could carry that statement, verifier included. Levels are
    restored afterwards.
    """
    saved: list[tuple[logging.Logger, int]] = []
    for name, item in list(logging.root.manager.loggerDict.items()):
        if isinstance(item, logging.Logger) and name.split(".")[0] in _DRIVER_LOGGER_PREFIXES:
            saved.append((item, item.level))
    for name in _DRIVER_LOGGER_PREFIXES:
        logger = logging.getLogger(name)
        if all(logger is not s for s, _ in saved):
            saved.append((logger, logger.level))
    for logger, level in saved:
        logger.setLevel(max(level, logging.WARNING))
    try:
        yield
    finally:
        for logger, level in saved:
            logger.setLevel(level)


def _run_in_transaction(
    engine: Engine,
    precheck: Callable[[Connection], None],
    statements: Sequence[Statement],
    env: PolicyEnv = "test",
) -> None:
    """Pre-checks, the T9 DDL-hook gate and statements in one transaction; any failure rolls back.

    The gate is part of this function, not of its callers: every mutating runner (bootstrap apply
    and teardown, migration apply and rollback) goes through here, so none can omit it, and there
    is no switch for it on the command line or in the environment. Order: the caller's pre-check,
    then the gate (an inspection of the hooks on this same connection and transaction), then the
    first DDL statement.

    Driver errors raised outside ``execute_statements`` (connect, commit, rollback) are converted
    to a value-free ``BootstrapError`` raised outside the ``except`` block (no exception chain).
    """
    failure: str | None = None
    try:
        with quiet_driver_logs(), engine.connect() as conn, conn.begin():
            precheck(conn)
            refusal = hook_gate_refusal(conn, env)
            if refusal is not None:
                raise BootstrapError(refusal)
            execute_statements(conn, statements)
    except SQLAlchemyError as exc:
        failure = _sqlstate(exc) or type(exc).__name__
    finally:
        engine.dispose()
    if failure is not None:
        raise BootstrapError(
            f"Database operation failed ({failure}); nothing was committed unless "
            "'verify' shows otherwise"
        )


def render(kind: EnvKind, backend_dir: Path | None = None) -> list[str]:
    """Dry run: the bootstrap as reviewable SQL. No connection; the password is not read."""
    config = bootstrap_config_from_mapping(read_env_file(kind, backend_dir or BACKEND_DIR))
    return [s.redacted() for s in render_bootstrap(config, RENDER_PLACEHOLDER_VERIFIER)]


def apply(
    kind: EnvKind,
    *,
    confirm_ref: str | None,
    allow_dev: bool = False,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> int:
    bdir = backend_dir or BACKEND_DIR
    settings, app_settings, config = load_context(kind, bdir)
    authorize(
        kind,
        settings,
        mutating=True,
        confirm_ref=confirm_ref,
        allow_dev=allow_dev,
        backend_dir=bdir,
    )
    verifier = scram_sha256_verifier(app_settings.app_db_password)
    statements = render_bootstrap(config, verifier)
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_apply, statements)
    return len(statements)


def teardown(
    kind: EnvKind,
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> int:
    if kind != "test":
        raise BootstrapError("Refusing: teardown is test-only (nexoro-test)")
    bdir = backend_dir or BACKEND_DIR
    settings, _, _ = load_context(kind, bdir)
    authorize(
        kind,
        settings,
        mutating=True,
        confirm_ref=confirm_ref,
        allow_dev=False,
        backend_dir=bdir,
    )
    statements = render_teardown()
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    _run_in_transaction(engine, precheck_teardown, statements)
    return len(statements)


def verify(
    kind: EnvKind,
    *,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> list[CheckResult]:
    bdir = backend_dir or BACKEND_DIR
    settings, _, config = load_context(kind, bdir)
    authorize(kind, settings, mutating=False, confirm_ref=None, allow_dev=False, backend_dir=bdir)
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, **_engine_kwargs(settings, engine_factory, resolve)
    )
    failure: str | None = None
    try:
        with quiet_driver_logs(), read_only_transaction(engine) as conn:
            roles = conn.exec_driver_sql(Q_ROLES, (NEXORO_ROLE_NAMES,)).mappings().all()
            names = NEXORO_ROLE_NAMES
            members = conn.exec_driver_sql(Q_MEMBERSHIPS, (names, names)).mappings().all()
            schemas = (
                conn.exec_driver_sql(Q_SCHEMA_ACL, (list(ALL_NEXORO_SCHEMAS),)).mappings().all()
            )
            defaults = conn.exec_driver_sql(Q_DEFAULT_ACL, (list(OWNER_ROLES),)).mappings().all()
            setconfig = conn.exec_driver_sql(Q_ROLE_SETTINGS, (APP_ROLE,)).scalar()
            mig = (
                conn.exec_driver_sql(
                    Q_MIGRATION_PRIVILEGES,
                    (APP_ROLE, SCHEMA_MIGRATIONS, APP_ROLE, SCHEMA_MIGRATIONS),
                )
                .mappings()
                .one()
            )
    except SQLAlchemyError as exc:
        failure = _sqlstate(exc) or type(exc).__name__
    finally:
        engine.dispose()
    if failure is not None:
        raise BootstrapError(f"Read-only verification failed ({failure})")
    return [
        *check_roles(roles, config.connection_limit),
        *check_memberships(members),
        *check_schemas(schemas),
        *check_default_privileges(defaults),
        *check_migration_isolation(bool(mig["usage"]), bool(mig["create"])),
        *check_app_settings(setconfig, config),
    ]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.bootstrap", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "apply", "verify", "teardown"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--env", choices=("test", "dev", "staging"), required=True)
        if name in ("apply", "teardown"):
            cmd.add_argument("--confirm-ref", required=True)
        if name == "apply":
            cmd.add_argument("--allow-dev", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    kind: EnvKind = args.env
    try:
        if args.command == "render":
            for line in render(kind):
                print(line)
        elif args.command == "apply":
            count = apply(kind, confirm_ref=args.confirm_ref, allow_dev=args.allow_dev)
            print(f"Bootstrap applied to nexoro-{kind}: {count} statements in one transaction.")
        elif args.command == "teardown":
            count = teardown(kind, confirm_ref=args.confirm_ref)
            print(f"Teardown applied to nexoro-{kind}: {count} statements in one transaction.")
        else:
            results = verify(kind)
            for result in results:
                status = "PASS" if result.passed else "FAIL"
                detail = f" ({result.detail})" if result.detail else ""
                print(f"[{status}] {result.name}{detail}")
            return 0 if all(r.passed for r in results) else 1
    except (
        BootstrapError,
        DatabaseConfigError,
        TestIsolationError,
        StagingIsolationError,
        EnvFileMissingError,
        EnvFileAmbiguousError,
        ScramError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
