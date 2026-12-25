# ruff: noqa: F811
# F811: shared fixtures are imported from the bootstrap test module, then used by name.
"""T9 structure (offline): no path to DDL exists that does not pass the hook gate.

Static checks read the application source (not behaviour), so adding a new caller of
``execute_statements``, a new mutating entry point or a new engine consumer fails here until the
gate question has been answered on purpose.
"""

import ast
import contextlib
import inspect
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import alembic
import app.db.bootstrap as bootstrap
import app.db.canary as canary
import app.db.context_keys as context_keys
import app.db.hook_gate as hook_gate
import app.db.migrate as migrate
import app.db.seed_admin as seed_admin
import app.db.seed_viewer as seed_viewer
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _hook_gate_passes,
    _no_network,
)

BACKEND = Path(bootstrap.__file__).resolve().parents[2]
APP = BACKEND / "app"
ENV_PY = BACKEND / "alembic" / "env.py"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _enclosing_functions(tree: ast.Module) -> dict[int, str]:
    """Line number of every node -> name of the innermost function containing it."""
    owner: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(fn):
                if hasattr(node, "lineno"):
                    owner[node.lineno] = fn.name
    return owner


def _calls_to(tree: ast.Module, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        )
    ]


def _names(tree: ast.Module, name: str) -> list[ast.Name]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == name]


# ---------------------------------------------------------------- nothing reaches DDL ungated


def test_execute_statements_has_exactly_one_caller_and_it_is_the_gated_runner() -> None:
    callers: list[tuple[str, str]] = []
    for path in sorted(APP.rglob("*.py")):
        tree = _tree(path)
        owners = _enclosing_functions(tree)
        callers += [
            (path.name, owners.get(c.lineno, "<module>"))
            for c in _calls_to(tree, "execute_statements")
        ]
    assert callers == [("bootstrap.py", "_run_in_transaction")]


def test_the_runner_checks_the_gate_before_it_executes_inside_the_transaction() -> None:
    tree = _tree(APP / "db" / "bootstrap.py")
    runner = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_run_in_transaction"
    )
    scope = ast.Module(body=runner.body, type_ignores=[])
    gate, execute = _calls_to(scope, "hook_gate_refusal"), _calls_to(scope, "execute_statements")
    assert len(gate) == 1 and len(execute) == 1
    assert gate[0].lineno < execute[0].lineno
    raises = [n for n in ast.walk(runner) if isinstance(n, ast.Raise)]
    assert any(gate[0].lineno < r.lineno < execute[0].lineno for r in raises)
    transactions = [
        n
        for n in ast.walk(runner)
        if isinstance(n, ast.With) and _calls_to(ast.Module(body=[n], type_ignores=[]), "begin")
    ]
    assert len(transactions) == 1  # both calls sit inside ``conn.begin()``: a raise rolls back
    inside = transactions[0]
    assert inside.lineno <= gate[0].lineno and execute[0].lineno <= (inside.end_lineno or 0)


def test_only_the_four_mutating_runners_reach_the_transaction_runner() -> None:
    reached: set[tuple[str, str]] = set()
    for path in sorted(APP.rglob("*.py")):
        tree = _tree(path)
        owners = _enclosing_functions(tree)
        reached |= {
            (path.name, owners.get(c.lineno, "<module>"))
            for c in _calls_to(tree, "_run_in_transaction")
        }
    assert reached == {
        ("bootstrap.py", "apply"),
        ("bootstrap.py", "teardown"),
        ("migrate.py", "apply"),
        ("migrate.py", "rollback"),
        ("canary.py", "run"),  # SEC-T8b: rolled-back canary, still behind the T9 gate
        ("context_keys.py", "_run"),  # signing-key load, retire, revoke: one shared runner
        ("seed_admin.py", "apply"),  # S8-T04: once-only first platform admin, staging only
        ("seed_viewer.py", "apply"),  # S8-T09: one client's viewer service identity, staging only
    }


def test_every_mutating_entry_point_is_known_and_covered() -> None:
    """A public function that takes ``confirm_ref`` runs SQL; each is one of the gated seven."""
    mutating = set()
    for module in (bootstrap, migrate, canary, context_keys, seed_admin, seed_viewer):
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if (
                not name.startswith("_")
                and fn.__module__ == module.__name__
                and "confirm_ref" in inspect.signature(fn).parameters
            ):
                if name != "authorize":  # validates a target; it never runs SQL
                    mutating.add((module.__name__.rsplit(".", 1)[1], name))
    assert mutating == {
        ("bootstrap", "apply"),
        ("bootstrap", "teardown"),
        ("migrate", "apply"),
        ("migrate", "rollback"),
        ("canary", "run"),
        ("context_keys", "load"),
        ("context_keys", "retire"),
        ("context_keys", "revoke"),
        ("seed_admin", "apply"),
        ("seed_viewer", "apply"),
    }


