# ruff: noqa: F811, E501
"""The staging-only viewer service identity seed (offline): statements, guards, one transaction. Nothing connects."""

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import app.db.bootstrap as bootstrap
import app.db.seed_viewer as seed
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

TENANT = UUID("0b6c5a52-6c53-4f1e-9f43-2d1c7a6a1b11")
USER = UUID("b009d523-c7de-4154-b13b-47eb90bfcb11")
IDS = ["--tenant-id", str(TENANT), "--user-id", str(USER)]
pytestmark = pytest.mark.usefixtures("restore_logging")


def sql_of() -> list[str]:
    return [s.sql for s in seed.seed_statements(TENANT, USER)]


def test_only_three_rows_are_written_and_no_policy_grant_or_existing_row_changes() -> None:
    sql = sql_of()
    assert sql[0] == "SET LOCAL ROLE nexoro_owner" and sql[-1] == "RESET ROLE"
    assert sum(text.startswith("INSERT") for text in sql) == 3
    assert not any(
        w in " ".join(sql) for w in ("CREATE POLICY", "DROP POLICY", "GRANT", "UPDATE ", "DELETE")
    )
    assert all(not any(c in text for c in FORBIDDEN_IN_PARAMETERLESS_SQL) for text in sql)


def test_render_connects_to_nothing_and_bad_arguments_are_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert seed.main(["render", *IDS]) == 0
    assert "SET LOCAL ROLE nexoro_owner" in capsys.readouterr().out
    for bad in (
        ["render", "--tenant-id", "x", "--user-id", str(USER)],
        ["render", "--tenant-id", str(TENANT)],
        ["apply", *IDS],  # no --confirm-ref
        ["apply", *IDS, "--confirm-ref", "x", "--env", "test"],  # staging only
    ):
        with pytest.raises(SystemExit):
            seed.main(bad)


def _run(
    monkeypatch: pytest.MonkeyPatch, bdir: Path, conn: FakeConn, gate: str | None = None
) -> tuple[int, list[Any]]:
    seen: list[Any] = []

    def authorized(confirm_ref: str | None, _: Path, env: str = "test") -> DatabaseSettings:
        seen.append((confirm_ref, env))
        return database_settings_from_mapping(mapping())

    monkeypatch.setattr(seed, "_authorized_settings", authorized)
    monkeypatch.setattr(
        bootstrap, "hook_gate_refusal", lambda c, env="test": (seen.append(("gate", env)), gate)[1]
    )
    factory = _factory(FakeEngine(conn))
    return seed.apply(
        TENANT, USER, confirm_ref="ref", backend_dir=bdir, engine_factory=factory
    ), seen


def test_apply_authorizes_staging_and_runs_everything_in_one_transaction(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    conn = FakeConn(rollback_answers(versions=[HEAD]))
    count, seen = _run(monkeypatch, backend_dir, conn)
    assert seen == [("ref", "staging"), ("gate", "staging")]
    assert [sql for sql, _ in conn.executed][-count:] == sql_of()
    assert conn.events == ["begin", "commit"]


@pytest.mark.parametrize(
    ("versions", "gate", "match"),
    [([HEAD], "BLOCKED: hooks", "BLOCKED"), (["rw1_0001"], None, "recorded revision")],
)
def test_a_refused_gate_or_an_old_schema_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    backend_dir: Path,
    versions: list[str],
    gate: str | None,
    match: str,
) -> None:
    conn = FakeConn(rollback_answers(versions=versions))
    with pytest.raises(BootstrapError, match=match):
        _run(monkeypatch, backend_dir, conn, gate)
    assert not any("INSERT" in sql or "NO FORCE" in sql for sql, _ in conn.executed)
