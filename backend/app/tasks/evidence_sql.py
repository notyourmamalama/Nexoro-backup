# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ev2_0001``: what an agent did on its computer, kept for a later review (S7-T05).
Reviewed offline only; NOT applied.

* ``nexoro.task_pictures``: screen pictures of a task. Forced RLS on the signed tenant context, and owners and members
  only (never a viewer). The policies themselves end a picture's life: ``KEEP_DAYS`` after it was taken nobody can read it,
  whether or not the clean-up has run.
* ``nexoro_admin.purge_task_pictures()``: deletes exactly those, for every client, also a suspended one. It takes no
  argument and its role can neither see nor delete a younger picture, so the application role may call it without a context.
* The append-only task history gains the agent's own actions and the early deletion by an owner."""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_APP,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _as, _s
from app.db.role_write_sql import CURRENT_ROLE
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _grants, _protect
from app.tasks.approval_sql import _APPROVAL_EVENT_TYPES, _types
from app.tasks.evidence import KEEP_DAYS, MAX_PICTURE_BYTES, MOMENTS
from app.tasks.pause_sql import EVENT_TYPES as _PAUSE_EVENT_TYPES
from app.tasks.pause_sql import REVISION as PREVIOUS_REVISION
from app.tasks.sql import EVENTS, TASKS

REVISION: Final = "ev2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PICTURES: Final = f"{SCHEMA_APP}.task_pictures"
PURGE_FN: Final = f"{SCHEMA_ADMIN}.purge_task_pictures()"
EVENT_TYPES: Final = ("agent.action", "pictures.deleted")
INSERT_COLUMNS = (
    "id", "tenant_id", "task_id", "number", "moment", "width", "height", "size_bytes", "image",
)  # fmt: skip
_BEFORE = (*_APPROVAL_EVENT_TYPES, *_PAUSE_EVENT_TYPES)
_LIMIT = f"pg_catalog.now() - interval '{KEEP_DAYS} days'"
_MINE = (
    f"tenant_id = (SELECT {CURRENT_TENANT}) AND (SELECT {CURRENT_ROLE}) IN ('owner', 'member') "
    f"AND taken_at > {_LIMIT}"
)

_PURGE_SQL = f"""CREATE FUNCTION {PURGE_FN.replace("()", "")}() RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_count bigint;
BEGIN
  DELETE FROM {PICTURES} WHERE taken_at <= {_LIMIT};
  GET DIAGNOSTICS v_count = ROW_COUNT;
  RETURN v_count;
END
$fn$"""


def _borrow(verb: str, word: str) -> list[Statement]:
    """The owner names the two context functions only while it creates the policies."""
    return _as(
        SEC_OWNER_ROLE,
        _s(f"{verb} the temporary schema grant", f"{verb} USAGE ON SCHEMA {SCHEMA_SEC} {word} {OWNER_ROLE}"),
        *(
            _s(f"{verb} the temporary grant on {fn}", f"{verb} EXECUTE ON FUNCTION {fn} {word} {OWNER_ROLE}")
            for fn in (CURRENT_TENANT, CURRENT_ROLE)
        ),
    )  # fmt: skip


def _event_check(types: tuple[str, ...]) -> list[Statement]:
    return [
        _s("drop task_events_type_check", f"ALTER TABLE {EVENTS} DROP CONSTRAINT task_events_type_check"),
        _s("new task_events_type_check", f"ALTER TABLE {EVENTS} ADD CONSTRAINT task_events_type_check CHECK (type IN ({_types(types)}))"),
    ]  # fmt: skip


def _policy(name: str, command: str, role: str, rule: str) -> Statement:
    clause = f"WITH CHECK ({rule})" if command == "INSERT" else f"USING ({rule})"
    if command == "UPDATE":
        clause += f" WITH CHECK ({rule})"
    return _s(
        f"pictures: {name}",
        f"CREATE POLICY ev2_pictures_{name} ON {PICTURES} AS PERMISSIVE FOR {command} TO {role} {clause}",
    )


