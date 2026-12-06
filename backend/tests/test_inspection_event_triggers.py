"""Stage 1.2 finding M-3: event triggers, hook functions and owner role authority (pure, no I/O).

Every row here is synthetic. Approvals used in tests are built from synthetic fixtures and passed
as arguments only; the policy module's approval list stays empty, its function approval and the
Supabase facts record unset (review correction 5, R7). Server capability and executor rows are
derived from the role model only where agreement itself is not under test (``test_role_graph.py``
tests the model and every disagreement path).
"""

import dataclasses
import inspect
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.db import ddl_hook_policy as policy
from app.db.approval_records import NOT_CONFIGURED, ValidatedPolicy
from app.db.bootstrap import RENDER_PLACEHOLDER_VERIFIER
from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.bootstrap_sql import render_bootstrap, render_teardown
from app.db.ddl_hook_policy import (
    ApprovalRecord,
    ApprovedFunction,
    ApprovedTrigger,
    RoleAttributes,
    SupabaseFactsRecord,
)
from app.db.inspection_checks import (
    APPROVAL_RECORDS_SECTION,
    DDL_HOOKS_SECTION,
    EVENT_TRIGGER_SECTION,
    FINGERPRINT_LIMITS,
    HOOK_ROLES_SECTION,
    RLS_AUTO_ENABLE_SECTION,
    Finding,
    RoleContext,
    RoleEvidence,
    Unavailable,
    ddl_hooks_summary,
    evaluate_approval_records,
    evaluate_definer_search_path,
    evaluate_event_triggers,
    evaluate_hook_roles,
    evaluate_rls_auto_enable,
    parse_search_path,
    search_path_schemas,
    server_major,
    split_identifier_list,
)
from app.db.names import ALL_NEXORO_ROLES, BOOTSTRAP_ROLE, SUPABASE_API_ROLES
from app.db.role_graph import (
    build_graph,
    effective_executors,
    model_capabilities,
    verified_executors,
)

PG17 = "170011"
SHA_A = "a" * 64
SHA_B = "b" * 64
SAFE_PATH = ["search_path=pg_catalog, pg_temp"]
PINNED = "pg_catalog, pg_temp"  # synthetic: the policy constant stays None (M2)
KEY = ("public", "rls_auto_enable")
TRIGGER_APPROVAL = "trigger ensure_rls: approval"
FN = "trigger ensure_rls function public.rls_auto_enable"
RLS = "public.rls_auto_enable"
RECORD = ApprovalRecord("reviewer", "director", "2026-11-11", "hook-approval-synthetic")
FACTS = SupabaseFactsRecord(
    "synthetic",
    ("supabase_admin",),
    ("supabase_admin",),
    tuple((r, True) for r in policy.DDL_EXECUTING_ROLES),
    tuple((r, r) for r in policy.DDL_EXECUTING_ROLES),
    RECORD,
)

_NO_ATTRS = dict.fromkeys(policy.SECURITY_ATTRIBUTES, False)


def role(name: str, *, inherit: bool = True, **attributes: bool) -> dict[str, Any]:
    return {"role_name": name, **_NO_ATTRS, **attributes, "inherit": inherit}


def edge(granted: str, member: str, *, inherit: bool = True, set_: bool = True,
         admin: bool = False) -> dict[str, Any]:  # fmt: skip
    return {
        "role_name": granted,
        "member_name": member,
        "grantor_name": "supabase_admin",
        "inherit_option": inherit,
        "set_option": set_,
        "admin_option": admin,
    }


ROLES = [
    role("postgres", createrole=True, createdb=True, canlogin=True, bypassrls=True),
    role("pg_database_owner"),
    role("pg_read_server_files"),
    role("supabase_admin", superuser=True, canlogin=True, replication=True, bypassrls=True),
    role("anon"),
    role("authenticated"),
    role("service_role", bypassrls=True),
    role("hook_owner"),
]
OWNER_ROWS = [{"owner_name": "postgres"}]
TARGETS = ("postgres", "supabase_admin")


def capability_rows(roles: Sequence[dict[str, Any]], edges: Sequence[dict[str, Any]],
                    targets: Sequence[str]) -> list[dict[str, Any]]:  # fmt: skip
    """The full matrix of ordered role pairs (``targets`` kept for call-site readability)."""
    g = build_graph(list(roles), list(edges), OWNER_ROWS)
    return [
        {"from_role": a, "to_role": b, **vars(model_capabilities(g, a, b))}
        for a in sorted(g.attributes)
        for b in sorted(g.attributes)
        if a != b
    ]


def evidence(edges: Sequence[dict[str, Any]] = (), roles: Sequence[dict[str, Any]] = ROLES,
             targets: Sequence[str] = TARGETS) -> RoleEvidence:  # fmt: skip
    return RoleEvidence(
        list(roles), list(edges), OWNER_ROWS, capability_rows(roles, edges, targets)
    )


def ctx(edges: Sequence[dict[str, Any]] = (), roles: Sequence[dict[str, Any]] = ROLES,
        targets: Sequence[str] = TARGETS) -> RoleContext:  # fmt: skip
    return evaluate_hook_roles(evidence(edges, roles, targets), PG17, targets)[1]


def executor_rows(
    grantees: Sequence[str],
    edges: Sequence[dict[str, Any]] = (),
    roles: Sequence[dict[str, Any]] = ROLES,
    args: str = "",
) -> list[dict[str, Any]]:
    g = build_graph(list(roles), list(edges), OWNER_ROWS)
    named = [x for x in grantees if x != "PUBLIC"]
    return [
        {
            "identity_arguments": args,
            "role_name": r,
            "inherited_execute": g.attributes[r].superuser
            or "PUBLIC" in grantees
            or any(model_capabilities(g, r, x).can_inherit for x in named),
            "set_to_grantee": any(model_capabilities(g, r, x).can_set for x in named),
        }
        for r in sorted(g.attributes)
    ]


def trigger(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "trigger_name": "ensure_rls",
        "event": "ddl_command_end",
        "enabled": "O",
        "trigger_owner": "supabase_admin",
        "tags": ["CREATE TABLE"],
        "function_schema": "public",
        "function_name": "rls_auto_enable",
        "function_owner": "postgres",
        "security_definer": False,
        "function_language": "plpgsql",
        "function_config": None,
        "definition_sha256": SHA_A,
    }
    row.update(overrides)
    return row


def details(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema_name": "public",
        "function_name": "rls_auto_enable",
        "kind": "f",
        "owner": "postgres",
        "security_definer": False,
        "language": "plpgsql",
        "return_type": "event_trigger",
        "identity_arguments": "",
        "function_config": None,
        "definition_bytes": 512,
        "definition_sha256": SHA_A,
        "mentions_rls": True,
        "reads_ddl_commands": True,
        "mentions_grant": False,
        "execute_grantees": ["postgres"],
        "execute_grantable": [],
        "acl_is_default": False,
    }
    row.update(overrides)
    return row


def schema(name: str, owner: str = "postgres", grantees: Any = None) -> dict[str, Any]:
    return {
        "schema_name": name,
        "owner": owner,
        "create_grantees": [owner] if grantees is None else grantees,
    }


def function_approval(
    row: dict[str, Any],
    context: RoleContext,
    executors: Sequence[dict[str, Any]],
    **overrides: Any,
) -> ApprovedFunction:
    owner, problem = context.observed(row["owner"])
    assert owner is not None and context.graph is not None, problem
    definer = row["security_definer"]
    found = effective_executors(
        verified_executors(
            context.graph, executors, row["execute_grantees"], row["identity_arguments"]
        ),
        context.authorities,
    )
    fields: dict[str, Any] = {
        "schema": row["schema_name"],
        "name": row["function_name"],
        "identity_arguments": row["identity_arguments"],
        "kind": row["kind"],
        "return_type": row["return_type"],
        "language": row["language"],
        "security_definer": definer,
        "owner": owner,
        "acl_is_default": row["acl_is_default"],
        "execute_acl": tuple(
            sorted((g, g in row["execute_grantable"]) for g in row["execute_grantees"])
        ),
        "effective_executors": found if definer else None,
        "definition_sha256": row["definition_sha256"],
        "record": RECORD,
    }
    fields.update(overrides)
    return ApprovedFunction(**fields)


def trigger_approval(row: dict[str, Any], context: RoleContext, function: ApprovedFunction,
                     **overrides: Any) -> ApprovedTrigger:  # fmt: skip
    owner, problem = context.observed(row["trigger_owner"])
    assert owner is not None, problem
    fields: dict[str, Any] = {
        "name": row["trigger_name"],
        "event": row["event"],
        "enabled": row["enabled"],
        "tags": tuple(row["tags"]) if row["tags"] is not None else None,
        "owner": owner,
        "function": function,
        "record": RECORD,
    }
    fields.update(overrides)
    return ApprovedTrigger(**fields)


