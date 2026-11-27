# ruff: noqa: E501
"""The read-only staging preflight (offline: a fake connection, a synthetic staging file)."""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import psycopg
import pytest

import app.db.staging_preflight as preflight
from app.db.errors import StagingIsolationError
from app.db.inspection import InspectionError
from app.db.inspection_checks import (
    DDL_HOOKS_SECTION,
    Unavailable,
    evaluate_bootstrap_preconditions,
)
from app.db.inspection_sql import (
    INSPECTION_QUERIES,
    Q_EXISTING_ROLES,
    Q_EXISTING_SCHEMAS,
    Q_SESSION,
)
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS
from app.db.staging_preflight import main, run
from app.db.tls_probe import PROBE_FORBIDDEN_ENV
from tests.synthetic import TEST_REF, admin_url, mapping, write_env, write_probe_cas
from tests.test_inspection import Connector
from tests.test_staging_guard import STAGING_REF, staging_values

API_ROLES = [{"rolname": r} for r in ("postgres", "anon", "authenticated", "service_role")]


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in PROBE_FORBIDDEN_ENV:
        monkeypatch.delenv(name, raising=False)
    with (
        patch("psycopg.connect", side_effect=AssertionError("network connection attempted")),
        patch("socket.getaddrinfo", side_effect=AssertionError("DNS lookup attempted")),
    ):
        yield


@pytest.fixture
def backend(tmp_path: Path) -> Path:
    write_probe_cas(tmp_path)
    write_env(tmp_path / ".env.test", mapping())
    write_env(tmp_path / ".env.staging", staging_values())
    return tmp_path


def connector(**answers: Any) -> Connector:
    return Connector({Q_EXISTING_ROLES: API_ROLES, Q_EXISTING_SCHEMAS: [], **answers})


def by_name(findings: list[Any], section: str) -> dict[str, Any]:
    return {f.name: f for f in findings if f.section == section}


def test_a_clean_new_project_satisfies_every_bootstrap_precondition(backend: Path) -> None:
    connect = connector()
    findings = run(backend_dir=backend, connect=connect)
    pre = by_name(findings, "bootstrap preconditions")
    assert {f.status for f in pre.values()} == {"OK"}
    assert pre["PostgreSQL major version"].detail.startswith("major=17")
    assert any(f.section == DDL_HOOKS_SECTION for f in findings)  # the summary the apply gate uses


def test_it_connects_once_read_only_with_verify_full_scram_and_runs_only_fixed_selects(
    backend: Path,
) -> None:
    connect = connector()
    run(backend_dir=backend, connect=connect)
    assert len(connect.calls) == 1
    call = connect.calls[0]
    assert call["sslmode"] == "verify-full" and call["require_auth"] == "scram-sha-256"
    conn = connect.conns[0]
    assert ("read_only", True) in conn.events and conn.events[-2:] == [
        ("rollback", None),
        ("close", None),
    ]
    executed = [sql for kind, sql in conn.events if kind == "execute"]
    assert all(
        sql
        in {
            "SAVEPOINT nexoro_inspection",
            "RELEASE SAVEPOINT nexoro_inspection",
            "ROLLBACK TO SAVEPOINT nexoro_inspection",
        }
        or any(sql is q for q in INSPECTION_QUERIES)
        for sql in executed
    ), executed
    assert executed[0] is Q_SESSION


@pytest.mark.parametrize(
    ("version", "roles", "schemas", "name"),
    [
        ("150014", API_ROLES, [], "PostgreSQL major version"),
        ("170011", API_ROLES[:2], [], "required Supabase roles exist"),
        ("170011", [*API_ROLES, {"rolname": ALL_NEXORO_ROLES[0]}], [], "no Nexoro role exists yet"),
        ("170011", API_ROLES, [{"nspname": ALL_NEXORO_SCHEMAS[0]}], "no Nexoro schema exists yet"),
    ],
)
def test_each_unmet_precondition_is_flagged_for_attention(
    version: str, roles: list[Any], schemas: list[Any], name: str
) -> None:
    findings = {f.name: f.status for f in evaluate_bootstrap_preconditions(version, roles, schemas)}
    assert findings[name] == "ATTENTION"
    assert [n for n, s in findings.items() if s != "OK"] == [name]


def test_an_unreadable_catalog_is_unknown_never_ok() -> None:
    result = evaluate_bootstrap_preconditions("170011", Unavailable("42501"), Unavailable("42501"))
    assert {f.status for f in result if f.name != "PostgreSQL major version"} == {"UNKNOWN"}


def test_a_missing_staging_file_is_refused_before_any_connection(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())  # a test file must never stand in for staging
    with pytest.raises(StagingIsolationError):
        run(backend_dir=tmp_path, connect=lambda **_: pytest.fail("connected"))


def test_a_staging_file_pointing_at_the_test_project_is_refused_before_any_connection(
    backend: Path,
) -> None:
    write_env(
        backend / ".env.staging",
        staging_values(
            SUPABASE_PROJECT_REF=TEST_REF,
            SUPABASE_URL=f"https://{TEST_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=TEST_REF),
        ),
    )
    with pytest.raises(StagingIsolationError):
        run(backend_dir=backend, connect=lambda **_: pytest.fail("connected"))


def test_a_driver_failure_is_reduced_to_its_sqlstate(backend: Path) -> None:
    def fail(**_: Any) -> Any:
        raise psycopg.OperationalError(f"password for {STAGING_REF} rejected")

    with pytest.raises(InspectionError) as refused:
        run(backend_dir=backend, connect=fail)
    assert STAGING_REF not in str(refused.value) and "password" not in str(refused.value)


def test_the_command_line_takes_no_arguments_and_reports_a_refusal_without_values(
    backend: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env", "test"]) == 2
    with patch.object(preflight, "BACKEND_DIR", backend / "missing"):
        assert main([]) == 2
    out = capsys.readouterr().out
    assert "no arguments" in out and STAGING_REF not in out and TEST_REF not in out


def test_the_module_contains_no_statement_that_could_change_a_database() -> None:
    tree = ast.parse(Path(preflight.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert (
                not node.value.lstrip()
                .upper()
                .startswith(
                    ("CREATE", "ALTER", "DROP", "INSERT", "UPDATE", "DELETE", "GRANT", "REVOKE")
                )
            )
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"execute", "executemany", "exec_driver_sql", "commit"}
