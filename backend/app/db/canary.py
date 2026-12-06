"""SEC-T8b canary: one rolled-back transaction that sends a THROWAWAY SCRAM verifier to TEST.

    python -m app.db.canary --env test|staging --confirm-ref <ref>

Purpose. Show, from the log channels afterwards, whether a verifier sent the way the bootstrap sends
it ever appears in PostgreSQL logs, pgaudit, ``pg_stat_statements`` or platform logs (RR-2). The
verifier here is random, never used for a login, and the whole transaction ends in ROLLBACK, so
nothing persists. It never names ``nexoro_app`` or any Nexoro role or schema.

Why not the bootstrap's own setter. That function is session-temporary and is created by
``CREATE FUNCTION``, DDL that fires the event triggers. This canary uses none: ``CREATE ROLE``,
``SET LOCAL``, ``SELECT set_config(...)``, ``DO`` and ``ROLLBACK`` fire no event trigger. The
verifier travels as a bound parameter of a ``SELECT`` and is then used inside the server by a
``DO`` block's ``EXECUTE 'ALTER ROLE ... PASSWORD ...'``, the same nested-statement exposure as the
bootstrap setter's. What it does NOT reproduce exactly: the call of
``pg_temp.nexoro_set_app_password`` itself (so a logging rule that fires only on that call is not
exercised) and the transaction-local setting that carries the value (an extra place the value
briefly lives).

T9 is NOT bypassed. The canary runs through ``bootstrap._run_in_transaction`` like every other
mutating runner: the pre-check, then the DDL-hook gate, then the statements. While the gate
refuses, so does the canary. Two controls make an empty search meaningful: the throwaway role's
name (DDL is logged in full) and a harmless bound parameter (shows whether parameters are logged).
"""

import argparse
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

from pydantic import SecretStr
from sqlalchemy.engine import Connection

from app.core.env_files import BACKEND_DIR, EnvFileMissingError
from app.db.bootstrap import (
    BootstrapError,
    EngineFactory,
    Resolve,
    _require_bootstrap_role,
    _run_in_transaction,
    _scalars,
    pinned_address,
)
from app.db.bootstrap_sql import PRECHECK_EXISTING_ROLES, Statement
from app.db.engine import create_admin_engine
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.migrate import MigrationEnv, _authorized_settings
from app.db.scram import scram_sha256_verifier, verifier_search_terms

ROLE_PREFIX: Final = "nxcanary_"
ROLE_NAME: Final = re.compile(r"nxcanary_[0-9a-f]{16}")
VERIFIER_GUC: Final = "nxcanary.verifier"
CONTROL_GUC: Final = "nxcanary.control"
_ATTRIBUTES: Final = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"


@dataclass(frozen=True)
class CanaryTerms:
    """What the administrator searches the logs for. Fragments only, never the whole verifier."""

    role: str
    control: str
    salt: str
    key_prefix: str
    generic: str = "SCRAM-SHA-256$"

    @property
    def nested_control(self) -> str:
        """The token inside the nested ``ALTER ROLE ... PASSWORD`` control statement."""
        return self.control + "-nested"


