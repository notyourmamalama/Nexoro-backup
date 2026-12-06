# ruff: noqa: F811
# F811: shared fixtures are imported from the bootstrap test module, then used by name.
"""DS-1 smoke test (offline): the checks against a fake that applies the REFERENCE verifier.

The fake database answers ``get_active_user`` the way ``nexoro_sec.verified_principal()`` is
specified (``verify_principal_token``), so these tests prove the smoke test asks the right questions
and reads the answers correctly. They are not evidence about the real server: that is the live run.
"""

import base64
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from app.core.env_files import env_file_path
from app.db import smoke_principal as smoke
from app.db.bootstrap import BootstrapError
from app.db.errors import DatabaseConfigError, StagingIsolationError
from app.db.principal_context import (
    SETTING_NAME,
    KeyStatus,
    PrincipalContextRejected,
    verify_principal_token,
)
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE
from tests.test_bootstrap_tool import _no_network, backend_dir  # noqa: F401 - shared fixtures

SECRET = bytes(range(32, 64))
SECRET_B64 = base64.urlsafe_b64encode(SECRET).decode().rstrip("=")
NOW = 1_800_000_000.0


class OrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("db")
        self.sqlstate = sqlstate


def _error(sqlstate: str) -> OperationalError:
    return OperationalError("x", None, OrigError(sqlstate))


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]], scalar: Any = None) -> None:
        self._rows, self._scalar = rows, scalar

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._scalar


class _Transaction:
    def __init__(self, conn: "FakeDatabase") -> None:
        self.conn = conn
        conn.txid += 1  # a new transaction has a new id
        conn.setting = None

    def rollback(self) -> None:
        self.conn.setting = None  # set_config(..., true) ends with the transaction


class FakeDatabase:
    """One connection that behaves like the DS-1 schema for the user ``nexoro_app``."""

    def __init__(self, key_id: str = "k-1", secret: bytes = SECRET) -> None:
        self.keys = {key_id: (secret, KeyStatus.ACTIVE)}
        self.txid = 100
        self.setting: str | None = None

    def begin(self) -> _Transaction:
        return _Transaction(self)

    def exec_driver_sql(self, sql: str, params: tuple[Any, ...] = ()) -> _Result:
        if sql == smoke._TXID:
            return _Result([], self.txid)
        if sql == smoke._SET_CONTEXT:
            self.setting = params[0]
            return _Result([])
        if sql == smoke._GET_USER:
            try:
                principal = verify_principal_token(self.setting, self.keys, txid=self.txid, now=NOW)
            except PrincipalContextRejected:
                raise _error("42501") from None
            if principal is not None and principal != params[0]:
                raise _error("42501")
            return _Result([])  # the user does not exist
        raise _error("42501")  # nexoro_app has no table or schema access


class FakeEngine:
    def __init__(self, database: FakeDatabase) -> None:
        self.database, self.connects, self.disposed = database, 0, False

    def connect(self) -> "FakeEngine":
        self.connects += 1
        return self

    def __enter__(self) -> FakeDatabase:
        return self.database

    def __exit__(self, *args: object) -> None:
        return None

    def dispose(self) -> None:
        self.disposed = True


def _env(backend_dir: Path, **lines: str) -> None:
    path = env_file_path("test", backend_dir)
    extra = "".join(f"{k}={v}\n" for k, v in lines.items())
    path.write_text(path.read_text(encoding="utf-8") + "\n" + extra, encoding="utf-8")


def _run(backend_dir: Path, engine: FakeEngine, seen: list[dict[str, Any]] | None = None) -> Any:
    def factory(*args: Any, **kwargs: Any) -> Any:
        if seen is not None:
            seen.append(kwargs)
        return engine

    return smoke.run(
        backend_dir=backend_dir,
        engine_factory=factory,
        resolve=lambda host, port: ["203.0.113.10", "203.0.113.11"],
        clock=lambda: NOW,
    )


