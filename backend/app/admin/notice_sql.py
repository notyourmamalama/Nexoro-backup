# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``nt1_0001``: what a person has seen of a workspace's notifications (S10-T04).

What happened is read from tasks and approvals and is not stored again. Three columns on the person's own membership
say what they have seen and switched off: one row per person and workspace exists there already. The application has
no right on the columns; three functions of ``nexoro_admin_definer`` take the person and the workspace from the signed
context only and answer with the new state:

* ``notice_state()``: the first call starts the record now, so older results count as read.
* ``read_notices(until, ids)``: never moves the time back or into the future; keeps the newest ``MAX_READ`` ids.
* ``choose_notices(off)``: the kinds this person switched off. A waiting approval is no such kind.

All need an active owner or member. The row-level rules are those of ``tm1_0001``. Rollback drops the marks: nothing
else depends on them."""

from typing import Final

from app.admin.people_sql import REVISION as PREVIOUS_REVISION
from app.admin.plan_sql import _function
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import ADMIN_DEFINER_ROLE, OWNER_ROLE, SCHEMA_ADMIN
from app.db.principal_sql import _MEMBERSHIPS, _as, _s
from app.db.role_write_sql import CURRENT_ROLE
from app.db.tenant_sql import CLAIMS

REVISION: Final = "nt1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
STATE_FN: Final = f"{SCHEMA_ADMIN}.notice_state()"
READ_FN: Final = f"{SCHEMA_ADMIN}.read_notices(timestamptz, uuid[])"
CHOOSE_FN: Final = f"{SCHEMA_ADMIN}.choose_notices(text[])"
MAX_READ: Final = 200
COLUMNS: Final = "notices_read_until, notices_read, notices_off"


def _sql(fn: str, arguments: str, changes: str) -> str:
    return f"""CREATE FUNCTION {fn.split("(")[0]}({arguments}) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_state jsonb;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR COALESCE({CURRENT_ROLE}, '') NOT IN ('owner', 'member') THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'nt1: owners and members only';
  END IF;
  UPDATE {_MEMBERSHIPS} AS m SET {changes}
    WHERE m.user_id = v_user AND m.tenant_id = v_tenant
    RETURNING pg_catalog.jsonb_build_object('read_until', m.notices_read_until, 'read', m.notices_read, 'off', m.notices_off)
    INTO STRICT v_state;
  RETURN v_state;
END
$fn$"""


_START = "COALESCE(m.notices_read_until, pg_catalog.now())"
# an id that is read again counts as new, so the oldest ones are the ones let go
_KEPT = f"""COALESCE((SELECT pg_catalog.array_agg(k.id ORDER BY k.n) FROM (
      SELECT t.id, pg_catalog.max(t.n) AS n FROM pg_catalog.unnest(m.notices_read || p_ids) WITH ORDINALITY AS t(id, n)
      WHERE t.id IS NOT NULL GROUP BY t.id ORDER BY pg_catalog.max(t.n) DESC LIMIT {MAX_READ}) AS k), '{{}}')"""
FUNCTIONS: Final = (
    (STATE_FN, "notice_state", _sql(STATE_FN, "", f"notices_read_until = {_START}")),
    (
        READ_FN,
        "read_notices",
        _sql(
            READ_FN,
            "p_until timestamptz, p_ids uuid[]",
            # COALESCE first: LEAST would take a missing time for "now"
            f"""notices_read_until = GREATEST({_START}, LEAST(COALESCE(p_until, '-infinity'), pg_catalog.now())),
    notices_read = {_KEPT}""",
        ),
    ),
    (
        CHOOSE_FN,
        "choose_notices",
        _sql(CHOOSE_FN, "p_off text[]", f"notices_read_until = {_START}, notices_off = p_off"),
    ),
)


def upgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        _s("notices: what a person has seen", f"ALTER TABLE {_MEMBERSHIPS} ADD COLUMN notices_read_until timestamptz, "
           f"ADD COLUMN notices_read uuid[] NOT NULL DEFAULT '{{}}' CONSTRAINT memberships_notices_read_check CHECK (pg_catalog.cardinality(notices_read) <= {MAX_READ}), "
           "ADD COLUMN notices_off text[] NOT NULL DEFAULT '{}' CONSTRAINT memberships_notices_off_check CHECK (notices_off <@ ARRAY['ready', 'failed'] AND pg_catalog.cardinality(notices_off) <= 2)"),
        _s("notices: the functions read and write it", f"GRANT SELECT ({COLUMNS}), UPDATE ({COLUMNS}) ON TABLE {_MEMBERSHIPS} TO {ADMIN_DEFINER_ROLE}"),
    ) + _as(ADMIN_DEFINER_ROLE, *(s for fn, label, sql in FUNCTIONS for s in _function(fn, label, sql)))  # fmt: skip


def downgrade_statements() -> list[Statement]:
    return _as(
        ADMIN_DEFINER_ROLE, *(_s(f"drop {label}", f"DROP FUNCTION {fn}") for fn, label, _ in FUNCTIONS)
    ) + _as(
        OWNER_ROLE,
        _s("drop the marks (their grants go with them)", f"ALTER TABLE {_MEMBERSHIPS} " + ", ".join(f"DROP COLUMN {c}" for c in COLUMNS.split(", "))),
    )  # fmt: skip


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