def events(rows: Any = None, *, function_rows: Any = None, executors: Any = None,
           context: RoleContext | None = None, approved: Sequence[ApprovedTrigger] = (),
           facts: SupabaseFactsRecord | None = None, privileges: Any = None,
           version: object = PG17, pinned: str | None = None) -> list[Finding]:  # fmt: skip
    return evaluate_event_triggers(
        [trigger()] if rows is None else rows,
        version,
        privileges,
        {KEY: [details()] if function_rows is None else function_rows},
        {KEY: executor_rows(["postgres"]) if executors is None else executors},
        ctx() if context is None else context,
        validated=ValidatedPolicy(tuple(approved), None, facts, (), True),
        pinned_search_path=pinned,
    )


def rls(rows: Any = None, *, deps: Any = (), triggers: Any = (), executors: Any = None,
        context: RoleContext | None = None, approved: ApprovedFunction | None = None,
        privileges: Any = None, version: object = PG17,
        pinned: str | None = None) -> list[Finding]:  # fmt: skip
    return evaluate_rls_auto_enable(
        [details()] if rows is None else rows,
        list(deps) if isinstance(deps, tuple) else deps,
        list(triggers) if isinstance(triggers, tuple) else triggers,
        privileges,
        server_version_num=version,
        executors=executor_rows(["postgres"]) if executors is None else executors,
        roles=ctx() if context is None else context,
        validated=ValidatedPolicy((), approved, None, (), True),
        pinned_search_path=pinned,
    )


def by_name(findings: Sequence[Finding], name: str) -> Finding:
    matches = [f for f in findings if f.name == name]
    assert len(matches) == 1, [f.name for f in findings]
    return matches[0]


def statuses(findings: Sequence[Finding]) -> set[str]:
    return {f.status for f in findings}


# ---------------------------------------------------------------- policy data (correction 5, R7)


def test_approvals_and_facts_are_the_reviewed_ones() -> None:
    assert len(policy.APPROVED_EVENT_TRIGGERS) == 7
    assert policy.APPROVED_RLS_AUTO_ENABLE is not None
    assert policy.SUPABASE_EVENT_TRIGGER_FACTS is not None


def test_policy_tables_cover_the_same_reviewed_versions() -> None:
    assert set(policy.EVENT_TYPES_BY_MAJOR) == set(policy.BOOTSTRAP_TAGS_BY_MAJOR)
    assert set(policy.EVENT_TYPES_BY_MAJOR) == set(policy.TEARDOWN_TAGS_BY_MAJOR)
    assert set(policy.EVENT_TYPES_BY_MAJOR) == set(policy.MIGRATION_TAGS_BY_MAJOR)
    assert policy.ROLE_SEMANTICS_REVIEWED_MAJORS <= set(policy.EVENT_TYPES_BY_MAJOR)
    for major, events_ in policy.EVENT_TYPES_BY_MAJOR.items():
        assert policy.DDL_EVENTS <= events_
        ours = (
            policy.BOOTSTRAP_TAGS_BY_MAJOR[major]
            | policy.TEARDOWN_TAGS_BY_MAJOR[major]
            | policy.MIGRATION_TAGS_BY_MAJOR[major]
        )
        assert policy.DROP_TAGS <= ours


def test_login_event_is_reviewed_for_postgresql_17() -> None:
    assert "login" in policy.EVENT_TYPES_BY_MAJOR[17]


def test_six_security_attributes_are_separate_from_inherit() -> None:
    """R6 condition 1: INHERIT is the membership-related seventh attribute, not a security one."""
    assert policy.SECURITY_ATTRIBUTES == (
        "superuser", "createrole", "createdb", "replication", "bypassrls", "canlogin",
    )  # fmt: skip
    assert tuple(f.name for f in dataclasses.fields(RoleAttributes)) == policy.SECURITY_ATTRIBUTES
    assert "inherit" in {f.name for f in dataclasses.fields(policy.ApprovedRole)}


def test_untrusted_classes_come_from_the_named_roles() -> None:
    assert policy.UNTRUSTED_REQUIRED_ROLES == SUPABASE_API_ROLES
    assert policy.UNTRUSTED_OPTIONAL_ROLES == ALL_NEXORO_ROLES
    assert BOOTSTRAP_ROLE not in (
        *policy.UNTRUSTED_REQUIRED_ROLES,
        *policy.UNTRUSTED_OPTIONAL_ROLES,
    )


# ---------------------------------------------------------------- policy tags vs the real SQL

# (pattern, command tag or None, reason). Event triggers never fire for shared objects (roles) or
# for utility commands outside the firing matrix (SET, RESET, SELECT): PostgreSQL 17 docs, 9.30.
_STATEMENT_KINDS: tuple[tuple[str, str | None, str], ...] = (
    (r"SET LOCAL ", None, "SET is not in the firing matrix"),
    (r"RESET ROLE$", None, "RESET is not in the firing matrix"),
    (r"SELECT ", None, "SELECT is not DDL"),
    (r"(CREATE|ALTER|DROP) ROLE ", None, "role commands act on shared objects"),
    (r"GRANT [a-z_, ]+ TO ", None, "role membership grants act on shared objects"),
    (r"DO \$do\$", None, "DO is not in the firing matrix; its body only checks and raises"),
    (r"INSERT INTO ", None, "DML is not DDL"),
    (r"UPDATE ", None, "DML is not DDL"),
    (r"CREATE TABLE ", "CREATE TABLE", ""),
    (r"ALTER TABLE ", "ALTER TABLE", ""),
    (r"DROP TABLE ", "DROP TABLE", ""),
    (r"ALTER POLICY ", "ALTER POLICY", ""),
    (r"CREATE POLICY ", "CREATE POLICY", ""),
    (r"DROP POLICY ", "DROP POLICY", ""),
    (r"GRANT [A-Z, ]+ ON ", "GRANT", ""),
    (r"GRANT [A-Z, ]+\(", "GRANT", "column-level GRANT"),
    (r"REVOKE [A-Z ]+ ON ", "REVOKE", ""),
    (r"REVOKE [A-Z ]+\(", "REVOKE", "column-level REVOKE"),
    (r"ALTER DEFAULT PRIVILEGES ", "ALTER DEFAULT PRIVILEGES", ""),
    (r"CREATE SCHEMA ", "CREATE SCHEMA", ""),
    (r"CREATE (OR REPLACE )?FUNCTION ", "CREATE FUNCTION", ""),
    (r"CREATE (UNIQUE )?INDEX ", "CREATE INDEX", ""),
    (r"DROP FUNCTION ", "DROP FUNCTION", ""),
    (r"DROP INDEX ", "DROP INDEX", "fires ddl_command_start/end and sql_drop (PG17 matrix)"),
    (r"CREATE TRIGGER ", "CREATE TRIGGER", ""),
    (r"DROP TRIGGER ", "DROP TRIGGER", "fires ddl_command_start/end and sql_drop"),
    (r"DROP OWNED BY ", "DROP OWNED", ""),
)


def _firing_tags(sqls: Sequence[str]) -> set[str]:
    tags: set[str] = set()
    for sql in sqls:
        kinds = [(tag, why) for pattern, tag, why in _STATEMENT_KINDS if re.match(pattern, sql)]
        assert len(kinds) == 1, f"unclassified or ambiguous statement: {sql[:60]}"
        tag = kinds[0][0]
        if tag is not None:
            tags.add(tag)
    return tags


def test_policy_tags_match_every_rendered_bootstrap_statement() -> None:
    config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7"})
    sqls = [s.sql for s in render_bootstrap(config, RENDER_PLACEHOLDER_VERIFIER)]
    assert _firing_tags(sqls) == policy.BOOTSTRAP_TAGS_BY_MAJOR[17]


def test_policy_tags_match_every_rendered_teardown_statement() -> None:
    sqls = [s.sql for s in render_teardown()]
    assert _firing_tags(sqls) == policy.TEARDOWN_TAGS_BY_MAJOR[17]


