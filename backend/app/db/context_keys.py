# ruff: noqa: S608, E501
# S608: every interpolated value is a module constant (a fixed schema, table or role name).
"""Loader for the principal-context signing keys in ``nexoro_sec.context_keys`` (DS-1), for nexoro-test or,
only with an explicit ``--env staging``, the dedicated staging project.

    python -m app.db.context_keys render  {load|retire|revoke} --env test|staging --kid <kid>
    python -m app.db.context_keys generate --env test|staging  # new key pair into .env.test / .env.staging
    python -m app.db.context_keys load    --env test|staging --confirm-ref <ref>   # key: that env's file
    python -m app.db.context_keys retire  --env test|staging --confirm-ref <ref> --kid <kid>
    python -m app.db.context_keys revoke  --env test|staging --confirm-ref <ref> --kid <kid>

Staging uses ONLY ``backend/.env.staging`` and the staging guard (``app.db.guard.require_staging_database``):
never the test, dev or production file. A staging key that is the same secret as a key in another
environment's file is refused. ``load``, ``retire`` and ``revoke`` need the recorded migration revision to
be ONE row that is ``ds1_0001`` or a later revision of this chain (``migrate.REVISIONS``). Only ``ds1_0001``
defines the keys table; owner decision 2026-12-06: allow them at a later head, because staging was migrated
in one run to ``rw1_0001``. A missing or unknown revision, or more than one row, is still refused.

Lifecycle (DECISIONS S3 point 7): ``load`` inserts a new key as ``active``; ``retire`` turns an
active key into ``retiring`` (still verified); ``revoke`` turns a retiring key into ``revoked``. A
key never goes back, and a key is never deleted.

Secrets. The key lives in ``backend/.env.test`` or ``backend/.env.staging`` (git-ignored) as ``NEXORO_PRINCIPAL_KEY_ID`` and
``NEXORO_PRINCIPAL_KEY``. ``generate`` writes a fresh pair there (32 random bytes, base64url) and
refuses when either name is already present; it prints the key id only. ``load`` reads exactly those
two names from that file (``read_env_file(..., keys)``), validates them with
``app.db.wiring.load_context_key``, and sends the secret to the server only as the bound parameter
of ``decode(%s, 'hex')``. The secret is never printed and never in SQL text. ``render`` reads no
file and shows a redacted placeholder.

Safety, in the order it runs, all inside ONE transaction through ``bootstrap._run_in_transaction``
(so the T9 DDL-hook gate runs between the pre-check and the first statement, unchanged):

- authorization: ``--env test`` (Part C guard) or ``--env staging`` (staging guard), ``--confirm-ref`` equal
  to the project ref;
- pre-checks, as the owners they need (``postgres`` has no USAGE on these schemas): migration
  ``ds1_0001`` or a later revision is the recorded revision; the key table exists; the table is locked in SHARE ROW
  EXCLUSIVE mode (readers such as the verifier are not blocked, other writers wait); then the rule
  of the command: ``load`` refuses a known key id, a secret already stored under any id, and a third
  live (not revoked) key; ``retire`` needs the key active and another active key to remain;
  ``revoke`` needs the key retiring. The checked row is locked, so nothing can change before the
  statement that uses it;
- statements, with ``SET LOCAL ROLE nexoro_sec_owner`` only around the write.

Limit: a bound parameter is visible to whatever records bound parameters (the same open question as
the bootstrap's verifier, SEC-T8b). Use this only with a key you accept to place under that risk.
"""

import argparse
import base64
import secrets
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import SecretStr
from sqlalchemy.engine import Connection

