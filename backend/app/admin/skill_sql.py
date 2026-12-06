# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad8_0001``: platform staff assign a skill version to an agent and remove it again (S5-T06).

``nexoro_admin.assign_skill(tenant, agent, skill, version)`` returns the pinned version's required tools (a jsonb
array) and ``nexoro_admin.unassign_skill(tenant, agent, skill)``: the checklist of the earlier staff functions. The
signed context must name an ACTIVE PLATFORM ADMIN (read from ``users``) and its ``admin`` claim must be version 1,
purpose ``platform_assign_skill`` or ``platform_unassign_skill`` and name exactly these arguments plus a one-use
nonce. Assigning needs an ACTIVE agent and an ENABLED skill of that workspace and an existing version (the table's
foreign keys also bind the agent and the version to the workspace); an agent holds one version per skill, so a second
assignment of the same skill is refused (``23505``). Removing needs an existing assignment. One audit row each.

Staff gain no standing in the workspace: rights go to the admin function's role only, tied to the signed context's
workspace (reading the skill, its version and the assignment, and inserting or deleting assignments).
Refusals: ``42501`` not authorised, ``22023`` invalid details or unknown agent, skill, version or assignment,
``23505`` already assigned."""

from typing import Final

from app.admin.configure_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.agents.sql import TABLE as AGENTS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check
from app.skills.sql import ASSIGNMENTS, SKILLS
from app.skills.sql import VERSIONS as SKILL_VERSIONS

REVISION: Final = "ad8_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSION: Final = 1
ASSIGN_PURPOSE: Final = "platform_assign_skill"
UNASSIGN_PURPOSE: Final = "platform_unassign_skill"
ASSIGN_FN: Final = f"{SCHEMA_ADMIN}.assign_skill(uuid, uuid, uuid, integer)"
UNASSIGN_FN: Final = f"{SCHEMA_ADMIN}.unassign_skill(uuid, uuid, uuid)"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (SKILLS, "SELECT", _OWN, None),
    (SKILL_VERSIONS, "SELECT", _OWN, None),
    (ASSIGNMENTS, "SELECT", _OWN, None),
    (ASSIGNMENTS, "INSERT", None, _OWN),
    (ASSIGNMENTS, "DELETE", _OWN, None),
)
GRANTS: Final = (
    (SKILLS, "SELECT (id, tenant_id, enabled)"),
    (SKILL_VERSIONS, "SELECT (skill_id, tenant_id, version, required_tools)"),
    (
        ASSIGNMENTS,
        "SELECT (tenant_id, agent_id, skill_id, version), INSERT (tenant_id, agent_id, skill_id, version), DELETE",
    ),
)


def policy_name(table: str, command: str) -> str:
    return f"ad8_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad8: {why}';"


def _preamble(purpose: str, version_check: str) -> str:
    return f"""  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{purpose}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'agent' IS DISTINCT FROM p_agent::text
     OR v_claim->>'skill' IS DISTINCT FROM p_skill::text{version_check}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_agent IS NULL OR p_skill IS NULL THEN
    {_refuse("22023", "invalid details")}
  END IF;
  PERFORM 1 FROM {AGENTS} AS a WHERE a.tenant_id = p_tenant AND a.id = p_agent AND a.lifecycle = 'active';
  IF NOT FOUND THEN
    {_refuse("22023", "no such active agent in this workspace")}
  END IF;"""


_DECLARE = """DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_tools jsonb;"""

_ASSIGN_SQL = f"""CREATE FUNCTION {ASSIGN_FN.split("(")[0]}(p_tenant uuid, p_agent uuid, p_skill uuid, p_version integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{_preamble(ASSIGN_PURPOSE, chr(10) + "     OR v_claim->>'version' IS DISTINCT FROM p_version::text").replace("IF p_agent IS NULL OR p_skill IS NULL THEN", "IF p_agent IS NULL OR p_skill IS NULL OR p_version IS NULL OR p_version < 1 THEN")}
  PERFORM 1 FROM {SKILLS} AS s WHERE s.tenant_id = p_tenant AND s.id = p_skill AND s.enabled;
  IF NOT FOUND THEN
    {_refuse("22023", "no such enabled skill in this workspace")}
  END IF;
  SELECT v.required_tools INTO v_tools FROM {SKILL_VERSIONS} AS v WHERE v.tenant_id = p_tenant AND v.skill_id = p_skill AND v.version = p_version;
  IF NOT FOUND THEN
    {_refuse("22023", "no such skill version")}
  END IF;
  INSERT INTO {ASSIGNMENTS} (tenant_id, agent_id, skill_id, version) VALUES (p_tenant, p_agent, p_skill, p_version);
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'assign_skill', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'agent_id', p_agent, 'skill_id', p_skill, 'version', p_version), v_nonce);
  RETURN v_tools;
END
$fn$"""

_UNASSIGN_SQL = f"""CREATE FUNCTION {UNASSIGN_FN.split("(")[0]}(p_tenant uuid, p_agent uuid, p_skill uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{_preamble(UNASSIGN_PURPOSE, "")}
  DELETE FROM {ASSIGNMENTS} WHERE tenant_id = p_tenant AND agent_id = p_agent AND skill_id = p_skill;
  IF NOT FOUND THEN
    {_refuse("22023", "the agent does not have this skill")}
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'unassign_skill', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'agent_id', p_agent, 'skill_id', p_skill), v_nonce);
END
$fn$"""


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *[_policy(*row) for row in POLICIES],
        *[_s(f"admin function: {what} on {table}", f"GRANT {what} ON TABLE {table} TO {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    for name, fn, sql in (
        ("assign_skill", ASSIGN_FN, _ASSIGN_SQL),
        ("unassign_skill", UNASSIGN_FN, _UNASSIGN_SQL),
    ):
        out += _as(
            ADMIN_DEFINER_ROLE,
            _s(name, sql),
            _s(f"{name}: nobody by default", f"REVOKE ALL ON FUNCTION {fn} FROM {_NOBODY}"),
            _s(f"{name}: the application role", f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}"),
            _s(f"{name}: privileges (asserted)", acl_check(fn, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        ADMIN_DEFINER_ROLE,
        _s("drop assign_skill", f"DROP FUNCTION {ASSIGN_FN}"),
        _s("drop unassign_skill", f"DROP FUNCTION {UNASSIGN_FN}"),
    )
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