def test_policy_tags_match_every_rendered_migration_statement() -> None:
    """The T9 gate also guards ``app.db.migrate``: its DDL must be in the reported firing set."""
    from app.db.migrate import BASE, HEAD, apply_statements, rollback_statements

    # Everything the runner can emit: a fresh apply to the head and a full rollback to base.
    sqls = [s.sql for s in (*apply_statements(), *rollback_statements(HEAD, BASE))]
    assert _firing_tags(sqls) == policy.MIGRATION_TAGS_BY_MAJOR[17]
    assert policy.EVENT_TYPES_BY_MAJOR.keys() == policy.MIGRATION_TAGS_BY_MAJOR.keys()
    # every DROP the migrations emit also fires sql_drop: leaving one out would under-report
    # which sql_drop triggers can fire (the unsafe direction)
    emitted = _firing_tags(sqls)
    assert {t for t in emitted if t.startswith("DROP ")} <= policy.DROP_TAGS


def test_every_drop_tag_the_migrations_emit_is_reported_for_sql_drop_triggers() -> None:
    """The failing case that exposed the gap: DROP INDEX (ib1 and the usage migration rollbacks)."""
    assert "DROP INDEX" in policy.MIGRATION_TAGS_BY_MAJOR[17]
    assert "DROP INDEX" in policy.DROP_TAGS
    assert _firing_tags(["DROP INDEX nexoro.x_idx"]) == {"DROP INDEX"}


def test_statement_classifier_rejects_unknown_statements() -> None:
    try:
        _firing_tags(["CREATE VIEW nexoro.v AS SELECT 1"])
    except AssertionError:
        pass
    else:
        pytest.fail("an unclassified statement was accepted")


# ---------------------------------------------------------------- version handling (correction 1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("170011", 17),
        (170011, 17),
        ("160004", 16),
        ("180000", 18),
        (None, None),
        ("", None),
        ("abc", None),
        ("17.11", None),
        ("90624", None),  # pre-10 numbering: not plausible for a supported server
        ("1700110", None),
        ("070011", None),
        (" 170011", None),
        (
            "".join(map(chr, (0x661, 0x667, 0x660, 0x660, 0x661, 0x661))),
            None,
        ),  # Arabic-Indic digits for 170011
        (True, None),
        (17.0, None),
    ],
)
def test_server_major_parses_only_plausible_version_numbers(
    value: object, expected: object
) -> None:
    assert server_major(value) == expected


@pytest.mark.parametrize("version", [None, "", "garbage", "90624"])
def test_unavailable_or_unparseable_version_fails_closed(version: object) -> None:
    findings = evaluate_event_triggers([trigger()], version, None)
    assert [f.status for f in findings] == ["UNKNOWN"]
    assert "not evaluated" in findings[0].detail


@pytest.mark.parametrize("version", ["160004", "180000", "150010"])
def test_unreviewed_major_version_fails_closed(version: str) -> None:
    findings = evaluate_event_triggers([trigger()], version, None)
    assert [f.status for f in findings] == ["UNKNOWN"]
    assert "not reviewed" in findings[0].detail


def test_reviewed_version_is_reported() -> None:
    findings = evaluate_event_triggers([], PG17, None)
    assert by_name(findings, "server version").status == "OK"


def test_unreviewed_version_blocks_the_summary_even_without_triggers() -> None:
    findings = evaluate_event_triggers([], "180000", None)
    findings += rls(version="180000") + evaluate_hook_roles(evidence(), "180000", TARGETS)[0]
    assert ddl_hooks_summary(findings).status == "UNKNOWN"


def test_login_event_is_not_known_before_it_is_reviewed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        policy.EVENT_TYPES_BY_MAJOR, 17, policy.EVENT_TYPES_BY_MAJOR[17] - {"login"}
    )
    findings = evaluate_event_triggers([trigger(event="login", tags=None)], PG17, None)
    assert by_name(findings, "trigger ensure_rls: event").status == "ATTENTION"


# ---------------------------------------------------------------- search_path parsing


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pg_catalog, pg_temp", ["pg_catalog", "pg_temp"]),
        ('"$user", public', ["$user", "public"]),
        ("$user,public", ["$user", "public"]),
        ("PG_TEMP", ["pg_temp"]),
        ('"PG_TEMP"', ["PG_TEMP"]),
        ('"a""b" , c', ['a"b', "c"]),
        ('""', [""]),
        ("  extensions  ,\tpg_temp ", ["extensions", "pg_temp"]),
    ],
)
def test_split_identifier_list_follows_postgresql(raw: str, expected: list[str]) -> None:
    assert split_identifier_list(raw) == expected


@pytest.mark.parametrize("raw", ["", "a,", ",a", "a,,b", '"unterminated', "a b", '"a"b'])
def test_split_identifier_list_rejects_malformed_values(raw: str) -> None:
    try:
        split_identifier_list(raw)
    except ValueError:
        pass
    else:
        pytest.fail(f"accepted {raw!r}")


def test_parse_search_path_reads_only_the_search_path_entry() -> None:
    assert parse_search_path(None) is None
    assert parse_search_path(["statement_timeout=5s"]) is None
    assert parse_search_path(["statement_timeout=5s", "search_path=a, pg_temp"]) == ["a", "pg_temp"]
    assert parse_search_path(['search_path=""']) == []


@pytest.mark.parametrize(
    "config",
    [
        "search_path=pg_temp",  # not an array
        [1],
        ["search_path"],
        ["search_path=a", "search_path=b"],
        ['search_path="unterminated'],
    ],
)
def test_parse_search_path_rejects_unexpected_metadata(config: object) -> None:
    try:
        parse_search_path(config)
    except ValueError:
        pass
    else:
        pytest.fail(f"accepted {config!r}")


def test_search_path_schemas_lists_only_schemas_needing_a_privilege_check() -> None:
    config = ['search_path="$user", pg_catalog, extensions, pg_temp_3, pg_temp']
    assert search_path_schemas(config) == ["extensions"]
    assert search_path_schemas(['search_path="bad']) == []


# ---------------------------------------------------------------- SECURITY DEFINER search_path


def definer_path(config: object, privileges: Any = None) -> Finding:
    return evaluate_definer_search_path("s", "f", "postgres", config, privileges)


def test_safe_definer_search_path_is_ok() -> None:
    assert definer_path(SAFE_PATH).status == "OK"
    assert definer_path(["search_path=PG_CATALOG, PG_TEMP"]).status == "OK"
    owned = ["search_path=pg_catalog, extensions, pg_temp"]
    assert definer_path(owned, [schema("extensions")]).status == "OK"


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        (None, "no search_path set"),
        (["statement_timeout=5s"], "no search_path set"),
        (['search_path=""'], "pg_temp is not listed"),
        (["search_path=pg_catalog"], "pg_temp is not listed"),
        (["search_path=pg_temp, pg_catalog"], "pg_temp is not listed"),
        (["search_path=pg_catalog, pg_temp, pg_temp"], "pg_temp is not listed"),
        (['search_path=pg_catalog, "PG_TEMP"'], "pg_temp is not listed"),
        (['search_path="$user", pg_catalog, pg_temp'], "$user"),
        (["search_path=pg_catalog, pg_temp_3, pg_temp"], "specific temporary schema"),
    ],
)
def test_unsafe_definer_search_paths_need_attention(config: object, reason: str) -> None:
    finding = definer_path(config, [])
    assert finding.status == "ATTENTION"
    assert reason in finding.detail


@pytest.mark.parametrize(
    ("privileges", "reason"),
    [
        ([schema("public", grantees=["postgres", "PUBLIC"])], "grants CREATE to PUBLIC"),
        ([schema("public", grantees=["anon", "postgres"])], "grants CREATE to anon"),
        ([schema("public", owner="pg_database_owner")], "owned by pg_database_owner"),
        ([], "does not exist"),
    ],
)
def test_writable_or_shadowable_schemas_need_attention(privileges: Any, reason: str) -> None:
    finding = definer_path(["search_path=public, pg_catalog, pg_temp"], privileges)
    assert finding.status == "ATTENTION"
    assert reason in finding.detail


@pytest.mark.parametrize(
    "privileges",
    [
        None,
        Unavailable("42501"),
        [schema("public", owner=None)],  # type: ignore[arg-type]
        [schema("public", owner="unknown (OID=12345)")],
        [{"schema_name": "public", "owner": "postgres", "create_grantees": None}],
        [schema("public", grantees=["unknown (OID=99)"])],
        [schema("public", grantees="postgres")],
    ],
)
def test_unreadable_schema_privileges_are_unknown(privileges: Any) -> None:
    finding = definer_path(["search_path=public, pg_temp"], privileges)
    assert finding.status == "UNKNOWN"


@pytest.mark.parametrize("config", [['search_path="x'], ["search_path=a", "search_path=b"], [7]])
def test_unparseable_definer_search_path_is_unknown(config: object) -> None:
    assert definer_path(config).status == "UNKNOWN"


def test_problems_outrank_unknowns() -> None:
    finding = definer_path(['search_path="$user", public, pg_temp'], Unavailable("42501"))
    assert finding.status == "ATTENTION"


