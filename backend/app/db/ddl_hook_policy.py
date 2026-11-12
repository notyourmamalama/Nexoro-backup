"""Policy data for the event-trigger and ``public.rls_auto_enable`` inspection (finding M-3).

Data only; the rules live in ``inspection_checks`` and ``role_graph``. Everything here is
fail-closed:

- Event-trigger semantics and role-membership semantics are recorded **per PostgreSQL major
  version**. A server version that is unknown, unparseable or not listed makes the dependent
  results UNKNOWN.
- ``APPROVED_EVENT_TRIGGERS`` is deliberately **empty**, ``APPROVED_RLS_AUTO_ENABLE`` and
  ``SUPABASE_EVENT_TRIGGER_FACTS`` deliberately **unset**. Approvals are added only by a reviewed
  commit that follows the hook approval procedure in ``docs/DECISIONS.md`` (independent
  definition read, three-way hash comparison, separate verification of every bound property,
  a different approver); a structured record in ``DECISIONS.md`` must back every entry
  (``app.db.approval_records``). Approvals are never generated from discovered live data or test
  fixtures. Until then the bootstrap-DDL-hooks summary is BLOCKED.

Command tags (PostgreSQL 17 "Event Trigger Firing Matrix"): event triggers fire for schema, grant,
default-privilege and function DDL, and never for role commands (CREATE/ALTER/DROP ROLE, GRANT role
membership), SET/RESET or SELECT. ``tests/test_inspection_event_triggers.py`` maps every rendered
bootstrap and teardown statement to these tags, so the sets cannot drift from the real SQL. These
are PostgreSQL core semantics; Supabase (supautils) behaviour is unverified until
``SUPABASE_EVENT_TRIGGER_FACTS`` is set (R7).
"""

from dataclasses import dataclass
from typing import Final

from app.db.names import ALL_NEXORO_ROLES, BOOTSTRAP_ROLE, OWNER_ROLES, SUPABASE_API_ROLES

# Event types each reviewed major version supports. PostgreSQL 17 added "login".
EVENT_TYPES_BY_MAJOR: Final[dict[int, frozenset[str]]] = {
    17: frozenset({"ddl_command_start", "ddl_command_end", "sql_drop", "table_rewrite", "login"}),
}
# Events that fire for the bootstrap / teardown DDL (table_rewrite: none of ours rewrites a table;
# login: fires on every connection and is assessed separately).
DDL_EVENTS: Final = frozenset({"ddl_command_start", "ddl_command_end", "sql_drop"})
DROP_EVENT: Final = "sql_drop"

# Command tags of the bootstrap / teardown statements that fire event triggers, per major version.
BOOTSTRAP_TAGS_BY_MAJOR: Final[dict[int, frozenset[str]]] = {
    17: frozenset(
        {
            "CREATE SCHEMA",
            "REVOKE",
            "ALTER DEFAULT PRIVILEGES",
            "GRANT",
            "CREATE FUNCTION",
            "DROP FUNCTION",
        }
    ),
}
TEARDOWN_TAGS_BY_MAJOR: Final[dict[int, frozenset[str]]] = {17: frozenset({"DROP OWNED"})}
# Of those, the ones that also fire sql_drop.
DROP_TAGS: Final = frozenset({"DROP FUNCTION", "DROP OWNED"})

# Major versions whose role-membership semantics (per-grant INHERIT / SET / ADMIN options,
# pg_has_role 'SET', CREATEROLE limited to roles it administers) were reviewed (R3, R5).
ROLE_SEMANTICS_REVIEWED_MAJORS: Final = frozenset({17})

# pg_event_trigger.evtenabled values: Origin (enabled), Disabled, Replica, Always.
ENABLED_STATES: Final[dict[str, str]] = {
    "O": "origin",
    "D": "disabled",
    "R": "replica",
    "A": "always",
}

# Languages whose pg_get_functiondef text describes the behaviour-defining source. For C or
# internal functions the "body" is only a symbol name, so a fingerprint proves nothing.
FINGERPRINT_LANGUAGES: Final = frozenset({"plpgsql", "sql"})

# Untrusted classes (D2), taken from app.db.names, never from discovered data:
# - Supabase API roles: documented as present in every project; missing -> UNKNOWN.
# - Nexoro roles (application and schema owners): absent before the bootstrap -> INFO.
# PUBLIC is untrusted for EXECUTE. ``postgres`` (the bootstrap role) is excluded from the
# unconditional rule; its paths are bound through the approved controller sets instead.
UNTRUSTED_REQUIRED_ROLES: Final = SUPABASE_API_ROLES
UNTRUSTED_OPTIONAL_ROLES: Final = ALL_NEXORO_ROLES
PUBLIC_GRANTEE: Final = "PUBLIC"

# Roles that execute bootstrap / teardown DDL: postgres, and each owner role after SET LOCAL ROLE
# (N3). A test ties this to the rendered SQL.
DDL_EXECUTING_ROLES: Final = (BOOTSTRAP_ROLE, *OWNER_ROLES)

RLS_AUTO_ENABLE: Final = ("public", "rls_auto_enable")
EXPECTED_RLS_AUTO_ENABLE_RETURN_TYPES: Final = frozenset({"event_trigger", "trigger"})