def test_every_check_passes_against_the_specified_behavior(backend_dir: Path) -> None:
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})
    engine = FakeEngine(FakeDatabase())
    results = _run(backend_dir, engine)
    assert len(results) == 9 and all(r.passed for r in results), [
        r for r in results if not r.passed
    ]
    assert engine.connects == 1 and engine.disposed  # one connection, no retry, disposed


def test_the_connection_is_pinned_to_one_address(backend_dir: Path) -> None:
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})
    seen: list[dict[str, Any]] = []
    _run(backend_dir, FakeEngine(FakeDatabase()), seen)
    assert seen == [{"hostaddr": "203.0.113.10"}]


def test_a_database_that_accepts_a_forged_context_is_reported_as_a_failure(
    backend_dir: Path,
) -> None:
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})
    database = FakeDatabase()
    real = database.exec_driver_sql

    def lax(sql: str, params: tuple[Any, ...] = ()) -> Any:
        if sql == smoke._GET_USER:
            return _Result([])  # accepts anything: the verifier is not checking
        return real(sql, params)

    database.exec_driver_sql = lax  # type: ignore[method-assign]
    results = _run(backend_dir, FakeEngine(database))
    failed = {r.name for r in results if not r.passed}
    assert "tampered signature is refused" in failed and "an expired token is refused" in failed
    assert "valid signed context: zero rows, no error" not in failed


def test_nothing_secret_is_printed(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})
    monkeypatch.setattr(smoke, "BACKEND_DIR", backend_dir)
    results = _run(backend_dir, FakeEngine(FakeDatabase()))
    monkeypatch.setattr(smoke, "run", lambda **_: results)
    assert smoke.main(["--env", "test"]) == 0
    out = capsys.readouterr().out
    assert SECRET_B64 not in out and SECRET.hex() not in out and SETTING_NAME not in out
    assert out.count("[PASS]") == 9 and "[FAIL]" not in out
    with pytest.raises(SystemExit):
        smoke.main(["--env", "dev"])


def test_refusals_happen_before_any_engine(backend_dir: Path) -> None:
    def no_engine(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an engine was built")

    with pytest.raises(DatabaseConfigError, match=KEY_VARIABLE):  # no key in the file
        smoke.run(
            backend_dir=backend_dir, engine_factory=no_engine, resolve=lambda h, p: ["203.0.113.10"]
        )
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})
    with pytest.raises(DatabaseConfigError, match="resolved"):  # pooler does not resolve
        smoke.run(backend_dir=backend_dir, engine_factory=no_engine, resolve=lambda h, p: [])


def test_a_connection_failure_is_reported_without_driver_text(backend_dir: Path) -> None:
    _env(backend_dir, **{KEY_ID_VARIABLE: "k-1", KEY_VARIABLE: SECRET_B64})

    class Broken(FakeEngine):
        def connect(self) -> Any:
            raise _error("28P01")

    with pytest.raises(BootstrapError, match="28P01") as caught:
        _run(backend_dir, Broken(FakeDatabase()))
    assert "password" not in str(caught.value).lower().replace("28p01", "")


def test_staging_uses_the_staging_guard_and_never_the_test_one(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def staging_guard(_: Path) -> Any:
        raise StagingIsolationError("Refusing: staging guard reached")

    def test_guard(_: Path) -> Any:
        raise AssertionError("the TEST guard was used for staging")

    monkeypatch.setattr(smoke, "require_staging_database", staging_guard)
    monkeypatch.setattr(smoke, "require_test_database", test_guard)
    with pytest.raises(StagingIsolationError):
        smoke.run(env="staging", backend_dir=backend_dir)
    assert smoke.main(["--env", "staging"]) == 2
    assert capsys.readouterr().out.startswith("ERROR: Refusing: staging guard")


def test_dev_is_refused_before_any_guard_or_engine(backend_dir: Path) -> None:
    with pytest.raises(DatabaseConfigError, match="test or staging only"):
        smoke.run(env="dev", backend_dir=backend_dir)
