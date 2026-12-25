# ruff: noqa: F811
# F811: ``backend_dir`` is a fixture imported from the shared test module, then used by name.
"""T9: the DDL-hook gate is fail-closed and wired into every mutating runner (offline).

The real gate runs the real inspection evaluators over a fake driver connection that answers every
catalog query with nothing: no approval is invented, so the gate must refuse. The only place a
passing summary is injected is the single test of the pass/fail decision itself.
"""

import types
from typing import Any

import psycopg
import pytest

import app.db.bootstrap as bootstrap
import app.db.hook_gate as hook_gate
from app.db.bootstrap import BootstrapError, apply, teardown
from app.db.hook_gate import REFUSAL_PREFIX, hook_gate_refusal
from app.db.inspection_checks import DDL_HOOKS_SECTION, Finding
from app.db.inspection_sql import INSPECTION_QUERIES, Q_SESSION, SAVEPOINT_STATEMENTS
from app.db.migrate import apply as migrate_apply
from app.db.migrate import rollback as migrate_rollback
from tests.synthetic import TEST_REF
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _apply_answers,
    _factory,
    _no_network,
    _sql_executed,
    _teardown_answers,
    backend_dir,
)
from tests.test_migrate_runner import apply_answers, rollback_answers

SESSION_ROW = {
    "user_name": "postgres",
    "session_name": "postgres",
    "database_name": "postgres",
    "read_only": "off",
    "isolation": "read committed",
    "server_version_num": "170011",
}


class RawCursor:
    def __init__(self, conn: "RawConn") -> None:
        self.conn = conn
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> "RawCursor":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.executed.append(sql)
        answer = self.conn.answers.get(sql, [])
        if isinstance(answer, Exception):
            raise answer
        self._rows = list(answer)

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class RawConn:
    """A fake psycopg connection: answers by SQL text, records everything it is asked to run."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers: dict[str, Any] = {Q_SESSION: [SESSION_ROW], **(answers or {})}
        self.executed: list[str] = []

    def cursor(self, row_factory: Any = None) -> RawCursor:
        return RawCursor(self)


def _sqlalchemy_like(raw: Any) -> Any:
    return types.SimpleNamespace(connection=types.SimpleNamespace(driver_connection=raw))


# ---------------------------------------------------------------- the gate itself


def test_gate_refuses_when_there_is_no_driver_connection() -> None:
    no_connection: Any = types.SimpleNamespace()
    refusal = hook_gate_refusal(no_connection)
    assert refusal is not None
    assert refusal.startswith(REFUSAL_PREFIX)
    assert "no driver connection" in refusal


def test_gate_refuses_when_nothing_is_approved_and_runs_only_fixed_selects() -> None:
    raw = RawConn()
    refusal = hook_gate_refusal(_sqlalchemy_like(raw))
    assert refusal is not None
    assert "BLOCKED" in refusal
    allowed = {*INSPECTION_QUERIES, *SAVEPOINT_STATEMENTS}
    assert raw.executed
    assert all(sql in allowed for sql in raw.executed)
    writes = ("ALTER", "CREATE", "DROP", "GRANT", "INSERT", "UPDATE", "DELETE")
    assert not any(sql.lstrip().upper().startswith(writes) for sql in raw.executed)


def test_gate_refuses_when_the_session_cannot_be_read() -> None:
    raw = RawConn({Q_SESSION: psycopg.errors.InsufficientPrivilege("denied")})
    refusal = hook_gate_refusal(_sqlalchemy_like(raw))
    assert refusal is not None
    assert "could not read the session" in refusal


def test_gate_failure_is_value_free() -> None:
    savepoint = SAVEPOINT_STATEMENTS[0]
    raw = RawConn({savepoint: psycopg.errors.InFailedSqlTransaction("password=hunter2 host=db")})
    refusal = hook_gate_refusal(_sqlalchemy_like(raw))
    assert refusal is not None
    assert "sqlstate=25P02" in refusal
    assert "hunter2" not in refusal
    assert "host=db" not in refusal


@pytest.mark.parametrize("status", ["ATTENTION", "UNKNOWN", "INFO"])
def test_only_an_ok_summary_passes(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    summary = Finding(DDL_HOOKS_SECTION, "bootstrap DDL hooks", status, "summary text")  # type: ignore[arg-type]
    monkeypatch.setattr(hook_gate, "inspect_event_triggers", lambda session, env="test": [summary])
    refusal = hook_gate_refusal(_sqlalchemy_like(RawConn()))
    assert refusal == REFUSAL_PREFIX + "summary text"


def test_ok_summary_passes_and_a_missing_summary_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = Finding(DDL_HOOKS_SECTION, "bootstrap DDL hooks", "OK", "matches")
    monkeypatch.setattr(hook_gate, "inspect_event_triggers", lambda session, env="test": [ok])
    assert hook_gate_refusal(_sqlalchemy_like(RawConn())) is None
    monkeypatch.setattr(hook_gate, "inspect_event_triggers", lambda session, env="test": [])
    refusal = hook_gate_refusal(_sqlalchemy_like(RawConn()))
    assert refusal is not None
    assert "no single summary" in refusal
    monkeypatch.setattr(hook_gate, "inspect_event_triggers", lambda session, env="test": [ok, ok])
    assert hook_gate_refusal(_sqlalchemy_like(RawConn())) is not None


# ---------------------------------------------------------------- wiring into every runner


def test_the_transaction_runner_orders_precheck_then_gate_then_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate lives in ``_run_in_transaction`` itself, so no caller can leave it out."""
    calls: list[str] = []

    def gate(conn: Any, env: str = "test") -> None:
        calls.append("gate")

    def precheck(conn: Any) -> None:
        calls.append("precheck")

    monkeypatch.setattr(bootstrap, "hook_gate_refusal", gate)
    monkeypatch.setattr(
        bootstrap, "execute_statements", lambda conn, statements: calls.append("statements")
    )
    bootstrap._run_in_transaction(FakeEngine(FakeConn({})), precheck, [])  # type: ignore[arg-type]
    assert calls == ["precheck", "gate", "statements"]