from app.core.env_files import (
    BACKEND_DIR,
    PRODUCTION_FILE_NAME,
    EnvFileAmbiguousError,
    EnvFileMissingError,
    EnvKind,
    env_file_path,
    read_env_file,
    read_env_file_unambiguous,
    read_value_at,
)
from app.db.bootstrap import (
    BootstrapError,
    EngineFactory,
    _require_bootstrap_role,
    _run_in_transaction,
    _scalars,
)
from app.db.bootstrap_sql import Statement
from app.db.engine import create_admin_engine
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.guard import require_staging_database
from app.db.migrate import (
    PRECHECK_VERSION_TABLE,
    PRECHECK_VERSIONS,
    REVISIONS,
    MigrationEnv,
    _authorized_settings,
)
from app.db.names import OWNER_ROLE, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_context import MIN_KEY_BYTES, ContextKey
from app.db.principal_sql import REVISION
from app.db.wiring import (
    DISPATCHER_KEY_ID_VARIABLE,
    DISPATCHER_KEY_VARIABLE,
    KEY_ID_VARIABLE,
    KEY_VARIABLE,
    load_context_key,
)

Action = Literal["load", "retire", "revoke"]
KEYS: Final = f"{SCHEMA_SEC}.context_keys"
MAX_LIVE_KEYS: Final = 2  # one signing (active) key and one still-verified (retiring) key
_KID_PLACEHOLDER: Final = "example-key-id"
ENV_CHOICES: Final = ("test", "staging")  # no dev, no production
# Two signing keys exist in a deployment: the API's and the dispatcher's own (a distinct id and secret, loaded
# into the same table, so each can be retired or revoked alone). ``--key`` selects which pair of names a
# ``generate`` or ``load`` uses; ``retire`` and ``revoke`` name a key id and need no selector.
KEY_PAIRS: Final = {
    "api": (KEY_ID_VARIABLE, KEY_VARIABLE),
    "dispatcher": (DISPATCHER_KEY_ID_VARIABLE, DISPATCHER_KEY_VARIABLE),
}
KeyName = Literal["api", "dispatcher"]

INSERT_KEY: Final = (
    f"INSERT INTO {KEYS} (kid, secret, status) VALUES (%s, pg_catalog.decode(%s, 'hex'), 'active')"
)
RETIRE_KEY: Final = f"UPDATE {KEYS} SET status = 'retiring' WHERE kid = %s AND status = 'active'"
REVOKE_KEY: Final = f"UPDATE {KEYS} SET status = 'revoked' WHERE kid = %s AND status = 'retiring'"

LOCK_KEYS: Final = f"LOCK TABLE {KEYS} IN SHARE ROW EXCLUSIVE MODE"
COUNT_KID: Final = f"SELECT pg_catalog.count(*) FROM {KEYS} WHERE kid = %s"
COUNT_SECRET: Final = (
    f"SELECT pg_catalog.count(*) FROM {KEYS} WHERE secret = pg_catalog.decode(%s, 'hex')"
)
COUNT_LIVE: Final = f"SELECT pg_catalog.count(*) FROM {KEYS} WHERE status <> 'revoked'"
COUNT_OTHER_ACTIVE: Final = (
    f"SELECT pg_catalog.count(*) FROM {KEYS} WHERE status = 'active' AND kid <> %s"
)
LOCK_ROW: Final = f"SELECT status FROM {KEYS} WHERE kid = %s FOR UPDATE"
KEYS_TABLE_EXISTS: Final = f"SELECT pg_catalog.to_regclass('{KEYS}') IS NOT NULL"


def _kid(value: str) -> str:
    """A key id exactly as the table's CHECK accepts it, or a value-free refusal."""
    try:
        return ContextKey(value, b"\x00" * MIN_KEY_BYTES).kid
    except ValueError:
        raise DatabaseConfigError("The key id must match [A-Za-z0-9._-]{1,64}") from None


def _as_sec_owner(*statements: Statement) -> list[Statement]:
    return [
        Statement(f"act as {SEC_OWNER_ROLE}", f"SET LOCAL ROLE {SEC_OWNER_ROLE}"),
        *statements,
        Statement("back to the migration role", "RESET ROLE"),
    ]


