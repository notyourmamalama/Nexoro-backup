"""Migration tc1_0001 / DECISIONS S3b (offline): the role boundaries are in the SQL itself."""

import re
from pathlib import Path

from app.db import tenant_sql as t
from app.db.names import APP_ROLE, AUTH_DEFINER_ROLE, OWNER_ROLE, SEC_OWNER_ROLE
from app.db.principal_sql import _VERIFIED_PRINCIPAL_FN
from app.db.principal_sql import REVISION as DS1

BACKEND_DIR = Path(__file__).resolve().parent.parent
UP = t.upgrade_statements()
UP_SQL = "\n".join(s.sql for s in UP)
DOWN_SQL = "\n".join(s.sql for s in t.downgrade_statements())


def by_label(fragment: str) -> str:
    matches = [s.sql for s in UP if s.label == fragment]
    assert len(matches) == 1, fragment
    return matches[0]


def test_the_revision_follows_ds1() -> None:
    assert t.DOWN_REVISION == DS1 and t.REVISION == "tc1_0001" and len(t.REVISION) <= 32
    source = (BACKEND_DIR / "alembic" / "versions" / "tc1_0001_tenant_context.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source


def test_each_function_is_a_pinned_security_definer() -> None:
    for sql in (
        by_label("verified_tenant_claims"),
        by_label("current_tenant_id"),
        by_label("confirm_tenant_member"),
    ):
        assert "SECURITY DEFINER SET search_path = pg_catalog, pg_temp" in sql
    assert "SECURITY INVOKER" not in UP_SQL


def test_the_claims_verifier_applies_every_check_of_the_principal_verifier() -> None:
    claims = by_label("verified_tenant_claims")
    for needle in (
        "^[A-Za-z0-9_-]+$",  # strict alphabet
        "pg_catalog.mod(pg_catalog.length(v_parts[2]), 4) = 1",
        "IS DISTINCT FROM v_parts[2]",  # canonical re-encode of the payload
        "IS DISTINCT FROM v_parts[3]",  # ... and of the signature
        "k.status IN ('active', 'retiring')",
        "uuid_send(pg_catalog.gen_random_uuid())",  # double HMAC, constant-time comparison
        "txid_current()",
        "clock_timestamp()",
        "interval '60 seconds'",
        "WHEN OTHERS",
    ):
        assert needle in claims, needle
    assert "'tenant'" in claims and "'principal'" in claims
    assert (
        "RETURN QUERY SELECT (v_payload->>'user_id')::uuid, (v_payload->>'tenant_id')::uuid"
        in claims
    )
    assert "principal context rejected" not in claims  # its own fixed message, no detail


def test_current_tenant_id_delegates_the_recheck_and_never_reads_identity_tables_itself() -> None:
    current = by_label("current_tenant_id")
    assert "nexoro_auth.confirm_tenant_member(v_user, v_tenant)" in current
    assert "nexoro.users" not in current and "nexoro.memberships" not in current
    assert "IF NOT FOUND THEN\n    RETURN NULL" in current  # no context: no tenant
    assert "ERRCODE = '42501'" in current


def test_confirm_checks_active_user_tenant_and_membership() -> None:
    confirm = by_label("confirm_tenant_member")
    for needle in (
        "m.status = 'active'",
        "t.status = 'active'",
        "u.is_active",
        "m.user_id = p_user_id",
        "m.tenant_id = p_tenant_id",
    ):
        assert needle in confirm


def test_execute_grants_keep_the_roles_separate() -> None:
    text = UP_SQL
    assert f"GRANT EXECUTE ON FUNCTION {t.CLAIMS} TO {AUTH_DEFINER_ROLE}" in text
    assert f"GRANT EXECUTE ON FUNCTION {t.CONFIRM} TO {SEC_OWNER_ROLE}" in text
    assert f"GRANT EXECUTE ON FUNCTION {t.CURRENT_TENANT} TO {APP_ROLE}" in text
    assert f"GRANT USAGE ON SCHEMA nexoro_auth TO {SEC_OWNER_ROLE}" in text
    # No table privilege for anyone, and nothing touches the signing keys.
    assert "GRANT SELECT" not in text and "GRANT INSERT" not in text and "GRANT UPDATE" not in text
    assert "context_keys" not in text.replace("nexoro_sec.context_keys", "")  # only via the check
    for fn in (t.CLAIMS, t.CURRENT_TENANT, t.CONFIRM):
        assert f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC, anon, authenticated, service_role" in text


def test_the_acl_assertions_name_exactly_the_allowed_roles() -> None:
    claims = by_label("claims: owner and identity reader only (asserted)")
    assert (
        f"'{SEC_OWNER_ROLE}'::pg_catalog.regrole, '{AUTH_DEFINER_ROLE}'::pg_catalog.regrole"
        in claims
    )
    confirm = by_label("confirm: owner and key owner only (asserted)")
    assert (
        f"'{AUTH_DEFINER_ROLE}'::pg_catalog.regrole, '{SEC_OWNER_ROLE}'::pg_catalog.regrole"
        in confirm
    )
    current = by_label("current_tenant_id: owner and application only (asserted)")
    assert f"'{APP_ROLE}'::pg_catalog.regrole" in current
    assert "nexoro_sec.context_keys must be reachable by nexoro_sec_owner only" in by_label(
        "signing keys: still only the owner (asserted)"
    )


def test_tenant_policies_are_select_only_for_the_identity_reader_and_bound_to_the_claims() -> None:
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) USING \((.*)\)", UP_SQL
    )
    assert {(p[0], p[1], p[2], p[3]) for p in policies} == {
        (t.POLICY_USERS, "nexoro.users", "SELECT", AUTH_DEFINER_ROLE),
        (t.POLICY_MEMBERSHIPS, "nexoro.memberships", "SELECT", AUTH_DEFINER_ROLE),
        (t.POLICY_TENANTS, "nexoro.tenants", "SELECT", AUTH_DEFINER_ROLE),
    }
    for _, _, _, _, using in policies:
        assert "nexoro_sec.verified_tenant_claims()" in using and "true" not in using.lower()


def test_the_only_change_to_the_ds1_verifier_is_the_tenant_branch_and_rollback_restores_it() -> (
    None
):
    changed = by_label("verified_principal: a tenant context is 'no principal'")
    original = _VERIFIED_PRINCIPAL_FN.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    branch = "  IF v_payload->>'kind' = 'tenant' THEN\n    RETURN NULL;\n  END IF;\n"
    assert branch in changed and changed.replace(branch, "") == original
    assert original in DOWN_SQL  # rollback puts the DS-1 text back, byte for byte


def test_rollback_drops_policies_before_functions_and_never_cascades() -> None:
    assert "CASCADE" not in DOWN_SQL and "CASCADE" not in UP_SQL
    assert DOWN_SQL.index("DROP POLICY") < DOWN_SQL.index(f"DROP FUNCTION {t.CURRENT_TENANT}")
    assert DOWN_SQL.index(f"DROP FUNCTION {t.CLAIMS}") < DOWN_SQL.index(
        f"DROP FUNCTION {t.CONFIRM}"
    )
    for role in (OWNER_ROLE, SEC_OWNER_ROLE, AUTH_DEFINER_ROLE):
        assert f"SET LOCAL ROLE {role}" in DOWN_SQL
