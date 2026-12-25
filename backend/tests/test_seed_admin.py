# ruff: noqa: F811, E501
"""The staging-only first-platform-admin seed (offline): statements, guards, one transaction.

A fake engine records every statement; nothing connects and no env file is read.
"""

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import app.db.bootstrap as bootstrap
import app.db.seed_admin as seed
from app.db.bootstrap import BootstrapError
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL
from app.db.migrate import HEAD
from app.db.settings import DatabaseSettings, database_settings_from_mapping
from tests.synthetic import mapping
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _no_network,
    backend_dir,
)
from tests.test_migrate_runner import rollback_answers

USER = UUID("b009d523-c7de-4154-b13b-47eb90bfcb11")
pytestmark = pytest.mark.usefixtures("restore_logging")


def sql_of(user: UUID = USER) -> list[str]:
    return [s.sql for s in seed.seed_statements(user)]


def index(fragment: str, sql: list[str]) -> int:
    hits = [i for i, text in enumerate(sql) if fragment in text]
    assert len(hits) == 1, (fragment, hits)
    return hits[0]


# ------------------------------------------------------------------- the statements


def test_the_write_is_owner_scoped_ordered_and_touches_only_two_rows() -> None:
    sql = sql_of()
    assert sql[0] == "SET LOCAL ROLE nexoro_owner" and sql[-1] == "RESET ROLE"
    users_off = index("ALTER TABLE nexoro.users NO FORCE", sql)
    audit_off = index("ALTER TABLE nexoro.audit_logs NO FORCE", sql)
    insert_user = index("INSERT INTO nexoro.users (id, is_platform_admin)", sql)
    insert_audit = index("INSERT INTO nexoro.audit_logs", sql)
    users_on = index("ALTER TABLE nexoro.users FORCE", sql)
    audit_on = index("ALTER TABLE nexoro.audit_logs FORCE", sql)
    guard_admin = index("a platform admin already exists", sql)
    guard_user = index("the user row already exists", sql)
    assert max(users_off, audit_off) < min(guard_admin, guard_user) < insert_user < insert_audit
    assert insert_audit < min(users_on, audit_on)  # FORCE is back on only after both writes
    assert index("the seeded rows are not as expected", sql) < min(
        users_on, audit_on
    )  # read while unforced
    assert index("RLS is not enabled and forced", sql) > max(users_on, audit_on)
    assert sum(text.lstrip().startswith("INSERT") for text in sql) == 2
    assert not any(
        w in " ".join(sql) for w in ("CREATE POLICY", "DROP POLICY", "GRANT", "UPDATE ", "DELETE")
    )


def test_the_user_is_a_parsed_uuid_and_the_sql_is_parameterless_safe() -> None:
    sql = sql_of()
    assert all(not any(c in text for c in FORBIDDEN_IN_PARAMETERLESS_SQL) for text in sql)
    assert f"VALUES ('{USER}'::uuid, true)" in sql[index("INSERT INTO nexoro.users", sql)]
    assert "tool', 'app.db.seed_admin'" in sql[index("INSERT INTO nexoro.audit_logs", sql)]


def test_the_policy_snapshot_is_compared_by_name_not_count() -> None:
    sql = sql_of()
    assert "pg_policies" in sql[1] and "nexoro.seed_policies" in sql[1]
    assert "IS DISTINCT FROM pg_catalog.current_setting('nexoro.seed_policies')" in sql[-2]


def test_render_connects_to_nothing_and_a_bad_user_id_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert seed.main(["render", "--user-id", str(USER)]) == 0
    assert "SET LOCAL ROLE nexoro_owner" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        seed.main(["render", "--user-id", "not-a-uuid"])
    with pytest.raises(SystemExit):  # there is no way to name the test project or any other env
        seed.main(["apply", "--user-id", str(USER), "--confirm-ref", "x", "--env", "test"])


# ------------------------------------------------------------------- the run


def _answers() -> dict[str, Any]:
    return rollback_answers(versions=[HEAD])


def _run(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path, conn: FakeConn, *, gate: str | None = None
) -> tuple[int, FakeEngine, list[Any]]:
    seen: list[Any] = []

    def authorized(confirm_ref: str | None, bdir: Path, env: str = "test") -> DatabaseSettings:
        seen.append((confirm_ref, env))
        return database_settings_from_mapping(mapping())

    monkeypatch.setattr(seed, "_authorized_settings", authorized)
    monkeypatch.setattr(
        bootstrap, "hook_gate_refusal", lambda c, env="test": (seen.append(("gate", env)), gate)[1]
    )
    engine = FakeEngine(conn)
    count = seed.apply(
        USER, confirm_ref="ref", backend_dir=backend_dir, engine_factory=_factory(engine)
    )
    return count, engine, seen


def test_apply_authorizes_staging_runs_the_gate_for_staging_then_all_statements_in_one_tx(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    conn = FakeConn(_answers())
    count, engine, seen = _run(monkeypatch, backend_dir, conn)
    assert seen == [("ref", "staging"), ("gate", "staging")]
    assert count == len(seed.seed_statements(USER))
    executed = [sql for sql, _ in conn.executed]
    assert executed[-count:] == sql_of()
    assert conn.events == ["begin", "commit"]  # one transaction, committed once


def test_a_refused_gate_writes_nothing(monkeypatch: pytest.MonkeyPatch, backend_dir: Path) -> None:
    conn = FakeConn(_answers())
    with pytest.raises(BootstrapError, match="BLOCKED"):
        _run(monkeypatch, backend_dir, conn, gate="BLOCKED: hooks")
    assert not any("INSERT" in sql for sql, _ in conn.executed)


def test_a_failing_statement_rolls_back_and_names_only_the_failure(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    conn = FakeConn(_answers(), fail_on="INSERT INTO nexoro.audit_logs")
    with pytest.raises(BootstrapError):
        _run(monkeypatch, backend_dir, conn)
    assert "commit" not in conn.events and "rollback" in conn.events
    assert not any(
        "FORCE ROW LEVEL SECURITY" in sql and "NO FORCE" not in sql for sql, _ in conn.executed
    )


def test_a_database_not_at_head_is_refused_before_the_write(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    conn = FakeConn(rollback_answers(versions=["rw1_0001"]))
    with pytest.raises(BootstrapError, match="recorded revision"):
        _run(monkeypatch, backend_dir, conn)
    assert not any("INSERT" in sql or "NO FORCE" in sql for sql, _ in conn.executed)