# ---------------------------------------------------------- catalog completeness (correction 4)


@pytest.mark.parametrize(
    "overrides",
    [
        {"function_schema": None, "function_name": None, "function_owner": None},
        {"function_language": None},
        {"security_definer": None},
        {"definition_sha256": None},
        {"trigger_owner": None},
        {"event": None},
        {"enabled": None},
        {"trigger_owner": "unknown (OID=16384)"},
        {"function_owner": "unknown (OID=16384)"},
        {"tags": []},
        {"tags": "CREATE TABLE"},
        {"tags": [None]},
        {"tags": [""]},
        {"security_definer": "f"},
        {"event": 3},
        {"function_config": "search_path=pg_temp"},
        {"definition_sha256": "A" * 64},
        {"definition_sha256": "abc"},
    ],
)
def test_incomplete_or_unexpected_trigger_metadata_is_unknown(overrides: dict[str, Any]) -> None:
    findings = events([trigger(**overrides)])
    row_findings = [f for f in findings if f.name.startswith("trigger ")]
    assert [f.status for f in row_findings] == ["UNKNOWN"]
    assert "incomplete catalog metadata" in row_findings[0].detail


def test_refused_event_trigger_query_is_unknown() -> None:
    assert by_name(events(Unavailable("42501")), "pg_event_trigger").status == "UNKNOWN"


def test_duplicate_trigger_rows_are_unknown() -> None:
    assert by_name(events([trigger(), trigger()]), "catalog").status == "UNKNOWN"


@pytest.mark.parametrize(
    ("overrides", "name"),
    [({"event": "ddl_command_middle"}, "trigger ensure_rls: event"),
     ({"enabled": "X"}, "trigger ensure_rls: enabled")],
)  # fmt: skip
def test_unexpected_event_or_state_needs_attention(overrides: dict[str, Any], name: str) -> None:
    findings = events([trigger(**overrides)])
    assert by_name(findings, name).status == "ATTENTION"
    assert not any(f.name.endswith(": approval") for f in findings)


def test_no_approval_is_ok_while_approvals_are_empty() -> None:
    findings = events() + rls()
    approvals = [f for f in findings if f.name.endswith(": approval")]
    assert {f.status for f in approvals} == {"UNKNOWN"}
    assert len(approvals) == 3  # trigger, its function, rls_auto_enable
    assert SHA_A in by_name(findings, TRIGGER_APPROVAL).detail


# ---------------------------------------------------------------- firing scope and R7 gate


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"tags": ["CREATE VIEW"]}, "fires for none of them"),
        (
            {"tags": None},
            "fires for ALTER DEFAULT PRIVILEGES, ALTER POLICY, ALTER TABLE, CREATE FUNCTION, "
            "CREATE INDEX, CREATE POLICY, "
            "CREATE SCHEMA, CREATE TABLE, CREATE TRIGGER, DROP FUNCTION, DROP INDEX, DROP OWNED, "
            "DROP POLICY, DROP TABLE, DROP TRIGGER, GRANT, REVOKE",
        ),
        ({"tags": ["GRANT", "CREATE TABLE"]}, "fires for CREATE TABLE, GRANT"),
        ({"event": "ddl_command_start", "tags": ["DROP OWNED"]}, "fires for DROP OWNED"),
        (
            {"event": "sql_drop", "tags": None},
            "fires for DROP FUNCTION, DROP INDEX, DROP OWNED, DROP POLICY, DROP TABLE, "
            "DROP TRIGGER",
        ),
        ({"event": "sql_drop", "tags": ["GRANT"]}, "fires for none of them"),
        ({"tags": None, "enabled": "D"}, "(currently disabled)"),
        ({"event": "table_rewrite", "tags": None}, "table_rewrite: not fired by them"),
    ],
)
def test_bootstrap_and_teardown_overlap(overrides: dict[str, Any], expected: str) -> None:
    finding = by_name(events([trigger(**overrides)]), "trigger ensure_rls: bootstrap/teardown DDL")
    assert finding.status == "INFO"
    assert expected in finding.detail
    assert finding.detail.endswith("(PostgreSQL core semantics; Supabase unverified)")


def test_supabase_facts_gate_blocks_until_a_record_exists() -> None:
    gate = by_name(events(), "Supabase event-trigger semantics")
    assert gate.status == "UNKNOWN"
    assert ddl_hooks_summary(events() + rls() + _roles()).status != "OK"
    with_facts = events(facts=FACTS)
    assert by_name(with_facts, "Supabase event-trigger semantics").status == "INFO"
    overlap = by_name(with_facts, "trigger ensure_rls: bootstrap/teardown DDL")
    assert "Supabase unverified" not in overlap.detail


@pytest.mark.parametrize(("enabled", "status"), [("O", "ATTENTION"), ("A", "ATTENTION"),
                                                 ("R", "ATTENTION"), ("D", "INFO")])  # fmt: skip
def test_login_triggers_need_attention_unless_disabled(enabled: str, status: str) -> None:
    findings = events([trigger(event="login", tags=None, enabled=enabled)])
    assert by_name(findings, "trigger ensure_rls: login trigger").status == status


# ---------------------------------------------------------------- hook functions (M1)


def test_non_sql_trigger_function_has_no_meaningful_fingerprint() -> None:
    findings = events(function_rows=[details(language="c")])
    assert by_name(findings, f"{FN}: fingerprint").status == "UNKNOWN"


def test_definer_function_search_path_is_checked() -> None:
    findings = events(function_rows=[details(security_definer=True)])
    assert by_name(findings, f"{FN}: SECURITY DEFINER search_path").status == "ATTENTION"
    assert by_name(events(), f"{FN}: privileges").status == "INFO"


def test_trigger_function_details_missing_or_refused_are_unknown() -> None:
    findings = evaluate_event_triggers([trigger()], PG17, None, {}, {}, ctx())
    assert by_name(findings, FN).status == "UNKNOWN"
    assert by_name(events(function_rows=Unavailable("42501")), FN).status == "UNKNOWN"
    assert by_name(events(function_rows=[]), FN).status == "ATTENTION"


@pytest.mark.parametrize(
    "overrides",
    [
        {"owner": None}, {"security_definer": None}, {"language": None},
        {"definition_sha256": None}, {"definition_bytes": None}, {"execute_grantees": None},
        {"execute_grantable": None}, {"acl_is_default": None}, {"mentions_rls": None},
        {"identity_arguments": None}, {"owner": "unknown (OID=10)"},
        {"execute_grantees": ["unknown (OID=10)"]}, {"execute_grantees": "PUBLIC"},
        {"execute_grantees": ["postgres", "postgres"]}, {"execute_grantable": ["anon"]},
        {"acl_is_default": "f"}, {"definition_bytes": 0}, {"definition_bytes": True},
        {"definition_bytes": "512"}, {"security_definer": "t"},
        {"function_config": "search_path=pg_temp"}, {"definition_sha256": "zz"},
    ],
)  # fmt: skip
def test_incomplete_function_metadata_is_unknown(overrides: dict[str, Any]) -> None:
    findings = rls([details(**overrides)])
    finding = by_name(findings, RLS)
    assert finding.status == "UNKNOWN"
    assert "incomplete catalog metadata" in finding.detail
    assert not any(f.status == "OK" for f in findings)


@pytest.mark.parametrize(
    ("rows", "status"),
    [(Unavailable("42501"), "UNKNOWN"), ([], "ATTENTION"), ([details(), details()], "UNKNOWN")],
)
def test_rls_auto_enable_presence(rows: Any, status: str) -> None:
    findings = rls(rows)
    assert by_name(findings, RLS).status == status
    assert by_name(findings, "assurance limits").status == "INFO"


def test_unexpected_kind_or_return_type_is_unknown() -> None:
    assert by_name(rls([details(kind="p")]), RLS).status == "UNKNOWN"
    assert by_name(rls([details(return_type="void")]), f"{RLS}: return type").status == "UNKNOWN"


@pytest.mark.parametrize("version", [None, "garbage", "160004", "180000"])
def test_rls_auto_enable_is_version_gated(version: object) -> None:
    """N5: owner authority and approval need reviewed role semantics."""
    findings = rls(version=version)
    assert [(f.name, f.status) for f in findings] == [
        ("server version", "UNKNOWN"),
        ("assurance limits", "INFO"),
    ]


# ---------------------------------------------------------------- owner authority (R4)


def test_direct_owner_attributes_are_reported() -> None:
    finding = by_name(rls(), f"{RLS}: owner authority")
    assert finding.status == "INFO"
    assert "postgres: direct attributes createrole, createdb, bypassrls, canlogin" in finding.detail