def render_statements(
    action: Action, kid: str, secret_hex: SecretStr | None = None
) -> list[Statement]:
    """The statements of one command. ``secret_hex`` is needed (and only used) by ``load``."""
    kid = _kid(kid)
    bounds = [
        Statement("bound lock wait", "SET LOCAL lock_timeout = '5s'"),
        Statement("bound statement time", "SET LOCAL statement_timeout = '60s'"),
        Statement("bound idle time", "SET LOCAL idle_in_transaction_session_timeout = '30s'"),
    ]
    if action == "load":
        if secret_hex is None:
            raise DatabaseConfigError("load needs the signing key")
        write = Statement(
            "insert the signing key as active (bound parameters)",
            INSERT_KEY,
            params=(SecretStr(kid), secret_hex),
        )
    elif action == "retire":
        write = Statement("mark the key retiring", RETIRE_KEY, params=(SecretStr(kid),))
    else:
        write = Statement("mark the key revoked", REVOKE_KEY, params=(SecretStr(kid),))
    return [*bounds, *_as_sec_owner(write)]


def render(action: Action, kid: str) -> list[str]:
    """Dry run. No environment, no file, no connection: the secret is a fixed placeholder."""
    placeholder = SecretStr("00" * MIN_KEY_BYTES) if action == "load" else None
    return [s.redacted() for s in render_statements(action, kid, placeholder)]


# ---------------------------------------------------------------- pre-checks


def _count(conn: Connection, sql: str, *params: str) -> int:
    value = conn.exec_driver_sql(sql, params).scalar()
    return int(value) if isinstance(value, int) else -1  # anything odd never equals a pass


def precheck(action: Action, kid: str, secret_hex: str | None) -> Callable[[Connection], None]:
    def check(conn: Connection) -> None:
        _require_bootstrap_role(conn)
        conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
        # The migration record lives in nexoro_migrations (owner nexoro_owner), the keys in
        # nexoro_sec (owner nexoro_sec_owner); postgres has USAGE on neither.
        conn.exec_driver_sql(f"SET LOCAL ROLE {OWNER_ROLE}")
        if conn.exec_driver_sql(PRECHECK_VERSION_TABLE).scalar() is not True:
            raise BootstrapError("Refusing: the DS-1 migration is not recorded as applied")
        if not _revision_allowed(_scalars(conn, PRECHECK_VERSIONS, ())):
            raise BootstrapError(
                f"Refusing: the recorded revision is not {REVISION} or a later revision of this chain"
            )
        conn.exec_driver_sql("RESET ROLE")
        conn.exec_driver_sql(f"SET LOCAL ROLE {SEC_OWNER_ROLE}")
        if conn.exec_driver_sql(KEYS_TABLE_EXISTS).scalar() is not True:
            raise BootstrapError("Refusing: the signing keys table does not exist")
        conn.exec_driver_sql(LOCK_KEYS)
        _rule(conn, action, kid, secret_hex)
        conn.exec_driver_sql("RESET ROLE")  # the hook gate and the statements start as postgres

    return check


def _revision_allowed(recorded: list[Any]) -> bool:
    """Exactly one recorded revision, and it is ``REVISION`` or a later one of the known chain."""
    ids = [r.id for r in REVISIONS]
    return (
        len(recorded) == 1 and recorded[0] in ids and ids.index(recorded[0]) >= ids.index(REVISION)
    )


def _rule(conn: Connection, action: Action, kid: str, secret_hex: str | None) -> None:
    if action == "load":
        if secret_hex is None:
            raise BootstrapError("Refusing: no signing key was supplied")
        if _count(conn, COUNT_KID, kid) != 0:
            raise BootstrapError("Refusing: a key with this id already exists")
        if _count(conn, COUNT_SECRET, secret_hex) != 0:
            raise BootstrapError("Refusing: this key is already stored under another id")
        if _count(conn, COUNT_LIVE) >= MAX_LIVE_KEYS:
            raise BootstrapError(
                f"Refusing: {MAX_LIVE_KEYS} keys are already live; revoke a retiring key first"
            )
        return
    status = conn.exec_driver_sql(LOCK_ROW, (kid,)).scalar()  # locks the row until the end
    if action == "retire":
        if status != "active":
            raise BootstrapError("Refusing: only an active key can be retired")
        if _count(conn, COUNT_OTHER_ACTIVE, kid) < 1:
            raise BootstrapError("Refusing: retiring the only active key would leave none to sign")
        return
    if status != "retiring":
        raise BootstrapError("Refusing: only a retiring key can be revoked")