# The six SECURITY attributes of a role (R4/R6). They are never inherited through membership:
# a SECURITY DEFINER body has exactly the function owner's own values. INHERIT (rolinherit) is a
# separate, membership-related attribute and is not one of them.
SECURITY_ATTRIBUTES: Final = (
    "superuser",
    "createrole",
    "createdb",
    "replication",
    "bypassrls",
    "canlogin",
)


@dataclass(frozen=True)
class RoleAttributes:
    """The six security attributes of one role (pg_roles), as held directly by that role."""

    superuser: bool
    createrole: bool
    createdb: bool
    replication: bool
    bypassrls: bool
    canlogin: bool


@dataclass(frozen=True)
class RoleController:
    """A role that can act as, wield the privileges of, or administer membership in a target role.

    ``createrole``: CREATEROLE is held by the role or by a role it can SET ROLE to (takeover with
    ``can_administer``). ``admin_via_membership``: ADMIN reported by the server through plain
    membership only (not directly usable; kept conservatively). ``via_superuser``: superusers the
    role can SET ROLE to, which confer every capability.
    """

    role: str
    superuser: bool
    createrole: bool
    can_set: bool
    has_privileges: bool
    can_administer: bool
    admin_via_membership: bool
    via_superuser: tuple[str, ...]


@dataclass(frozen=True)
class ApprovedRole:
    """Execution authority of a function owner or event-trigger owner, as approved.

    ``attributes`` are the six security attributes held directly. ``inherit`` is the seventh,
    membership-related attribute (``rolinherit``): only the default for new grants, not a security
    attribute. ``inherited_roles`` (privileges available without SET ROLE) and
    ``set_reachable_roles`` (only via SET ROLE) are ``None`` for a superuser, who has everything.
    ``administered_roles``: roles whose membership it can grant without SET ROLE (ADMIN held by it
    or by roles it inherits from; the SECURITY DEFINER context). ``session_administered_roles``:
    the same after any SET ROLE it may perform; every role when it can SET ROLE to a superuser
    (listed in ``session_admin_via_superuser``). Both are ``None`` for a superuser. Inheriting from
    a superuser never confers SUPERUSER. ``controllers`` is the complete set of roles that can act
    as this role, wield its privileges or administer membership in it.
    """

    name: str
    attributes: RoleAttributes
    inherit: bool
    inherited_roles: tuple[str, ...] | None
    set_reachable_roles: tuple[str, ...] | None
    administered_roles: tuple[str, ...] | None
    session_administered_roles: tuple[str, ...] | None
    session_admin_via_superuser: tuple[str, ...]
    controllers: tuple[RoleController, ...]


@dataclass(frozen=True)
class ApprovalRecord:
    """Pointer to the structured approval record in docs/DECISIONS.md (procedure M3)."""

    reviewed_by: str
    approved_by: str
    reviewed_on: str  # ISO date
    decisions_anchor: str


@dataclass(frozen=True)
class ApprovedFunction:
    """One reviewed hook function, exactly as approved (every field must match)."""

    schema: str
    name: str
    identity_arguments: str
    kind: str
    return_type: str
    language: str
    security_definer: bool
    owner: ApprovedRole
    acl_is_default: bool
    execute_acl: tuple[tuple[str, bool], ...]  # (grantee or PUBLIC, grantable), sorted
    effective_executors: tuple[str, ...] | None  # SECURITY DEFINER only
    definition_sha256: str
    record: ApprovalRecord


@dataclass(frozen=True)
class ApprovedTrigger:
    """One reviewed event trigger, exactly as approved (every field must match)."""

    name: str
    event: str
    enabled: str
    tags: tuple[str, ...] | None
    owner: ApprovedRole
    function: ApprovedFunction
    record: ApprovalRecord


@dataclass(frozen=True)
class SupabaseFactsRecord:
    """Supabase event-trigger facts established outside read-only inspection (R7, N3).

    The bootstrap and teardown execute DDL as ``postgres`` and, after ``SET LOCAL ROLE``, as each
    Nexoro owner role (``DDL_EXECUTING_ROLES``). Whether event triggers fire, and which role a
    trigger function then runs as, must be established for every one of them: ``fires_for`` and
    ``function_execution_roles`` hold one entry per DDL-executing role, exactly.
    """

    supautils_version: str
    event_trigger_owners: tuple[str, ...]
    ownership_transfer_by: tuple[str, ...]
    fires_for: tuple[tuple[str, bool], ...]  # (DDL-executing role, event triggers fire)
    function_execution_roles: tuple[tuple[str, str], ...]  # (DDL-executing role, function runs as)
    record: ApprovalRecord


# M2: the search_path the bootstrap and teardown transactions pin (``SET LOCAL search_path``)
# before their first DDL statement, or None while they do not. A test requires it to equal the
# rendered SQL. While None, an invoker hook without its own safe ``SET search_path`` is ATTENTION.
BOOTSTRAP_PINNED_SEARCH_PATH: Final[str | None] = None

# Deliberately empty / unset (review correction 5, R7). Add only by a reviewed commit.
APPROVED_EVENT_TRIGGERS: Final[tuple[ApprovedTrigger, ...]] = ()
APPROVED_RLS_AUTO_ENABLE: Final[ApprovedFunction | None] = None
SUPABASE_EVENT_TRIGGER_FACTS: Final[SupabaseFactsRecord | None] = None