def test_inherited_special_attributes_are_not_conferred() -> None:
    edges = [edge("supabase_admin", "hook_owner"), edge("service_role", "hook_owner")]
    context = ctx(edges, targets=("hook_owner",))
    row = details(owner="hook_owner")
    findings = rls([row], context=context, executors=executor_rows(["postgres"], edges))
    owner = by_name(findings, f"{RLS}: owner authority")
    assert "hook_owner: direct attributes none" in owner.detail
    inherited = by_name(findings, f"{RLS}: inherited special attributes")
    assert inherited.status == "INFO"
    assert "not conferred" in inherited.detail
    assert "supabase_admin: superuser, replication, bypassrls, canlogin" in inherited.detail
    assert "service_role: bypassrls" in inherited.detail
    observed, _ = context.observed("hook_owner")
    assert observed is not None and observed.attributes == RoleAttributes(**_NO_ATTRS)


def test_owner_authority_is_unknown_without_a_trustworthy_role_context() -> None:
    broken = RoleContext(
        None, {}, "server and catalog model disagree on anon -> postgres (can_set)"
    )
    findings = rls(context=broken, approved=None)
    assert by_name(findings, f"{RLS}: owner authority").status == "UNKNOWN"
    assert by_name(findings, f"{RLS}: EXECUTE").status == "UNKNOWN"
    assert by_name(findings, f"{RLS}: approval").status == "UNKNOWN"
    row, executors = details(), executor_rows(["postgres"])
    approved = function_approval(row, ctx(), executors)
    assert by_name(rls(context=broken, approved=approved), f"{RLS}: approval").status == "UNKNOWN"


# ---------------------------------------------------------------- effective EXECUTE (R3, D1)


def test_definer_executable_only_by_owner_and_superusers_is_ok() -> None:
    row = details(security_definer=True, function_config=SAFE_PATH)
    assert by_name(rls([row]), f"{RLS}: EXECUTE").status == "OK"


def test_definer_with_public_execute_needs_attention_even_when_approved() -> None:
    row = details(security_definer=True, function_config=SAFE_PATH,
                  execute_grantees=["PUBLIC", "postgres"])  # fmt: skip
    executors = executor_rows(["PUBLIC", "postgres"])
    approved = function_approval(row, ctx(), executors)
    findings = rls([row], executors=executors, approved=approved)
    assert by_name(findings, f"{RLS}: EXECUTE").status == "ATTENTION"
    assert by_name(findings, f"{RLS}: approval").status == "OK"  # the approval itself matches
    assert ddl_hooks_summary(findings + events(facts=FACTS) + _roles()).status == "ATTENTION"


@pytest.mark.parametrize(
    ("edges", "grantees", "expected"),
    [
        ([edge("hook_owner", "anon", inherit=False)], ["hook_owner"], "anon"),  # SET to grantee
        ([edge("hook_owner", "authenticated", set_=False)], ["hook_owner"], "authenticated"),
        ([], ["anon"], "anon"),  # direct grant
    ],
)
def test_untrusted_effective_executors_of_a_definer_need_attention(
    edges: list[dict[str, Any]], grantees: list[str], expected: str
) -> None:
    row = details(security_definer=True, function_config=SAFE_PATH, execute_grantees=grantees)
    findings = rls([row], context=ctx(edges), executors=executor_rows(grantees, edges))
    finding = by_name(findings, f"{RLS}: EXECUTE")
    assert finding.status == "ATTENTION"
    assert expected in finding.detail


def test_definer_public_execute_stays_attention_when_executors_are_unknown() -> None:
    row = details(security_definer=True, function_config=SAFE_PATH, execute_grantees=["PUBLIC"])
    finding = by_name(rls([row], executors=Unavailable("42501")), f"{RLS}: EXECUTE")
    assert finding.status == "ATTENTION"


@pytest.mark.parametrize("executors", [Unavailable("42501"), []])
def test_unreadable_or_incomplete_executors_are_unknown(executors: Any) -> None:
    assert by_name(rls(executors=executors), f"{RLS}: EXECUTE").status == "UNKNOWN"


def test_executor_disagreement_is_unknown() -> None:
    rows = executor_rows(["postgres"])
    next(r for r in rows if r["role_name"] == "anon")["inherited_execute"] = True
    assert by_name(rls(executors=rows), f"{RLS}: EXECUTE").status == "UNKNOWN"


# ---------------------------------------------------------------- function approval (M1)


def test_matching_function_approval_is_ok_and_states_its_limits() -> None:
    row, executors = details(), executor_rows(["postgres"])
    finding = by_name(rls(approved=function_approval(row, ctx(), executors)), f"{RLS}: approval")
    assert finding.status == "OK"
    assert "not proven" in finding.detail


def test_function_approval_default_is_unreviewed_and_shows_the_hash() -> None:
    finding = by_name(rls(), f"{RLS}: approval")
    assert finding.status == "UNKNOWN"
    assert "not yet reviewed" in finding.detail and SHA_A in finding.detail


def _with_owner(approved: ApprovedFunction, **changes: Any) -> ApprovedFunction:
    return dataclasses.replace(approved, owner=dataclasses.replace(approved.owner, **changes))


@pytest.mark.parametrize(
    "change",
    ["identity_arguments", "return_type", "language", "security_definer", "acl_is_default",
     "execute_acl", "definition_sha256", "owner_name", "owner_attribute", "owner_inherit",
     "owner_controllers", "owner_inherited_roles"],
)  # fmt: skip
def test_any_difference_from_the_function_approval_needs_attention(change: str) -> None:
    row, executors = details(), executor_rows(["postgres"])
    base = function_approval(row, ctx(), executors)
    owner = base.owner
    approved = {
        "identity_arguments": lambda: dataclasses.replace(base, identity_arguments="integer"),
        "return_type": lambda: dataclasses.replace(base, return_type="trigger"),
        "language": lambda: dataclasses.replace(base, language="sql"),
        "security_definer": lambda: dataclasses.replace(base, security_definer=True),
        "acl_is_default": lambda: dataclasses.replace(base, acl_is_default=True),
        "execute_acl": lambda: dataclasses.replace(base, execute_acl=(("postgres", True),)),
        "definition_sha256": lambda: dataclasses.replace(base, definition_sha256=SHA_B),
        "owner_name": lambda: _with_owner(base, name="supabase_admin"),
        "owner_attribute": lambda: _with_owner(
            base, attributes=dataclasses.replace(owner.attributes, superuser=True)
        ),
        "owner_inherit": lambda: _with_owner(base, inherit=False),
        "owner_controllers": lambda: _with_owner(base, controllers=()),
        "owner_inherited_roles": lambda: _with_owner(
            base, inherited_roles=("pg_read_server_files",)
        ),
    }[change]()
    finding = by_name(rls(approved=approved), f"{RLS}: approval")
    assert finding.status == "ATTENTION"
    expected_field = "owner" if change.startswith("owner") else change
    assert expected_field in finding.detail


@pytest.mark.parametrize(
    "edges",
    [
        [edge("postgres", "anon", inherit=False, set_=False, admin=True)],  # new ADMIN controller
        [edge("pg_read_server_files", "postgres")],  # owner inherits a new role
        [edge("supabase_admin", "postgres", inherit=False)],  # owner gains SET-only reach
    ],
)
def test_role_graph_changes_after_approval_invalidate_it(edges: list[dict[str, Any]]) -> None:
    row = details()
    approved = function_approval(row, ctx(), executor_rows(["postgres"]))
    findings = rls(
        context=ctx(edges), executors=executor_rows(["postgres"], edges), approved=approved
    )
    finding = by_name(findings, f"{RLS}: approval")
    assert finding.status == "ATTENTION"
    assert "owner" in finding.detail


def test_definer_effective_executors_are_bound() -> None:
    row = details(security_definer=True, function_config=SAFE_PATH)
    approved = function_approval(row, ctx(), executor_rows(["postgres"]))
    assert approved.effective_executors == ("postgres", "supabase_admin")
    edges = [edge("postgres", "hook_owner", inherit=False)]  # hook_owner can SET to the grantee
    context = ctx(edges)
    findings = rls([row], context=context, executors=executor_rows(["postgres"], edges),
                   approved=approved)  # fmt: skip
    assert "effective_executors" in by_name(findings, f"{RLS}: approval").detail


# ---------------------------------------------------------------- trigger approval (M2, R2)


def _approved_trigger(row: dict[str, Any] | None = None, **overrides: Any) -> ApprovedTrigger:
    function = function_approval(details(), ctx(), executor_rows(["postgres"]))
    return trigger_approval(row or trigger(), ctx(), function, **overrides)