# ---------------------------------------------------------------- commands


def _refuse_shared_key(secret: bytes, backend_dir: Path, which: KeyName = "api") -> None:
    """A staging signing key must not be the key of the test, dev or production file (a copied credential
    would let one environment's tokens be accepted by another). Value-free refusal."""
    for kind in ("test", "dev"):
        path = env_file_path(kind, backend_dir)
        other = read_value_at(path, KEY_VARIABLE) if path.is_file() else None
        _same_secret(secret, other, kind)
    production = backend_dir / PRODUCTION_FILE_NAME
    _same_secret(
        secret,
        read_value_at(production, KEY_VARIABLE) if production.is_file() else None,
        "production",
    )
    # the API key and the dispatcher key of ONE environment must also be different secrets
    other_ids = KEY_PAIRS["dispatcher" if which == "api" else "api"]
    staging = env_file_path("staging", backend_dir)
    if staging.is_file():
        _same_secret(secret, read_value_at(staging, other_ids[1]), "other staging (api/dispatcher)")


def _same_secret(secret: bytes, other: str | None, label: str) -> None:
    if not other:
        return
    found = load_context_key({KEY_ID_VARIABLE: "compare", KEY_VARIABLE: other})
    if found is None:
        return
    if found.secret == secret:
        raise DatabaseConfigError(
            f"Refusing: the staging signing key is the same as the {label} key"
        )


def _run(
    action: Action,
    kid: str,
    secret_hex: SecretStr | None,
    confirm_ref: str | None,
    backend_dir: Path | None,
    engine_factory: EngineFactory | None,
    env: MigrationEnv = "test",
    which: KeyName = "api",
) -> None:
    bdir = backend_dir or BACKEND_DIR
    settings = _authorized_settings(confirm_ref, bdir, env)  # refuses before any engine exists
    if env == "staging" and secret_hex is not None:
        _refuse_shared_key(bytes.fromhex(secret_hex.get_secret_value()), bdir, which)
    statements = render_statements(action, kid, secret_hex)
    engine = (engine_factory or create_admin_engine)(settings, bdir, for_migrations=True)
    raw = secret_hex.get_secret_value() if secret_hex is not None else None
    _run_in_transaction(engine, precheck(action, _kid(kid), raw), statements)


def load(
    environ: Mapping[str, str],
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    env: MigrationEnv = "test",
    which: KeyName = "api",
) -> str:
    """Insert the key in ``environ`` as ``active``. Returns its key id (never the secret)."""
    id_name, key_name = KEY_PAIRS[which]
    key = load_context_key(environ, id_name, key_name)
    if key is None:
        raise DatabaseConfigError(f"{id_name} and {key_name} are not set")
    _run(
        "load", key.kid, SecretStr(key.secret.hex()), confirm_ref, backend_dir, engine_factory,
        env, which,
    )  # fmt: skip
    return key.kid


def retire(
    kid: str,
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    env: MigrationEnv = "test",
) -> None:
    _run("retire", kid, None, confirm_ref, backend_dir, engine_factory, env)


def revoke(
    kid: str,
    *,
    confirm_ref: str | None,
    backend_dir: Path | None = None,
    engine_factory: EngineFactory | None = None,
    env: MigrationEnv = "test",
) -> None:
    _run("revoke", kid, None, confirm_ref, backend_dir, engine_factory, env)


