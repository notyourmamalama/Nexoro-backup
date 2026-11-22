# ruff: noqa: E501
# The statements below are verbatim SQL; wrapping them would defeat the exact comparison.
"""The DS-1 change to the approved Phase 1 bootstrap is EXACTLY the delta documented for approval.

``phase1_*_approved.sql`` are verbatim copies of the golden snapshots at commit ``a5a53fb`` (the
offline Stage 1.2a bootstrap, approved as an offline implementation only). This test compares them
with the current snapshots and requires the difference to be exactly the statements listed in
``docs/DS1_BOOTSTRAP_APPROVAL.md``. Anything else (a changed timeout, a new grant, a removed revoke)
fails here, so the approval request cannot silently grow.
"""

import difflib
from pathlib import Path

from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, OWNER_ROLES

FIXTURES = Path(__file__).parent / "fixtures"
DOC = Path(__file__).resolve().parents[2] / "docs" / "DS1_BOOTSTRAP_APPROVAL.md"

BOOTSTRAP_REMOVED = [
    "GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer TO postgres WITH INHERIT FALSE, SET TRUE;",
]
BOOTSTRAP_ADDED = [
    "CREATE ROLE nexoro_auth_definer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;",
    "GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer, nexoro_auth_definer TO postgres WITH INHERIT FALSE, SET TRUE;",
    "CREATE SCHEMA nexoro_auth AUTHORIZATION nexoro_auth_definer;",
    "GRANT USAGE ON SCHEMA nexoro TO nexoro_auth_definer;",
    "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_auth_definer;",
    "SET LOCAL ROLE nexoro_auth_definer;",
    "REVOKE ALL ON SCHEMA nexoro_auth FROM PUBLIC, anon, authenticated, service_role;",
    "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;",
    "ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;",
    "GRANT USAGE ON SCHEMA nexoro_auth TO nexoro_app;",
]
# M2 option B (DECISIONS.md, 2026-11-21): a separate, later change to the same SQL, not part of the DS-1
# request document above. One statement is added to the bootstrap and one to the teardown, before the
# first DDL statement of each transaction.
M2_ADDED = ["SET LOCAL search_path = pg_catalog, pg_temp;"]
TEARDOWN_REMOVED: list[str] = []
TEARDOWN_ADDED = [
    "SET LOCAL ROLE nexoro_auth_definer;",
    "DROP OWNED BY nexoro_auth_definer;",
    "RESET ROLE;",
    "DROP ROLE nexoro_auth_definer;",
]


def lines(name: str) -> list[str]:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if not line.startswith("-- ")]


def delta(old: str, new: str) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    added: list[str] = []
    for line in difflib.unified_diff(lines(old), lines(new), lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        (added if line.startswith("+") else removed).append(line[1:])
    return removed, added


def test_the_bootstrap_differs_from_the_approved_one_by_exactly_the_documented_statements() -> None:
    removed, added = delta("phase1_bootstrap_approved.sql", "bootstrap_rendered.sql")
    assert removed == BOOTSTRAP_REMOVED
    assert added == [*M2_ADDED, *BOOTSTRAP_ADDED]  # M2 comes first: it precedes the first DDL


def test_the_teardown_differs_from_the_approved_one_by_exactly_the_documented_statements() -> None:
    removed, added = delta("phase1_teardown_approved.sql", "teardown_rendered.sql")
    assert removed == TEARDOWN_REMOVED
    assert added == [*M2_ADDED, *TEARDOWN_ADDED]


def test_every_original_statement_is_kept_in_the_same_order() -> None:
    """Besides the one extended GRANT, the approved statements appear unchanged and in order."""
    for old, new in (
        ("phase1_bootstrap_approved.sql", "bootstrap_rendered.sql"),
        ("phase1_teardown_approved.sql", "teardown_rendered.sql"),
    ):
        kept = [line for line in lines(old) if line not in BOOTSTRAP_REMOVED]
        current = iter(lines(new))
        assert all(line in current for line in kept), new  # an ordered subsequence


def test_no_unrelated_phase_1_decision_moves() -> None:
    """Settings, timeouts, TLS and the app role are untouched: only the two new names are added."""
    assert set(OWNER_ROLES) - {"nexoro_auth_definer"} == {
        "nexoro_owner",
        "nexoro_sec_owner",
        "nexoro_admin_definer",
    }
    assert set(ALL_NEXORO_SCHEMAS) - {"nexoro_auth"} == {
        "nexoro",
        "nexoro_migrations",
        "nexoro_sec",
        "nexoro_admin",
    }
    assert len(ALL_NEXORO_ROLES) == 5
    new_lines = "\n".join(lines("bootstrap_rendered.sql"))
    for unchanged in (
        "ALTER ROLE nexoro_app SET search_path = '';",
        "ALTER ROLE nexoro_app SET statement_timeout = '15s';",
        "CONNECTION LIMIT 7;",
        "REVOKE ALL ON SCHEMA nexoro, nexoro_migrations FROM PUBLIC, anon, authenticated, service_role;",
    ):
        assert unchanged in new_lines


def test_the_approval_document_lists_every_changed_statement() -> None:
    text = DOC.read_text(encoding="utf-8")
    for statement in [*BOOTSTRAP_ADDED, *BOOTSTRAP_REMOVED, *TEARDOWN_ADDED]:
        assert statement.rstrip(";") in text, statement
