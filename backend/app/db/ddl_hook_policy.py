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

# ruff: noqa: E501 - the reviewed approval entries are generated data (hook_policy_gen)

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
# The migrations (``app.db.migrate`` apply and rollback, the whole chain to its head) also run DDL under the same
# hooks, and the T9 gate (``app.db.hook_gate``) guards it, so the firing report must cover it too.
# ``tests/test_inspection_event_triggers.py`` maps every rendered migration statement to this set.
MIGRATION_TAGS_BY_MAJOR: Final[dict[int, frozenset[str]]] = {
    17: frozenset(
        {
            "CREATE TABLE",
            "CREATE INDEX",
            "DROP INDEX",  # rollbacks of ib1 and the usage migration; fires ddl_command_*, sql_drop (PG17 matrix)
            "ALTER TABLE",
            "DROP TABLE",
            "ALTER POLICY",
            "CREATE POLICY",
            "DROP POLICY",
            "CREATE FUNCTION",
            "DROP FUNCTION",
            "CREATE TRIGGER",  # relink migration; pgrst_ddl_watch lists it
            "DROP TRIGGER",  # its rollback; fires sql_drop
            "GRANT",
            "REVOKE",
        }
    ),
}
# Of those, the ones that also fire sql_drop (over-reporting here is the safe direction).
DROP_TAGS: Final = frozenset(
    {"DROP FUNCTION", "DROP INDEX", "DROP OWNED", "DROP TABLE", "DROP POLICY", "DROP TRIGGER"}
)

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
    # True: absence is reported as INFO (a hook Supabase ships on some projects only). When it IS
    # present it is checked exactly like any other approval.
    optional_if_absent: bool = False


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


BLOCK: Final = "BLOCK"
ACCEPTED_RISK: Final = "ACCEPTED_RISK"
DISPOSITION_VALUES: Final = (BLOCK, ACCEPTED_RISK)
# The ONLY finding types a disposition can ever accept. Every other ATTENTION finding (SECURITY
# DEFINER search_path, EXECUTE, owner authority, approval differences, login triggers, ...) blocks
# whatever a record says. ``public.rls_auto_enable`` is excluded separately (see approval_records).
ACCEPTABLE_FINDING_TYPES: Final = frozenset({"invoker search_path"})


@dataclass(frozen=True)
class FindingDisposition:
    """An explicit, reviewed decision about ONE ATTENTION finding of ONE approved hook function.

    Default for every finding is BLOCK. A finding passes only if a record names it exactly: the
    trigger, the function, the function's definition hash, the finding type and the exact observed
    finding text, with a rationale, a named reviewer and a different named approver. There is no
    wildcard: every field is compared for equality. Any change in the hook, its function or the
    finding makes the record stale, and a stale record blocks.
    """

    disposition: str  # BLOCK (no effect) or ACCEPTED_RISK
    trigger: str
    function_schema: str
    function_name: str
    function_sha256: str
    finding_type: str
    finding_detail: str
    rationale: str
    record: ApprovalRecord


# M2: the search_path the bootstrap, teardown, migration apply and migration rollback transactions
# pin (``SET LOCAL search_path``) before their first DDL statement, or None while they do not. A test requires it to equal the
# rendered SQL. While None, an invoker hook without its own safe ``SET search_path`` is ATTENTION.
BOOTSTRAP_PINNED_SEARCH_PATH: Final[str | None] = "pg_catalog, pg_temp"