def generate(
    *,
    backend_dir: Path | None = None,
    kid: str | None = None,
    env: MigrationEnv = "test",
    which: KeyName = "api",
) -> str:
    """Append a fresh key pair to the env file of ``env`` (test or staging, never another). Returns the key
    id, never the secret. For staging the file must already be a valid, isolated staging file."""
    if env not in ("test", "staging"):
        raise DatabaseConfigError("Refusing: the environment must be 'test' or 'staging'")
    bdir = backend_dir or BACKEND_DIR
    kind: EnvKind = env
    id_name, key_name = KEY_PAIRS[which]
    if env == "staging":
        try:
            require_staging_database(
                bdir
            )  # the file exists, is staging, and is not test/dev/production
            present = read_env_file_unambiguous(kind, bdir, (id_name, key_name))
        except EnvFileAmbiguousError as exc:
            raise DatabaseConfigError(f"Refusing: {exc}") from None
        except StagingIsolationError as exc:
            raise DatabaseConfigError(str(exc)) from None
    else:
        present = read_env_file(kind, bdir, (id_name, key_name))
    path = env_file_path(kind, bdir)
    if present:
        raise DatabaseConfigError(
            f"Refusing: {id_name} or {key_name} is already in backend/{path.name}"
        )
    prefix = env if which == "api" else f"{env}-{which}"
    new_kid = _kid(kid or f"{prefix}-{secrets.token_hex(4)}")
    secret = base64.urlsafe_b64encode(secrets.token_bytes(MIN_KEY_BYTES)).rstrip(b"=").decode()
    if env == "staging":
        _refuse_shared_key(base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4)), bdir, which)
    text = path.read_text(encoding="utf-8")
    separator = "" if text == "" or text.endswith("\n") else "\n"
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"{separator}{id_name}={new_kid}\n{key_name}={secret}\n")
    return new_kid


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.context_keys", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("render")
    show.add_argument("action", choices=("load", "retire", "revoke"))
    show.add_argument("--kid", required=True)
    sub.add_parser("generate")
    for name in ("load", "retire", "revoke"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--confirm-ref", required=True)
        if name != "load":
            cmd.add_argument("--kid", required=True)
    for name in ("generate", "load"):
        sub.choices[name].add_argument("--key", choices=tuple(KEY_PAIRS), default="api")
    for cmd in sub.choices.values():
        cmd.add_argument("--env", choices=ENV_CHOICES, required=True)  # explicit; never inferred
    return parser


def _target(env: str) -> str:
    return "staging" if env == "staging" else "nexoro-test"


def _file(env: str) -> str:
    return env_file_path("staging" if env == "staging" else "test").name


def _keys_of(env: str, which: str = "api") -> dict[str, str]:
    """The two key names of the selected pair from that environment's own file only."""
    names = KEY_PAIRS[which]
    if env == "staging":
        return read_env_file_unambiguous("staging", BACKEND_DIR, names)
    return read_env_file("test", BACKEND_DIR, names)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "render":
            for line in render(args.action, args.kid):
                print(line)
        elif args.command == "generate":
            new = generate(env=args.env, which=args.key)
            print(f"Key {new} written to backend/{_file(args.env)} (the secret is not shown)")
        elif args.command == "load":
            keys = _keys_of(args.env, args.key)
            kid = load(keys, confirm_ref=args.confirm_ref, env=args.env, which=args.key)
            print(f"Signing key {kid} loaded as active on {_target(args.env)}: one transaction")
        elif args.command == "retire":
            retire(args.kid, confirm_ref=args.confirm_ref, env=args.env)
            print(f"Signing key {args.kid} is now retiring on {_target(args.env)}: one transaction")
        else:
            revoke(args.kid, confirm_ref=args.confirm_ref, env=args.env)
            print(f"Signing key {args.kid} is now revoked on {_target(args.env)}: one transaction")
    except (
        BootstrapError,
        DatabaseConfigError,
        TestIsolationError,
        StagingIsolationError,
        EnvFileMissingError,
        EnvFileAmbiguousError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