def upgrade_statements() -> list[Statement]:
    out = _borrow("GRANT", "TO")
    out += _as(
        OWNER_ROLE,
        *_event_check((*_BEFORE, *EVENT_TYPES)),
        _s(
            "task pictures",
            f"CREATE TABLE {PICTURES} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  number integer NOT NULL CONSTRAINT pictures_number_check CHECK (number >= 1),\n"
            f"  moment text NOT NULL CONSTRAINT pictures_moment_check CHECK (moment IN ({', '.join(repr(m) for m in MOMENTS)})),\n"
            "  width integer NOT NULL CONSTRAINT pictures_width_check CHECK (width BETWEEN 1 AND 10000),\n"
            "  height integer NOT NULL CONSTRAINT pictures_height_check CHECK (height BETWEEN 1 AND 10000),\n"
            "  size_bytes integer NOT NULL,\n"
            "  image bytea NOT NULL,\n"
            "  taken_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            f"  CONSTRAINT pictures_size_check CHECK (size_bytes = pg_catalog.octet_length(image) AND size_bytes BETWEEN 1 AND {MAX_PICTURE_BYTES}),\n"
            "  CONSTRAINT pictures_number_key UNIQUE (tenant_id, task_id, number),\n"
            f"  CONSTRAINT pictures_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s("pictures: PNG does not shrink further", f"ALTER TABLE {PICTURES} ALTER COLUMN image SET STORAGE EXTERNAL"),
        _s("pictures: by age, for the clean-up", f"CREATE INDEX pictures_taken_idx ON {PICTURES} (taken_at)"),
        _s("pictures: sizes of one client, newest first", f"CREATE INDEX pictures_client_idx ON {PICTURES} (tenant_id, taken_at DESC, id) INCLUDE (size_bytes)"),
        *_protect(PICTURES),
        *(_policy(c.lower(), c, APP_ROLE, _MINE) for c in ("SELECT", "INSERT", "UPDATE", "DELETE")),
        *_grants(PICTURES, INSERT_COLUMNS, ("moment",), delete=True),
        _policy("purge_select", "SELECT", ADMIN_DEFINER_ROLE, f"taken_at <= {_LIMIT}"),
        _policy("purge_delete", "DELETE", ADMIN_DEFINER_ROLE, f"taken_at <= {_LIMIT}"),
        _s("pictures: the clean-up sees ages only", f"GRANT SELECT (taken_at), DELETE ON TABLE {PICTURES} TO {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _borrow("REVOKE", "FROM")
    out += _as(
        SEC_OWNER_ROLE,
        *(
            _s(f"{fn}: owner and application only (asserted)", acl_check(fn, (APP_ROLE,), SEC_OWNER_ROLE))
            for fn in (CURRENT_TENANT, CURRENT_ROLE)
        ),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("purge_task_pictures", _PURGE_SQL),
        _s("purge_task_pictures: nobody by default", f"REVOKE ALL ON FUNCTION {PURGE_FN} FROM {_NOBODY}"),
        _s("purge_task_pictures: the application role", f"GRANT EXECUTE ON FUNCTION {PURGE_FN} TO {APP_ROLE}"),
        _s("purge_task_pictures: privileges (asserted)", acl_check(PURGE_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while a picture or one of these events exists. Forced RLS hides rows from the owner, so
    it is lifted for the look only and restored in the same transaction."""
    out = _as(
        OWNER_ROLE,
        *(
            _s(f"look at {t} without forced RLS", f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
            for t in (PICTURES, EVENTS)
        ),
        _s(
            "refuse to drop kept evidence",
            "DO $do$\nBEGIN\n"
            f"  IF EXISTS (SELECT 1 FROM {PICTURES})\n"
            f"     OR EXISTS (SELECT 1 FROM {EVENTS} WHERE type IN ({', '.join(repr(t) for t in EVENT_TYPES)})) THEN\n"
            "    RAISE EXCEPTION 'ev2 rollback refused: pictures or recorded actions exist';\n  END IF;\nEND\n$do$",
        ),
        *_event_check(_BEFORE),
        _s(f"{EVENTS}: force RLS again", f"ALTER TABLE {EVENTS} FORCE ROW LEVEL SECURITY"),
    )
    out += _as(ADMIN_DEFINER_ROLE, _s("drop purge_task_pictures", f"DROP FUNCTION {PURGE_FN}"))
    out += _as(OWNER_ROLE, _s("drop task pictures", f"DROP TABLE {PICTURES}"))
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