def render_canary(role: str, verifier: SecretStr, control: str) -> list[Statement]:
    """The canary's statements, in order, for ONE transaction that ends in ROLLBACK."""
    if not ROLE_NAME.fullmatch(role):
        raise DatabaseConfigError("The canary role name must be nxcanary_ plus 16 hex digits")

    def guarded(step: str, execute: str) -> str:
        # Each nested statement names itself and reports only its SQLSTATE (never text or values),
        # so a failure tells which statement failed and why without a second login.
        return (
            "  BEGIN\n"
            f"{execute}\n"
            "  EXCEPTION WHEN OTHERS OR query_canceled THEN\n"
            "    RAISE EXCEPTION 'nexoro canary: a nested statement failed'\n"
            f"      USING ERRCODE = 'P0001', DETAIL = 'step={step} sqlstate=' || SQLSTATE;\n"
            "  END;\n"
        )

    set_password = (
        "DO $do$\n"
        "BEGIN\n"
        # Nested-statement control: the SAME statement shape as the verifier one below (a dynamic
        # ALTER ROLE ... PASSWORD with a literal), carrying a harmless random token. If a channel
        # records nested statements, this shows it. (ALTER ROLE ... SET <custom setting> was the
        # first design; Supabase refuses it for the postgres role with 42501, found live on TEST.)
        + guarded(
            "control",
            f"    EXECUTE 'ALTER ROLE ' || pg_catalog.quote_ident('{role}') || ' PASSWORD '\n"
            f"      || pg_catalog.quote_literal(\n"
            f"           pg_catalog.current_setting('{CONTROL_GUC}') || '-nested');",
        )
        + guarded(
            "password",
            f"    EXECUTE 'ALTER ROLE ' || pg_catalog.quote_ident('{role}') || ' PASSWORD '\n"
            f"      || pg_catalog.quote_literal(pg_catalog.current_setting('{VERIFIER_GUC}'));",
        )
        + "END\n"
        "$do$"
    )
    return [
        Statement("bound lock wait", "SET LOCAL lock_timeout = '5s'"),
        Statement("bound statement time", "SET LOCAL statement_timeout = '60s'"),
        # If the client or pooler dies between statements, the server ends the idle transaction.
        Statement("bound idle time", "SET LOCAL idle_in_transaction_session_timeout = '30s'"),
        Statement("create the throwaway role", f"CREATE ROLE {role} NOLOGIN {_ATTRIBUTES}"),
        Statement(
            "control: a harmless bound parameter",
            f"SELECT pg_catalog.set_config('{CONTROL_GUC}', %s, true)",
            params=(SecretStr(control),),
        ),
        Statement(
            "carry the throwaway verifier (bound parameter)",
            f"SELECT pg_catalog.set_config('{VERIFIER_GUC}', %s, true)",
            params=(verifier,),
        ),
        Statement("set the throwaway role's password inside the server", set_password),
        Statement("roll back everything", "ROLLBACK"),
    ]


def _precheck(role: str) -> Callable[[Connection], None]:
    def check(conn: Connection) -> None:
        _require_bootstrap_role(conn)
        if _scalars(conn, PRECHECK_EXISTING_ROLES, ([role],)):
            raise BootstrapError("Refusing: the canary role already exists")

    return check


def run(
    *,
    confirm_ref: str | None,
    env: MigrationEnv = "test",
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    resolve: Resolve | None = None,
) -> CanaryTerms:
    """Authorize (test or staging, each through its own guard), then run the gated canary.

    Exactly one login: one NullPool connection, no repeat attempt in this code, and it is pinned
    to ONE resolved IP address so libpq cannot fall back to a second address (and a second login).
    """
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir, env)  # refuses before any engine exists
    address = pinned_address(settings, resolve)
    role = ROLE_PREFIX + secrets.token_hex(8)
    control = "nxcanary-ctl-" + secrets.token_hex(8)
    verifier = scram_sha256_verifier(secrets.token_urlsafe(32))  # random, never used to log in
    statements = render_canary(role, verifier, control)
    engine = (engine_factory or create_admin_engine)(
        settings, bdir, for_migrations=True, hostaddr=address
    )
    _run_in_transaction(engine, _precheck(role), statements)
    salt, key_prefix = verifier_search_terms(verifier.get_secret_value())
    return CanaryTerms(role=role, control=control, salt=salt, key_prefix=key_prefix)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.canary", description=__doc__)
    parser.add_argument("--env", choices=("test", "staging"), required=True)  # never dev or prod
    parser.add_argument("--confirm-ref", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        terms = run(confirm_ref=args.confirm_ref, env=cast(MigrationEnv, args.env))
    except (BootstrapError, DatabaseConfigError, TestIsolationError, EnvFileMissingError) as exc:
        print(f"ERROR: {exc}")
        return 2
    print(f"Canary ran in one transaction and was rolled back on the {args.env} project.")
    print("Search the log channels for (fragments of a throwaway verifier):")
    print(f"  control, DDL (must appear):        {terms.role}")
    print(f"  control, bound parameter:          {terms.control}")
    print(f"  control, nested ALTER ROLE:        {terms.nested_control}")
    print(f"  verifier salt (must be absent):    {terms.salt}")
    print(f"  verifier key prefix (absent):      {terms.key_prefix}")
    print(f"  any verifier (absent):             {terms.generic}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
