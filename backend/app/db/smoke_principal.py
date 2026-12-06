"""DS-1 end-to-end smoke test on nexoro-test or nexoro-staging as ``nexoro_app``, ONE login.

    python -m app.db.smoke_principal --env test|staging

What it proves, in separate transactions on that one connection (a random user id that does not
exist, so every successful lookup returns ZERO rows):

- a validly signed context for the user is accepted (no error, zero rows): signature, key lookup,
  transaction binding and expiry all passed inside ``nexoro_sec.verified_principal()``;
- no context: zero rows; a context for another user, a tampered signature, a padded (non-canonical)
  signature, a token for another transaction and an expired token are each refused with SQLSTATE
  42501;
- ``nexoro_app`` cannot read the identity tables or the signing keys directly (42501).

Nothing is written (every transaction is rolled back). Only SQLSTATE codes and PASS/FAIL are
printed: never a token, the key or any row. Test or staging only, each behind its own guard (Part C,
or ``require_staging_database``): ``nexoro_app`` credentials and the signing key come from that
environment's own file (``backend/.env.test`` or ``backend/.env.staging``); the connection is
pinned to one pooler address so libpq cannot fall back to a second one (a second login).
"""

import argparse
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.core.env_files import BACKEND_DIR, EnvFileMissingError, EnvKind, read_env_file
from app.db.bootstrap import BootstrapError, Resolve, pinned_address
from app.db.bootstrap_config import app_role_settings_from_mapping
from app.db.composition import APP_PASSWORD_VARIABLE
from app.db.engine import create_app_engine
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.guard import require_staging_database, require_test_database
from app.db.principal_context import SETTING_NAME, PrincipalContextSigner
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE, load_context_key

_TXID = "SELECT pg_catalog.txid_current()"
_SET_CONTEXT = f"SELECT pg_catalog.set_config('{SETTING_NAME}', %s, true)"
_GET_USER = "SELECT user_id FROM nexoro_auth.get_active_user(%s)"
_READ_USERS = "SELECT 1 FROM nexoro.users LIMIT 1"
_READ_KEYS = "SELECT 1 FROM nexoro_sec.context_keys LIMIT 1"
_DENIED = "42501"

TokenFor = Callable[[int], str | None]


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


def _sqlstate(error: BaseException) -> str:
    state = getattr(getattr(error, "orig", error), "sqlstate", None)
    return state if isinstance(state, str) else type(error).__name__


def _attempt(conn: Connection, name: str, work: Callable[[], int], expect: str | int) -> Check:
    """One transaction, always rolled back: ``work`` returns a row count; ``expect`` is that count
    or the SQLSTATE the server must answer with."""
    outcome: str | int
    transaction = conn.begin()
    try:
        outcome = work()
    except SQLAlchemyError as error:
        outcome = _sqlstate(error)
    finally:
        transaction.rollback()
    return Check(name, outcome == expect, f"expected {expect}, got {outcome}")


def _lookup(conn: Connection, asked: uuid.UUID, token: TokenFor) -> Callable[[], int]:
    def work() -> int:
        txid = int(conn.exec_driver_sql(_TXID).scalar_one())
        value = token(txid)
        if value is not None:
            conn.exec_driver_sql(_SET_CONTEXT, (value,))
        return len(conn.exec_driver_sql(_GET_USER, (asked,)).all())

    return work


def _tamper(token: str) -> str:
    """The same token with its last character changed (a bad signature or a non-canonical one)."""
    return token[:-1] + ("B" if token[-1] == "A" else "A")


def checks(
    conn: Connection, signer: PrincipalContextSigner, expired: PrincipalContextSigner
) -> list[Check]:
    me, other = uuid.uuid4(), uuid.uuid4()

    def mine(txid: int) -> str | None:
        return signer.sign(me, txid)

    def other_txn(txid: int) -> str | None:
        return signer.sign(me, txid + 1)

    def tampered(txid: int) -> str | None:
        return _tamper(signer.sign(me, txid))

    def padded(txid: int) -> str | None:
        return signer.sign(me, txid) + "="

    def late(txid: int) -> str | None:
        return expired.sign(me, txid)

    def none(txid: int) -> str | None:
        return None

    def read(sql: str) -> Callable[[], int]:
        return lambda: len(conn.exec_driver_sql(sql).all())

    return [
        _attempt(conn, "valid signed context: zero rows, no error", _lookup(conn, me, mine), 0),
        _attempt(conn, "no context: zero rows", _lookup(conn, me, none), 0),
        _attempt(conn, "another user's id is refused", _lookup(conn, other, mine), _DENIED),
        _attempt(conn, "tampered signature is refused", _lookup(conn, me, tampered), _DENIED),
        _attempt(
            conn, "padded (non-canonical) signature is refused", _lookup(conn, me, padded), _DENIED
        ),
        _attempt(
            conn,
            "a token for another transaction is refused",
            _lookup(conn, me, other_txn),
            _DENIED,
        ),
        _attempt(conn, "an expired token is refused", _lookup(conn, me, late), _DENIED),
        _attempt(conn, "nexoro_app cannot read the identity tables", read(_READ_USERS), _DENIED),
        _attempt(conn, "nexoro_app cannot read the signing keys", read(_READ_KEYS), _DENIED),
    ]


def run(
    *,
    env: EnvKind = "test",
    backend_dir: Path | None = None,
    engine_factory: Callable[..., Any] | None = None,
    resolve: Resolve | None = None,
    clock: Callable[[], float] = time.time,
) -> list[Check]:
    bdir = backend_dir or BACKEND_DIR
    if env == "test":
        settings = require_test_database(bdir)  # Part C guard: nexoro-test or refusal
    elif env == "staging":
        settings = require_staging_database(bdir)  # its own file, its own guard
    else:  # never dev or anything else
        raise DatabaseConfigError("the smoke test runs on test or staging only")
    values = read_env_file(env, bdir, (APP_PASSWORD_VARIABLE, KEY_ID_VARIABLE, KEY_VARIABLE))
    key = load_context_key(values)
    if key is None:
        raise DatabaseConfigError(f"{KEY_ID_VARIABLE} and {KEY_VARIABLE} are not set")
    address = pinned_address(settings, resolve)  # refuses before any engine exists
    engine = (engine_factory or create_app_engine)(
        settings, app_role_settings_from_mapping(values), bdir, hostaddr=address
    )
    signer = PrincipalContextSigner(key, clock)
    expired = PrincipalContextSigner(key, lambda: clock() - 120)  # exp is already in the past
    failure: str | None = None
    results: list[Check] = []
    try:
        with engine.connect() as conn:  # the single login of this run
            results = checks(conn, signer, expired)
    except SQLAlchemyError as error:
        failure = _sqlstate(error)
    finally:
        engine.dispose()
    if failure is not None:
        raise BootstrapError(f"The smoke test could not run ({failure})")
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.db.smoke_principal", description=__doc__)
    parser.add_argument("--env", choices=("test", "staging"), required=True)  # never dev
    args = parser.parse_args(argv)
    try:
        results = run(env=args.env)
    except (
        BootstrapError,
        DatabaseConfigError,
        TestIsolationError,
        StagingIsolationError,
        EnvFileMissingError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    for result in results:
        print(f"[{'PASS' if result.passed else 'FAIL'}] {result.name} ({result.detail})")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