def test_matching_trigger_and_function_approvals_are_ok() -> None:
    findings = events(approved=[_approved_trigger()])
    assert by_name(findings, TRIGGER_APPROVAL).status == "OK"
    assert by_name(findings, f"{FN}: approval").status == "OK"


def test_approval_tag_order_does_not_matter() -> None:
    row = trigger(tags=["GRANT", "CREATE TABLE"])
    approved = _approved_trigger(row, tags=("CREATE TABLE", "GRANT"))
    assert by_name(events([row], approved=[approved]), TRIGGER_APPROVAL).status == "OK"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"event": "ddl_command_start"}, "event"),
        ({"enabled": "A"}, "enabled"),
        ({"tags": None}, "tags"),
        ({"tags": ["CREATE TABLE", "GRANT"]}, "tags"),
        ({"trigger_owner": "postgres"}, "owner"),  # ownership transfer
        ({"function_name": "other"}, "function"),
    ],
)
def test_any_difference_from_the_trigger_approval_needs_attention(
    overrides: dict[str, Any], field: str
) -> None:
    findings = events([trigger(**overrides)], approved=[_approved_trigger()],
                      context=ctx(targets=TARGETS))  # fmt: skip
    finding = by_name(findings, TRIGGER_APPROVAL)
    assert finding.status == "ATTENTION"
    assert field in finding.detail


def test_new_control_over_the_trigger_owner_invalidates_the_approval() -> None:
    edges = [edge("supabase_admin", "postgres", inherit=False)]  # postgres can now SET ROLE
    findings = events(approved=[_approved_trigger()], context=ctx(edges),
                      executors=executor_rows(["postgres"], edges))  # fmt: skip
    finding = by_name(findings, TRIGGER_APPROVAL)
    assert finding.status == "ATTENTION" and "owner" in finding.detail


def test_trigger_owner_authority_unknown_makes_the_approval_unknown() -> None:
    broken = RoleContext(None, {}, "role snapshot not readable")
    findings = events(approved=[_approved_trigger()], context=broken)
    assert by_name(findings, "trigger ensure_rls: owner authority").status == "UNKNOWN"
    assert by_name(findings, TRIGGER_APPROVAL).status == "UNKNOWN"


def test_an_optional_approved_trigger_that_is_absent_is_info() -> None:
    findings = events([trigger(trigger_name="other")],
                      approved=[_approved_trigger(optional_if_absent=True)])  # fmt: skip
    assert by_name(findings, "trigger ensure_rls").status == "INFO"


def test_an_optional_approved_trigger_that_is_present_is_still_fully_checked() -> None:
    approved = _approved_trigger(optional_if_absent=True, event="ddl_command_start")
    findings = events(approved=[approved], context=ctx(targets=TARGETS))
    assert by_name(findings, TRIGGER_APPROVAL).status == "ATTENTION"


def test_rls_auto_enable_absent_is_info_only_when_every_approved_user_is_optional() -> None:
    function = function_approval(details(), ctx(), executor_rows(["postgres"]))
    for optional, status in ((True, "INFO"), (False, "ATTENTION")):
        trig = trigger_approval(trigger(), ctx(), function, optional_if_absent=optional)
        findings = evaluate_rls_auto_enable(
            [], [], [], None, server_version_num=PG17, roles=ctx(),
            validated=ValidatedPolicy((trig,), function, None, (), True),
        )  # fmt: skip
        assert by_name(findings, "public.rls_auto_enable").status == status


def test_unapproved_and_missing_triggers_need_attention() -> None:
    findings = events([trigger(trigger_name="surprise")], approved=[_approved_trigger()])
    assert by_name(findings, "trigger surprise: approval").status == "ATTENTION"
    assert by_name(findings, "trigger ensure_rls").detail == "approved but not found"


# ---------------------------------------------------------------- hook-role authority (R1, R2, R5)


def _roles(edges: Sequence[dict[str, Any]] = (), roles: Sequence[dict[str, Any]] = ROLES,
           targets: Sequence[str] = TARGETS) -> list[Finding]:  # fmt: skip
    return evaluate_hook_roles(evidence(edges, roles, targets), PG17, targets)[0]


def test_clean_role_graph_is_ok_and_notes_absent_nexoro_roles() -> None:
    findings = _roles()
    assert statuses(findings) <= {"OK", "INFO"}
    assert by_name(findings, "role snapshot").status == "OK"
    for name in ALL_NEXORO_ROLES:
        assert by_name(findings, f"untrusted role {name}").status == "INFO"


@pytest.mark.parametrize(
    ("member_edge", "kind"),
    [
        (edge("postgres", "anon", inherit=False), "SET"),
        (edge("postgres", "authenticated", set_=False), "privileges"),
        (edge("postgres", "service_role", inherit=False, set_=False, admin=True), "ADMIN"),
    ],
)
def test_untrusted_control_of_a_function_owner_needs_attention(
    member_edge: dict[str, Any], kind: str
) -> None:
    finding = by_name(_roles([member_edge]), "postgres: untrusted control")
    assert finding.status == "ATTENTION"
    assert kind in finding.detail


def test_untrusted_control_of_the_trigger_owner_needs_attention() -> None:
    finding = by_name(_roles([edge("supabase_admin", "anon", inherit=False)]),
                      "supabase_admin: untrusted control")  # fmt: skip
    assert finding.status == "ATTENTION"


def test_untrusted_control_through_a_chain_needs_attention() -> None:
    edges = [
        edge("hook_owner", "anon", inherit=False),
        edge("postgres", "hook_owner", inherit=False),
    ]
    assert by_name(_roles(edges), "postgres: untrusted control").status == "ATTENTION"


def test_membership_without_options_is_not_control() -> None:
    finding = by_name(_roles([edge("postgres", "anon", inherit=False, set_=False)]),
                      "postgres: untrusted control")  # fmt: skip
    assert finding.status == "OK"


def test_nexoro_roles_are_untrusted_once_they_exist() -> None:
    roles = [*ROLES, role("nexoro_app", canlogin=True)]
    finding = by_name(_roles([edge("postgres", "nexoro_app", inherit=False)], roles),
                      "postgres: untrusted control")  # fmt: skip
    assert finding.status == "ATTENTION" and "nexoro_app" in finding.detail


def test_untrusted_superuser_needs_attention() -> None:
    roles = [r if r["role_name"] != "anon" else role("anon", superuser=True) for r in ROLES]
    finding = by_name(_roles(roles=roles), "no untrusted role holds SUPERUSER directly")
    assert finding.status == "ATTENTION"


def test_untrusted_hook_owner_needs_attention() -> None:
    assert by_name(_roles(targets=("anon",)), "anon: hook owner").status == "ATTENTION"


def test_missing_supabase_api_role_is_unknown() -> None:
    roles = [r for r in ROLES if r["role_name"] != "authenticated"]
    finding = by_name(_roles(roles=roles), "untrusted role authenticated")
    assert finding.status == "UNKNOWN"


@pytest.mark.parametrize("field", ["roles", "edges", "database_owner", "capabilities"])
def test_unreadable_role_snapshot_is_unknown_and_poisons_the_context(field: str) -> None:
    refused = dataclasses.replace(evidence(), **{field: Unavailable("42501")})
    findings, context = evaluate_hook_roles(refused, PG17, TARGETS)
    assert statuses(findings) == {"UNKNOWN"}
    assert context.problem is not None
    assert by_name(rls(context=context), f"{RLS}: owner authority").status == "UNKNOWN"


def test_server_model_disagreement_is_unknown_never_resolved() -> None:
    """R5 condition 2 and R6 condition 3: cache drift or a semantics gap is UNKNOWN."""
    drifted = dataclasses.replace(
        evidence(), capabilities=capability_rows(ROLES, [edge("postgres", "anon")], TARGETS)
    )
    findings, context = evaluate_hook_roles(drifted, PG17, TARGETS)
    assert [(f.name, f.status) for f in findings] == [("role snapshot", "UNKNOWN")]
    assert "server and catalog model disagree on anon -> " in findings[0].detail
    assert context.problem is not None
    approved = function_approval(details(), ctx(), executor_rows(["postgres"]))
    assert by_name(rls(context=context, approved=approved), f"{RLS}: approval").status == "UNKNOWN"


def test_incomplete_capability_rows_are_unknown() -> None:
    partial = dataclasses.replace(evidence(), capabilities=evidence().capabilities[:-1])  # type: ignore[index]
    findings, _ = evaluate_hook_roles(partial, PG17, TARGETS)
    assert by_name(findings, "role snapshot").status == "UNKNOWN"