def test_a_failing_precheck_skips_the_gate_and_the_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        bootstrap, "hook_gate_refusal", lambda conn, env="test": calls.append("gate")
    )
    monkeypatch.setattr(
        bootstrap, "execute_statements", lambda conn, statements: calls.append("statements")
    )

    def failing_precheck(conn: Any) -> None:
        raise BootstrapError("precheck refused")

    with pytest.raises(BootstrapError, match="precheck refused"):
        bootstrap._run_in_transaction(FakeEngine(FakeConn({})), failing_precheck, [])  # type: ignore[arg-type]
    assert calls == []


def test_every_mutating_caller_reaches_the_runner_and_nothing_else_executes_ddl() -> None:
    """Structural check: only ``_run_in_transaction`` may call ``execute_statements``."""
    import pathlib

    root = pathlib.Path(bootstrap.__file__).parent
    callers = {
        path.name
        for path in root.glob("*.py")
        if "execute_statements(" in path.read_text(encoding="utf-8") and path.name != "bootstrap.py"
    }
    assert callers == set()
    source = pathlib.Path(bootstrap.__file__).read_text(encoding="utf-8")
    assert source.count("execute_statements(conn, statements)") == 1


def _blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        bootstrap, "hook_gate_refusal", lambda conn, env="test": REFUSAL_PREFIX + "BLOCKED"
    )


def _assert_nothing_changed(conn: FakeConn, ddl_marker: str) -> None:
    assert "rollback" in conn.events
    assert "commit" not in conn.events
    assert not any(ddl_marker in sql for sql in _sql_executed(conn))


def test_bootstrap_apply_is_refused_by_the_gate_before_any_statement(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Any
) -> None:
    _blocked(monkeypatch)
    conn = FakeConn(_apply_answers())
    with pytest.raises(BootstrapError, match="T9"):
        apply(
            "test",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    _assert_nothing_changed(conn, "CREATE ROLE")


def test_bootstrap_teardown_is_refused_by_the_gate_before_any_statement(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Any
) -> None:
    _blocked(monkeypatch)
    conn = FakeConn(_teardown_answers())
    with pytest.raises(BootstrapError, match="T9"):
        teardown(
            "test",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    _assert_nothing_changed(conn, "DROP")


def test_migration_apply_and_rollback_are_refused_by_the_gate(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Any
) -> None:
    _blocked(monkeypatch)
    runner: Any
    selection: dict[str, Any]
    for runner, answers, selection in (
        (migrate_apply, apply_answers(), {}),
        (migrate_rollback, rollback_answers(), {"from_revision": "ds1_0001"}),
    ):
        conn = FakeConn(answers)
        with pytest.raises(BootstrapError, match="T9"):
            runner(
                confirm_ref=TEST_REF,
                backend_dir=backend_dir,
                engine_factory=_factory(FakeEngine(conn)),
                **selection,
            )
        _assert_nothing_changed(conn, "CREATE")
        assert not any("alembic_version" in sql and "INSERT" in sql for sql in _sql_executed(conn))


def test_unstubbed_gate_refuses_a_runner_that_has_no_driver_connection(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Any
) -> None:
    """With the REAL gate wired in, a connection it cannot inspect is never applied to."""
    monkeypatch.setattr(bootstrap, "hook_gate_refusal", hook_gate_refusal)
    conn = FakeConn(_apply_answers())
    with pytest.raises(BootstrapError, match="no driver connection"):
        apply(
            "test",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    _assert_nothing_changed(conn, "CREATE ROLE")