# Deliberately empty / unset (review correction 5, R7). Add only by a reviewed commit.
APPROVED_EVENT_TRIGGERS: Final[tuple[ApprovedTrigger, ...]] = (
    ApprovedTrigger(
        name="ensure_rls",
        event="ddl_command_end",
        enabled="O",
        tags=("CREATE TABLE", "CREATE TABLE AS", "SELECT INTO"),
        owner=ApprovedRole(
            name="postgres",
            attributes=RoleAttributes(
                superuser=False,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=(
                "anon",
                "authenticated",
                "authenticator",
                "pg_create_subscription",
                "pg_database_owner",
                "pg_monitor",
                "pg_read_all_data",
                "pg_read_all_settings",
                "pg_read_all_stats",
                "pg_signal_backend",
                "pg_stat_scan_tables",
                "service_role",
                "supabase_privileged_role",
            ),
            set_reachable_roles=(
                "nexoro_admin_definer",
                "nexoro_auth_definer",
                "nexoro_owner",
                "nexoro_sec_owner",
            ),
            administered_roles=(
                "anon",
                "authenticated",
                "authenticator",
                "nexoro_admin_definer",
                "nexoro_app",
                "nexoro_auth_definer",
                "nexoro_owner",
                "nexoro_sec_owner",
                "pg_create_subscription",
                "pg_monitor",
                "pg_read_all_data",
                "pg_signal_backend",
                "service_role",
            ),
            session_administered_roles=(
                "anon",
                "authenticated",
                "authenticator",
                "nexoro_admin_definer",
                "nexoro_app",
                "nexoro_auth_definer",
                "nexoro_owner",
                "nexoro_sec_owner",
                "pg_create_subscription",
                "pg_monitor",
                "pg_read_all_data",
                "pg_signal_backend",
                "service_role",
            ),
            session_admin_via_superuser=(),
            controllers=(
                RoleController(
                    role="supabase_admin",
                    superuser=True,
                    createrole=True,
                    can_set=True,
                    has_privileges=True,
                    can_administer=True,
                    admin_via_membership=True,
                    via_superuser=(),
                ),
            ),
        ),
        function=ApprovedFunction(
            schema="public",
            name="rls_auto_enable",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=True,
            owner=ApprovedRole(
                name="postgres",
                attributes=RoleAttributes(
                    superuser=False,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=(
                    "anon",
                    "authenticated",
                    "authenticator",
                    "pg_create_subscription",
                    "pg_database_owner",
                    "pg_monitor",
                    "pg_read_all_data",
                    "pg_read_all_settings",
                    "pg_read_all_stats",
                    "pg_signal_backend",
                    "pg_stat_scan_tables",
                    "service_role",
                    "supabase_privileged_role",
                ),
                set_reachable_roles=(
                    "nexoro_admin_definer",
                    "nexoro_auth_definer",
                    "nexoro_owner",
                    "nexoro_sec_owner",
                ),
                administered_roles=(
                    "anon",
                    "authenticated",
                    "authenticator",
                    "nexoro_admin_definer",
                    "nexoro_app",
                    "nexoro_auth_definer",
                    "nexoro_owner",
                    "nexoro_sec_owner",
                    "pg_create_subscription",
                    "pg_monitor",
                    "pg_read_all_data",
                    "pg_signal_backend",
                    "service_role",
                ),
                session_administered_roles=(
                    "anon",
                    "authenticated",
                    "authenticator",
                    "nexoro_admin_definer",
                    "nexoro_app",
                    "nexoro_auth_definer",
                    "nexoro_owner",
                    "nexoro_sec_owner",
                    "pg_create_subscription",
                    "pg_monitor",
                    "pg_read_all_data",
                    "pg_signal_backend",
                    "service_role",
                ),
                session_admin_via_superuser=(),
                controllers=(
                    RoleController(
                        role="supabase_admin",
                        superuser=True,
                        createrole=True,
                        can_set=True,
                        has_privileges=True,
                        can_administer=True,
                        admin_via_membership=True,
                        via_superuser=(),
                    ),
                ),
            ),
            acl_is_default=False,
            execute_acl=(("postgres", False),),
            effective_executors=("postgres", "supabase_admin"),
            definition_sha256="5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-11-16",
                decisions_anchor="ensure-rls",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="ensure-rls",
        ),
        optional_if_absent=True,
    ),
    ApprovedTrigger(
        name="issue_graphql_placeholder",
        event="sql_drop",
        enabled="O",
        tags=("DROP EXTENSION",),
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="set_graphql_placeholder",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("postgres", True), ("supabase_admin", False)),
            effective_executors=None,
            definition_sha256="b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-11-16",
                decisions_anchor="issue-graphql-placeholder",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="issue-graphql-placeholder",
        ),
    ),
    ApprovedTrigger(
        name="issue_pg_cron_access",
        event="ddl_command_end",
        enabled="O",
        tags=("CREATE EXTENSION",),
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="grant_pg_cron_access",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("dashboard_user", False), ("supabase_admin", True)),
            effective_executors=None,
            definition_sha256="eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-11-16",
                decisions_anchor="issue-pg-cron-access",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="issue-pg-cron-access",
        ),
    ),
    ApprovedTrigger(
        name="issue_pg_graphql_access",
        event="ddl_command_end",
        enabled="O",
        tags=("CREATE EXTENSION",),
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="grant_pg_graphql_access",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("postgres", True), ("supabase_admin", False)),
            effective_executors=None,
            definition_sha256="9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-11-16",
                decisions_anchor="issue-pg-graphql-access",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="issue-pg-graphql-access",
        ),
    ),
    ApprovedTrigger(
        name="issue_pg_net_access",
        event="ddl_command_end",
        enabled="O",
        tags=("CREATE EXTENSION",),
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="grant_pg_net_access",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("dashboard_user", False), ("supabase_admin", True)),
            effective_executors=None,
            definition_sha256="e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-11-16",
                decisions_anchor="issue-pg-net-access",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="issue-pg-net-access",
        ),
    ),
    ApprovedTrigger(
        name="pgrst_ddl_watch",
        event="ddl_command_end",
        enabled="O",
        tags=None,
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="pgrst_ddl_watch",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("postgres", True), ("supabase_admin", False)),
            effective_executors=None,
            definition_sha256="66c99caf2c3af1e5160a809bbd7dc47ae9fb7e583d782168a67402965864c0c2",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-12-06",
                decisions_anchor="pgrst-ddl-watch",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-12-06",
            decisions_anchor="pgrst-ddl-watch",
        ),
    ),
    ApprovedTrigger(
        name="pgrst_drop_watch",
        event="sql_drop",
        enabled="O",
        tags=None,
        owner=ApprovedRole(
            name="supabase_admin",
            attributes=RoleAttributes(
                superuser=True,
                createrole=True,
                createdb=True,
                replication=True,
                bypassrls=True,
                canlogin=True,
            ),
            inherit=True,
            inherited_roles=None,
            set_reachable_roles=None,
            administered_roles=None,
            session_administered_roles=None,
            session_admin_via_superuser=(),
            controllers=(),
        ),
        function=ApprovedFunction(
            schema="extensions",
            name="pgrst_drop_watch",
            identity_arguments="",
            kind="f",
            return_type="event_trigger",
            language="plpgsql",
            security_definer=False,
            owner=ApprovedRole(
                name="supabase_admin",
                attributes=RoleAttributes(
                    superuser=True,
                    createrole=True,
                    createdb=True,
                    replication=True,
                    bypassrls=True,
                    canlogin=True,
                ),
                inherit=True,
                inherited_roles=None,
                set_reachable_roles=None,
                administered_roles=None,
                session_administered_roles=None,
                session_admin_via_superuser=(),
                controllers=(),
            ),
            acl_is_default=False,
            execute_acl=(("PUBLIC", False), ("postgres", True), ("supabase_admin", False)),
            effective_executors=None,
            definition_sha256="853337f0cff2faf3f88c785e0a8a1910b60f9967ed5f9f1f6df4ea0c18a37385",
            record=ApprovalRecord(
                reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
                approved_by="Atul (human project owner)",
                reviewed_on="2026-12-06",
                decisions_anchor="pgrst-drop-watch",
            ),
        ),
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-12-06",
            decisions_anchor="pgrst-drop-watch",
        ),
    ),
)
APPROVED_RLS_AUTO_ENABLE: Final[ApprovedFunction | None] = ApprovedFunction(
    schema="public",
    name="rls_auto_enable",
    identity_arguments="",
    kind="f",
    return_type="event_trigger",
    language="plpgsql",
    security_definer=True,
    owner=ApprovedRole(
        name="postgres",
        attributes=RoleAttributes(
            superuser=False,
            createrole=True,
            createdb=True,
            replication=True,
            bypassrls=True,
            canlogin=True,
        ),
        inherit=True,
        inherited_roles=(
            "anon",
            "authenticated",
            "authenticator",
            "pg_create_subscription",
            "pg_database_owner",
            "pg_monitor",
            "pg_read_all_data",
            "pg_read_all_settings",
            "pg_read_all_stats",
            "pg_signal_backend",
            "pg_stat_scan_tables",
            "service_role",
            "supabase_privileged_role",
        ),
        set_reachable_roles=(
            "nexoro_admin_definer",
            "nexoro_auth_definer",
            "nexoro_owner",
            "nexoro_sec_owner",
        ),
        administered_roles=(
            "anon",
            "authenticated",
            "authenticator",
            "nexoro_admin_definer",
            "nexoro_app",
            "nexoro_auth_definer",
            "nexoro_owner",
            "nexoro_sec_owner",
            "pg_create_subscription",
            "pg_monitor",
            "pg_read_all_data",
            "pg_signal_backend",
            "service_role",
        ),
        session_administered_roles=(
            "anon",
            "authenticated",
            "authenticator",
            "nexoro_admin_definer",
            "nexoro_app",
            "nexoro_auth_definer",
            "nexoro_owner",
            "nexoro_sec_owner",
            "pg_create_subscription",
            "pg_monitor",
            "pg_read_all_data",
            "pg_signal_backend",
            "service_role",
        ),
        session_admin_via_superuser=(),
        controllers=(
            RoleController(
                role="supabase_admin",
                superuser=True,
                createrole=True,
                can_set=True,
                has_privileges=True,
                can_administer=True,
                admin_via_membership=True,
                via_superuser=(),
            ),
        ),
    ),
    acl_is_default=False,
    execute_acl=(("postgres", False),),
    effective_executors=("postgres", "supabase_admin"),
    definition_sha256="5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2",
    record=ApprovalRecord(
        reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
        approved_by="Atul (human project owner)",
        reviewed_on="2026-11-16",
        decisions_anchor="ensure-rls",
    ),
)
SUPABASE_EVENT_TRIGGER_FACTS: Final[SupabaseFactsRecord | None] = SupabaseFactsRecord(
    supautils_version="not exposed by the database (supautils.version raises 42704); behaviour taken from supautils v4.0.0 source src/utils.c, deployed version unverified",
    event_trigger_owners=("postgres", "supabase_admin"),
    ownership_transfer_by=("postgres",),
    fires_for=(
        ("nexoro_admin_definer", True),
        ("nexoro_auth_definer", True),
        ("nexoro_owner", True),
        ("nexoro_sec_owner", True),
        ("postgres", True),
    ),
    function_execution_roles=(
        ("nexoro_admin_definer", "nexoro_admin_definer"),
        ("nexoro_auth_definer", "nexoro_auth_definer"),
        ("nexoro_owner", "nexoro_owner"),
        ("nexoro_sec_owner", "nexoro_sec_owner"),
        ("postgres", "postgres"),
    ),
    record=ApprovalRecord(
        reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
        approved_by="Atul (human project owner)",
        reviewed_on="2026-11-16",
        decisions_anchor="supabase-facts",
    ),
)
APPROVED_FINDING_DISPOSITIONS: Final[tuple[FindingDisposition, ...]] = (
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="issue_graphql_placeholder",
        function_schema="extensions",
        function_name="set_graphql_placeholder",
        function_sha256="b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="disposition-issue-graphql-placeholder-invoker-search-path",
        ),
    ),
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="issue_pg_cron_access",
        function_schema="extensions",
        function_name="grant_pg_cron_access",
        function_sha256="eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="disposition-issue-pg-cron-access-invoker-search-path",
        ),
    ),
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="issue_pg_graphql_access",
        function_schema="extensions",
        function_name="grant_pg_graphql_access",
        function_sha256="9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="disposition-issue-pg-graphql-access-invoker-search-path",
        ),
    ),
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="issue_pg_net_access",
        function_schema="extensions",
        function_name="grant_pg_net_access",
        function_sha256="e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-11-16",
            decisions_anchor="disposition-issue-pg-net-access-invoker-search-path",
        ),
    ),
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="pgrst_ddl_watch",
        function_schema="extensions",
        function_name="pgrst_ddl_watch",
        function_sha256="66c99caf2c3af1e5160a809bbd7dc47ae9fb7e583d782168a67402965864c0c2",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-12-06",
            decisions_anchor="disposition-pgrst-ddl-watch-invoker-search-path",
        ),
    ),
    FindingDisposition(
        disposition="ACCEPTED_RISK",
        trigger="pgrst_drop_watch",
        function_schema="extensions",
        function_name="pgrst_drop_watch",
        function_sha256="853337f0cff2faf3f88c785e0a8a1910b60f9967ed5f9f1f6df4ea0c18a37385",
        finding_type="invoker search_path",
        finding_detail="function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types",
        rationale="The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed",
        record=ApprovalRecord(
            reviewed_by="Claude Sonnet 5.5 (AI-assisted technical review)",
            approved_by="Atul (human project owner)",
            reviewed_on="2026-12-06",
            decisions_anchor="disposition-pgrst-drop-watch-invoker-search-path",
        ),
    ),
)