@pytest.mark.parametrize("version", [None, "garbage", "160004", "180000"])
def test_role_semantics_are_version_gated(version: object) -> None:
    findings, context = evaluate_hook_roles(evidence(), version, TARGETS)
    assert [(f.name, f.status) for f in findings] == [("role semantics", "UNKNOWN")]
    assert context.problem is not None


def test_missing_role_evidence_is_unknown() -> None:
    findings, context = evaluate_hook_roles(None, PG17, TARGETS)
    assert statuses(findings) == {"UNKNOWN"} and context.problem is not None


# ---------------------------------------------------------------- rls_auto_enable specifics


def test_body_references_are_reported_as_unrecorded_dependencies() -> None:
    name = f"{RLS}: body references (keyword scan; not recorded in pg_depend)"
    finding = by_name(rls(), name)
    assert "pg_event_trigger_ddl_commands()" in finding.detail
    assert "ROW LEVEL SECURITY" in finding.detail
    flags = {"mentions_rls": False, "reads_ddl_commands": False, "mentions_grant": False}
    assert by_name(rls([details(**flags)]), name).detail == "none of the scanned keywords"


def test_matching_fingerprint_claims_no_more_than_text_equality() -> None:
    limits = by_name(rls(), "assurance limits")
    assert limits.detail == FINGERPRINT_LIMITS
    for phrase in ("does not cover", "pg_depend", "search_path", "does not prove"):
        assert phrase in FINGERPRINT_LIMITS


def test_recorded_dependencies_are_listed_with_their_type() -> None:
    deps = [
        {"referenced_object": "schema public", "deptype": "n"},
        {"referenced_object": "language plpgsql", "deptype": "n"},
        {"referenced_object": "extension x", "deptype": "e"},
    ]
    found = [f for f in rls(deps=deps) if f.name.endswith(": pg_depend")]
    assert [f.detail for f in found] == [
        "schema public (normal)",
        "language plpgsql (normal)",
        "extension x (extension)",
    ]
    assert by_name(rls(deps=[]), f"{RLS}: pg_depend").detail == "no dependencies recorded"


@pytest.mark.parametrize(
    "deps",
    [
        Unavailable("42501"),
        [{"referenced_object": None, "deptype": "n"}],
        [{"referenced_object": "schema public", "deptype": None}],
    ],
)
def test_unreadable_dependencies_are_unknown(deps: Any) -> None:
    assert by_name(rls(deps=deps), f"{RLS}: pg_depend").status == "UNKNOWN"


def test_attachment_to_event_triggers() -> None:
    name = f"{RLS}: event triggers using it"
    assert by_name(rls(triggers=[trigger()]), name).detail == "ensure_rls"
    assert by_name(rls(triggers=[trigger(function_name="x")]), name).detail == "none"
    hidden = trigger(function_schema=None, function_name=None)
    assert by_name(rls(triggers=[hidden]), name).status == "UNKNOWN"
    assert by_name(rls(triggers=Unavailable("42501")), name).status == "UNKNOWN"


def test_definition_text_never_reaches_the_report() -> None:
    """L2, output side: an unexpected definition column is never printed."""
    marker = "BODY-MARKER-9f3c"
    row = {**details(), "definition": marker, "prosrc": marker}
    trigger_row = {**trigger(), "definition": marker}
    findings = events([trigger_row], function_rows=[row]) + rls([row], triggers=[trigger_row])
    assert all(marker not in f.detail and marker not in f.name for f in findings)


# ---------------------------------------------------------------- summary


def test_default_policy_always_blocks() -> None:
    summary = ddl_hooks_summary(events() + rls() + _roles())
    assert summary.section == DDL_HOOKS_SECTION
    assert summary.status == "ATTENTION"  # unpinned invoker search_path (M2) and unreviewed items
    assert summary.detail.startswith("BLOCKED")
    pinned = ddl_hooks_summary(events(pinned=PINNED) + rls(pinned=PINNED) + _roles())
    assert pinned.status == "UNKNOWN"  # still not reviewed


def _fully_reviewed() -> list[Finding]:
    row, executors = details(), executor_rows(["postgres"])
    function = function_approval(row, ctx(), executors)
    return (
        events(approved=[_approved_trigger()], facts=FACTS, pinned=PINNED)
        + rls(triggers=[trigger()], approved=function, pinned=PINNED)
        + _roles()
        + evaluate_approval_records(
            ValidatedPolicy((_approved_trigger(),), function, FACTS, (), True)
        )
    )


@pytest.mark.parametrize(
    ("validated", "status"),
    [
        (ValidatedPolicy((), None, None, (), False), "INFO"),
        (ValidatedPolicy((), None, None, ("DECISIONS.md not readable: every approval ignored",),
                         True), "UNKNOWN"),
        (ValidatedPolicy((), None, None, (), True), "OK"),
    ],
)  # fmt: skip
def test_approval_records_section(validated: ValidatedPolicy, status: str) -> None:
    findings = evaluate_approval_records(validated)
    assert {f.status for f in findings} == {status}
    assert {f.section for f in findings} == {APPROVAL_RECORDS_SECTION}


def test_invalid_records_block_an_otherwise_reviewed_summary() -> None:
    reviewed = [f for f in _fully_reviewed() if f.section != APPROVAL_RECORDS_SECTION]
    broken = evaluate_approval_records(
        ValidatedPolicy((), None, None, ("public.rls_auto_enable: record lacks owner",), True)
    )
    assert ddl_hooks_summary(reviewed + broken).status == "UNKNOWN"


def test_summary_is_ok_only_when_everything_was_reviewed_and_matches() -> None:
    findings = _fully_reviewed()
    assert statuses(findings) <= {"OK", "INFO"}, [
        f for f in findings if f.status not in ("OK", "INFO")
    ]
    assert ddl_hooks_summary(findings).status == "OK"


def test_summary_reports_attention_before_unknown() -> None:
    findings = events(
        approved=[_approved_trigger()], function_rows=[details(definition_sha256=SHA_B)]
    )
    findings += rls(rows=[]) + _roles()
    summary = ddl_hooks_summary(findings)
    assert summary.status == "ATTENTION"
    assert summary.detail.startswith("BLOCKED")


@pytest.mark.parametrize(
    "missing",
    [EVENT_TRIGGER_SECTION, RLS_AUTO_ENABLE_SECTION, HOOK_ROLES_SECTION, APPROVAL_RECORDS_SECTION],
)
def test_summary_needs_every_section(missing: str) -> None:
    kept = [f for f in _fully_reviewed() if f.section != missing]
    assert ddl_hooks_summary(kept).status == "UNKNOWN"
    assert ddl_hooks_summary([]).status == "UNKNOWN"


# ---------------------------------------------------------------- H1: escalation to superusers

ESCALATION = "untrusted escalation to superusers"


@pytest.mark.parametrize(
    ("edges", "expected", "absent"),
    [
        ([edge("supabase_admin", "anon", inherit=False)],
         "anon can SET ROLE to superuser supabase_admin (obtains SUPERUSER)", "never inherited"),
        ([edge("supabase_admin", "anon", set_=False)],
         "anon has the privileges of superuser role supabase_admin (its granted object privileges "
         "and ownership rights; the SUPERUSER attribute is never inherited)", "obtains SUPERUSER"),
        ([edge("hook_owner", "anon", inherit=False),
          edge("supabase_admin", "hook_owner", set_=False)],
         "anon has the privileges of superuser role supabase_admin", "obtains SUPERUSER"),
        ([edge("supabase_admin", "anon", inherit=False, set_=False, admin=True)],
         "anon can grant membership in superuser role supabase_admin (membership administration)",
         "obtains SUPERUSER"),
        ([edge("hook_owner", "anon", inherit=False, set_=False),
          edge("supabase_admin", "hook_owner", inherit=False, set_=False, admin=True)],
         "anon holds ADMIN on superuser role supabase_admin only through plain membership",
         "obtains SUPERUSER"),
    ],
)  # fmt: skip
def test_every_path_to_a_superuser_is_attention_and_says_what_it_gives(
    edges: list[dict[str, Any]], expected: str, absent: str
) -> None:
    finding = by_name(_roles(edges), ESCALATION)
    assert finding.status == "ATTENTION"
    assert expected in finding.detail
    assert absent not in finding.detail
    assert "SUPERUSER attribute is inherited" not in finding.detail


def test_no_escalation_without_a_path() -> None:
    assert by_name(_roles(), ESCALATION).status == "OK"
    member_only = [edge("supabase_admin", "anon", inherit=False, set_=False)]
    assert by_name(_roles(member_only), ESCALATION).status == "OK"