def test_engines_are_built_only_by_the_gated_runners_and_alembic() -> None:
    users = {
        path.name
        for path in APP.rglob("*.py")
        if path.name != "engine.py" and _names(_tree(path), "create_admin_engine")
    }
    assert users == {
        "bootstrap.py",
        "migrate.py",
        "canary.py",
        "context_keys.py",
        "catalog_check.py",
        "seed_viewer.py",
        "seed_admin.py",  # builds its engine like migrate.py and hands it to the gated runner
    }
    assert _names(_tree(ENV_PY), "create_admin_engine")  # the third consumer, checked below


# ---------------------------------------------------------------- rollback on refusal


@pytest.mark.parametrize("failure", ["refusal", "crash"])
def test_a_gate_failure_rolls_back_and_runs_no_statement(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    executed: list[str] = []
    monkeypatch.setattr(bootstrap, "execute_statements", lambda conn, s: executed.append("ddl"))

    def gate(conn: Any, env: str = "test") -> str | None:
        if failure == "crash":
            raise RuntimeError("gate crashed")
        return "Refusing (T9 DDL-hook gate): BLOCKED"

    monkeypatch.setattr(bootstrap, "hook_gate_refusal", gate)
    conn = FakeConn({})
    engine = FakeEngine(conn)
    expected = bootstrap.BootstrapError if failure == "refusal" else RuntimeError
    with pytest.raises(expected):
        bootstrap._run_in_transaction(engine, lambda c: None, [])  # type: ignore[arg-type]
    assert executed == []
    assert "rollback" in conn.events and "commit" not in conn.events
    assert engine.disposed


def test_the_real_gate_turns_a_crash_into_a_value_free_refusal() -> None:
    class Exploding:
        def cursor(self, row_factory: Any = None) -> Any:
            raise KeyError("password=hunter2 host=db")

    connection: Any = types.SimpleNamespace(
        connection=types.SimpleNamespace(driver_connection=Exploding())
    )
    refusal = hook_gate.hook_gate_refusal(connection)
    assert refusal is not None and "crashed (KeyError)" in refusal
    assert "hunter2" not in refusal and "host=db" not in refusal


# ---------------------------------------------------------------- Alembic cannot bypass


class _Context:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.config = types.SimpleNamespace(config_file_name=None)

    def is_offline_mode(self) -> bool:
        return False

    def get_x_argument(self, as_dictionary: bool = False) -> dict[str, str]:
        return {"env": "test"}

    def configure(self, **kwargs: Any) -> None:
        self.events.append("configure")

    @contextlib.contextmanager
    def begin_transaction(self) -> Iterator[None]:
        self.events.append("begin")
        yield
        self.events.append("end")

    def run_migrations(self) -> None:
        self.events.append("migrations")


def _drive(
    monkeypatch: pytest.MonkeyPatch, refusal: str | None, *, enabled: bool = True
) -> list[str]:
    """Run alembic/env.py online against fakes; returns the ordered effects it caused."""
    events: list[str] = []

    class Connectable:
        @contextlib.contextmanager
        def connect(self) -> Iterator[object]:
            events.append("connect")
            yield object()

    monkeypatch.setattr(alembic, "context", _Context(events))
    monkeypatch.setattr("app.db.engine.create_admin_engine", lambda *a, **k: Connectable())
    monkeypatch.setattr("app.db.settings.load_database_settings", lambda kind: object())

    def gate(conn: object, env: str = "test") -> str | None:
        events.append("gate")
        return refusal

    monkeypatch.setattr("app.db.hook_gate.hook_gate_refusal", gate)
    source = ENV_PY.read_text(encoding="utf-8")
    if enabled:
        assert "ONLINE_MIGRATIONS_ENABLED = False" in source
        source = source.replace(
            "ONLINE_MIGRATIONS_ENABLED = False", "ONLINE_MIGRATIONS_ENABLED = True"
        )
    try:
        exec(compile(source, str(ENV_PY), "exec"), {"__name__": "alembic_env_under_test"})  # noqa: S102
    except RuntimeError as exc:
        events.append(f"raised: {exc}")
    return events


def test_alembic_online_is_disabled_by_default_and_never_connects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _drive(monkeypatch, None, enabled=False)
    assert len(events) == 1 and events[0].startswith("raised: Online migrations are disabled")


def test_alembic_runs_no_migration_when_the_gate_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    events = _drive(monkeypatch, "Refusing (T9 DDL-hook gate): BLOCKED")
    assert "migrations" not in events
    assert events[:4] == ["connect", "configure", "begin", "gate"]
    assert events[-1] == "raised: Refusing (T9 DDL-hook gate): BLOCKED"


def test_alembic_runs_migrations_only_after_a_passing_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    events = _drive(monkeypatch, None)
    assert events == ["connect", "configure", "begin", "gate", "migrations", "end"]
    assert events.count("gate") == 1