def test_set_to_a_superuser_controls_every_hook_owner() -> None:
    findings = _roles([edge("supabase_admin", "anon", inherit=False)])
    for owner in TARGETS:
        finding = by_name(findings, f"{owner}: untrusted control")
        assert finding.status == "ATTENTION"
        assert "via superuser supabase_admin" in finding.detail


def test_escalation_blocks_even_a_fully_approved_hook() -> None:
    escalated = [edge("supabase_admin", "anon", inherit=False)]
    findings = (
        events(approved=[_approved_trigger()], facts=FACTS)
        + rls(
            triggers=[trigger()],
            approved=function_approval(details(), ctx(), executor_rows(["postgres"])),
        )
        + _roles(escalated)
    )
    assert ddl_hooks_summary(findings).status == "ATTENTION"


def test_createrole_with_admin_is_labelled_takeover() -> None:
    roles = [r if r["role_name"] != "authenticated" else role("authenticated", createrole=True)
             for r in ROLES]  # fmt: skip
    edges = [edge("postgres", "authenticated", inherit=False, set_=False, admin=True)]
    finding = by_name(_roles(edges, roles), "postgres: untrusted control")
    assert finding.status == "ATTENTION"
    assert "authenticated (ADMIN+CREATEROLE (takeover))" in finding.detail


# ---------------------------------------------------------------- M2: invoker search_path

INVOKER_PATH = f"{RLS}: invoker search_path"


def test_pinned_search_path_matches_the_rendered_sql_and_precedes_the_first_ddl() -> None:
    pinned = policy.BOOTSTRAP_PINNED_SEARCH_PATH
    assert pinned == "pg_catalog, pg_temp"  # pg_temp listed once and last (M2 option B)
    config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7"})
    for statements in (render_bootstrap(config, RENDER_PLACEHOLDER_VERIFIER), render_teardown()):
        sql = [s.sql for s in statements]
        at = [i for i, text in enumerate(sql) if text.startswith("SET LOCAL search_path")]
        assert [sql[i] for i in at] == [f"SET LOCAL search_path = {pinned}"]  # exactly once
        # nothing but the transaction's own timeouts runs before it: no role is created or assumed
        # and no GRANT, REVOKE, CREATE, ALTER or DROP precedes it
        assert all(
            text.startswith(("SET LOCAL lock_timeout", "SET LOCAL statement_timeout"))
            for text in sql[: at[0]]
        )
        assert sql[at[0] + 1].split()[0] in {"CREATE", "SET"}  # the DDL starts right after it


def test_unpinned_invoker_without_its_own_search_path_needs_attention() -> None:
    finding = by_name(rls(), INVOKER_PATH)
    assert finding.status == "ATTENTION"
    assert "not pinned (M2)" in finding.detail


def test_pinned_safe_search_path_is_ok_for_an_invoker() -> None:
    assert by_name(rls(pinned=PINNED), INVOKER_PATH).status == "OK"


@pytest.mark.parametrize(("pinned", "status"),
                         [("public, pg_temp", "ATTENTION"), ('"$user", pg_catalog, pg_temp',
                                                             "ATTENTION")])  # fmt: skip
def test_unsafe_pinned_search_path_needs_attention(pinned: str, status: str) -> None:
    privileges = [schema("public", owner="pg_database_owner")]
    assert by_name(rls(pinned=pinned, privileges=privileges), INVOKER_PATH).status == status


def test_function_level_set_clause_overrides_the_session() -> None:
    safe = details(function_config=SAFE_PATH)
    assert by_name(rls([safe]), INVOKER_PATH).status == "OK"
    unsafe = details(function_config=["search_path=public, pg_temp"])
    privileges = [schema("public", owner="postgres", grantees=["postgres", "anon"])]
    finding = by_name(rls([unsafe], privileges=privileges, pinned=PINNED), INVOKER_PATH)
    assert finding.status == "ATTENTION" and "function SET clause" in finding.detail
    broken = details(function_config=['search_path="x'])
    assert by_name(rls([broken]), INVOKER_PATH).status == "UNKNOWN"


def test_definer_functions_keep_the_definer_rule_only() -> None:
    row = details(security_definer=True, function_config=SAFE_PATH)
    names = [f.name for f in rls([row])]
    assert INVOKER_PATH not in names
    assert f"{RLS}: SECURITY DEFINER search_path" in names


# ---------------------------------------------------------------- L2: trigger function identity

IDENTITY = "trigger ensure_rls: function identity"


def test_matching_trigger_function_identity_is_ok() -> None:
    assert by_name(events(), IDENTITY).status == "OK"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"owner": "supabase_admin"}, "owner"),
        ({"security_definer": True, "function_config": SAFE_PATH}, "security_definer"),
        ({"language": "sql"}, "language"),
        ({"definition_sha256": SHA_B}, "definition_sha256"),
        ({"identity_arguments": "integer"}, "identity_arguments"),
        ({"return_type": "trigger"}, "return_type"),
    ],
)
def test_trigger_function_identity_mismatch_is_unknown(
    overrides: dict[str, Any], field: str
) -> None:
    finding = by_name(events(function_rows=[details(**overrides)]), IDENTITY)
    assert finding.status == "UNKNOWN"
    assert field in finding.detail


def test_identity_is_not_judged_without_a_single_valid_function_row() -> None:
    for rows in ([], [details(), details()], Unavailable("42501"), [details(owner=None)]):
        assert IDENTITY not in [f.name for f in events(function_rows=rows)]


# ---------------------------------------------------------------- A1: N1, N2, N3


def test_superuser_untrusted_role_is_labelled_superuser_not_membership_only() -> None:
    """N1: a superuser administers every role; it is never 'ADMIN via membership only'."""
    roles = [r if r["role_name"] != "anon" else role("anon", superuser=True) for r in ROLES]
    finding = by_name(_roles(roles=roles), "postgres: untrusted control")
    assert finding.status == "ATTENTION"
    assert "anon (SUPERUSER: every capability, including administration of every role)" in (
        finding.detail
    )
    assert "membership only" not in finding.detail


def test_evaluators_never_read_the_raw_approval_constants() -> None:
    """N2: only approval_records reads the policy constants; evaluators take a ValidatedPolicy."""
    backend = Path(__file__).resolve().parents[1]
    for module in ("app/db/inspection_checks.py", "app/db/inspection.py"):
        text = (backend / module).read_text(encoding="utf-8")
        for name in ("APPROVED_EVENT_TRIGGERS", "APPROVED_RLS_AUTO_ENABLE",
                     "SUPABASE_EVENT_TRIGGER_FACTS"):  # fmt: skip
            assert name not in text, (module, name)


def test_evaluator_defaults_grant_nothing_even_if_the_policy_holds_approvals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N2: omitting ``validated`` means "nothing configured", never the raw policy constants."""
    approved = function_approval(details(), ctx(), executor_rows(["postgres"]))
    monkeypatch.setattr(policy, "APPROVED_RLS_AUTO_ENABLE", approved)
    monkeypatch.setattr(policy, "APPROVED_EVENT_TRIGGERS", (_approved_trigger(),))
    monkeypatch.setattr(policy, "SUPABASE_EVENT_TRIGGER_FACTS", FACTS)
    for parameter in ("validated",):
        for function in (evaluate_event_triggers, evaluate_rls_auto_enable):
            default = inspect.signature(function).parameters[parameter].default
            assert default == NOT_CONFIGURED and default.configured is False
    rls_findings = evaluate_rls_auto_enable(
        [details()], [], [], None, server_version_num=PG17,
        executors=executor_rows(["postgres"]), roles=ctx(),
    )  # fmt: skip
    assert by_name(rls_findings, f"{RLS}: approval").status == "UNKNOWN"
    trigger_findings = evaluate_event_triggers(
        [trigger()], PG17, None, {KEY: [details()]}, {KEY: executor_rows(["postgres"])}, ctx()
    )
    assert by_name(trigger_findings, TRIGGER_APPROVAL).status == "UNKNOWN"
    assert by_name(trigger_findings, "Supabase event-trigger semantics").status == "UNKNOWN"


def test_ddl_executing_roles_match_the_rendered_sql() -> None:
    """N3: postgres plus every role the bootstrap and teardown SET LOCAL ROLE to."""
    config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7"})
    roles = {"postgres"}
    for statements in (render_bootstrap(config, RENDER_PLACEHOLDER_VERIFIER), render_teardown()):
        roles |= {s.sql.split()[-1] for s in statements if s.sql.startswith("SET LOCAL ROLE ")}
    assert set(policy.DDL_EXECUTING_ROLES) == roles
    assert len(policy.DDL_EXECUTING_ROLES) == len(roles)
