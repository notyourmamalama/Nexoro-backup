"""Stage 1.2d security mutations: ``bg2_0001`` (the platform token counters; ``app/usage/platform_sql.py``)
and the catalog-wide golden test (``tests/test_pg_catalog_golden.py``).

Data only: see run.py and README.md. These run against a REAL local PostgreSQL 17 (the tests are
marked ``pgreal``), so ``NEXORO_IT_PG_BIN`` must be set; without it every selection is skipped and the
baseline fails as INFRASTRUCTURE rather than reading as a detection. Each mutation names the exact
tests meant to catch it. Every mutation keeps the migration valid SQL, so a CAUGHT verdict is an
assertion failure of the intended test, not a migration that refuses to apply.
"""

# ruff: noqa: E501

SQL = "app/usage/platform_sql.py"
P = "tests/test_pg_platform_counters.py::"
B = "tests/test_pg_budgets.py::"

DIRECT_WRITE = (
    P + "test_the_application_role_cannot_write_or_edit_platform_reservation_rows_directly"
)
NO_ACCESS = P + "test_the_application_role_has_no_access_to_the_counters_with_or_without_a_context"
CONTEXT = P + "test_every_counter_function_refuses_without_a_valid_signed_tenant_context"
OTHER_TENANT = P + "test_one_tenant_can_neither_settle_nor_see_the_hold_of_another"
BOUNDS = P + "test_out_of_range_arguments_are_refused_before_anything_moves"
CATALOG = P + "test_the_functions_are_owned_pinned_and_executable_only_by_the_intended_roles"
STORED_ROW = P + "test_the_counters_move_only_by_the_stored_row_never_by_a_caller_number"
RECOVERY = B + "test_expired_reservations_stop_counting_and_are_recovered_once"
PLATFORM_LIMIT = B + "test_concurrent_reservations_never_exceed_the_platform_limit_across_tenants"
BUDGET_CATALOG = B + "test_the_budget_tables_have_forced_rls_exact_grants_policies_and_indexes"
# the first run of this stage let these two survive: the tests named for them never reached a platform
# row in the state they act on. These two tests were written for exactly those cases.
OTHER_TENANT_RECOVERY = P + "test_one_tenant_cannot_recover_the_expired_holds_of_another"
OTHER_TENANT_LATE_COMMIT = (
    P + "test_one_tenant_cannot_book_a_late_commit_on_the_abandoned_hold_of_another"
)

LIMIT_CHECK = "pc.used_tokens + pc.reserved_tokens + p_tokens <= p_limit"

MUTATIONS: list[tuple[str, list[tuple[str, str, str]], str]] = [
    (
        "bg2 the application role may insert platform reservation rows",
        [
            (
                SQL,
                "{_POLICY_INSERT} ON {RESERVATIONS} WITH CHECK ({_TENANT_OF_CONTEXT} AND NOT platform)",
                "{_POLICY_INSERT} ON {RESERVATIONS} WITH CHECK ({_TENANT_OF_CONTEXT})",
            )
        ],
        DIRECT_WRITE,
    ),
    (
        "bg2 the application role may update platform reservation rows",
        [
            (
                SQL,
                "USING ({_TENANT_OF_CONTEXT} AND NOT platform) WITH CHECK ({_TENANT_OF_CONTEXT} AND NOT platform)",
                "USING ({_TENANT_OF_CONTEXT}) WITH CHECK ({_TENANT_OF_CONTEXT})",
            )
        ],
        DIRECT_WRITE,
    ),
    (
        "bg2 the application role keeps its privileges on the counters (revoke and guard removed)",
        [
            (
                SQL,
                "REVOKE ALL ON TABLE {COUNTERS} FROM {APP_ROLE}",
                "REVOKE ALL ON TABLE {COUNTERS} FROM {SEC_OWNER_ROLE}",
            ),
            (
                SQL,
                '_s("platform counters: no application access (asserted)", _NO_APP_ACCESS)',
                '_s("platform counters: no application access (asserted)", "SELECT 1")',
            ),
        ],
        NO_ACCESS,
    ),
    (
        "bg2 the wrappers accept a missing tenant context",
        [(SQL, "  IF v_tenant IS NULL THEN", "  IF false THEN")],
        CONTEXT,
    ),
    (
        "bg2 the impl functions are executable by the application role",
        [
            (
                SQL,
                "for s in _function_acl(name, signature, SEC_OWNER_ROLE, OWNER_ROLE, name)",
                "for s in _function_acl(name, signature, APP_ROLE, OWNER_ROLE, name)",
            )
        ],
        CATALOG,
    ),
    (
        "bg2 the functions are SECURITY INVOKER",
        [
            (
                SQL,
                "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp",
                "LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp",
            )
        ],
        CONTEXT + " " + CATALOG,
    ),
    (
        "bg2 the functions do not pin search_path",
        [(SQL, "SECURITY DEFINER SET search_path = pg_catalog, pg_temp", "SECURITY DEFINER")],
        CATALOG,
    ),
    (
        "bg2 settle never gives the hold back",
        [
            (
                SQL,
                "reserved_tokens = GREATEST(pc.reserved_tokens - v.tokens, 0),",
                "reserved_tokens = pc.reserved_tokens,",
            )
        ],
        STORED_ROW,
    ),
    (
        "bg2 recovery does not give the holds back",
        [(SQL, "IF v_tokens > 0 THEN", "IF false THEN")],
        RECOVERY,
    ),
    (
        "bg2 the platform limit is not enforced",
        [
            (SQL, LIMIT_CHECK, "pc.used_tokens + pc.reserved_tokens + p_tokens <= p_limit * 1000"),
            (SQL, LIMIT_CHECK, "pc.used_tokens + pc.reserved_tokens + p_tokens <= p_limit * 1000"),
        ],
        PLATFORM_LIMIT,
    ),
    (
        "bg2 the token lower bound is not enforced by the wrapper",
        [
            (
                SQL,
                "p_tokens NOT BETWEEN 1 AND {MAX_RESERVATION_TOKENS}",
                "p_tokens NOT BETWEEN -5 AND {MAX_RESERVATION_TOKENS}",
            )
        ],
        BOUNDS,
    ),
    (
        "bg2 the owner policy exposes every reservation row",
        [
            (
                SQL,
                "FOR SELECT TO {OWNER_ROLE} USING (platform)",
                "FOR SELECT TO {OWNER_ROLE} USING (true)",
            )
        ],
        BUDGET_CATALOG,
    ),
    (
        "bg2 settle is not scoped to the caller's tenant",
        [
            (
                SQL,
                "WHERE r.tenant_id = p_tenant AND r.idempotency_key = p_key AND r.status = 'reserved' AND r.platform",
                "WHERE r.idempotency_key = p_key AND r.status = 'reserved' AND r.platform",
            )
        ],
        OTHER_TENANT,
    ),
    (
        "bg2 late commit is not scoped to the caller's tenant",
        [
            (
                SQL,
                "WHERE r.tenant_id = p_tenant AND r.idempotency_key = p_key AND r.status = 'released'",
                "WHERE r.idempotency_key = p_key AND r.status = 'released'",
            )
        ],
        OTHER_TENANT_LATE_COMMIT,
    ),
    (
        "bg2 recovery is not scoped to the caller's tenant",
        # BOTH tenant filters go: removing only the inner one is an equivalent mutant (the outer UPDATE still
        # scopes by tenant; the difference is a lock, not an outcome), which the first run correctly kept alive
        [
            (
                SQL,
                "WHERE d.tenant_id = p_tenant AND d.status = 'reserved' AND d.platform",
                "WHERE d.status = 'reserved' AND d.platform",
            ),
            (
                SQL,
                "FROM due WHERE r.id = due.id AND r.tenant_id = p_tenant",
                "FROM due WHERE r.id = due.id",
            ),
        ],
        OTHER_TENANT_RECOVERY,
    ),
    (
        "catalog a table is created without FORCE ROW LEVEL SECURITY",
        [
            (
                "app/skills/sql.py",
                '_s(f"{table}: force RLS", f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"),',
                '_s(f"{table}: force RLS", "SELECT 1"),',
            )
        ],
        "tests/test_pg_catalog_golden.py",
    ),
    (
        "catalog an insert policy no longer checks the tenant",
        [
            (
                "app/skills/sql.py",
                '"INSERT": f"WITH CHECK ({_TENANT_OF_CONTEXT})",',
                '"INSERT": "WITH CHECK (true)",',
            )
        ],
        "tests/test_pg_catalog_golden.py",
    ),
    (
        "catalog an update policy loses its explicit WITH CHECK (only the golden snapshot sees it)",
        [
            (
                "app/skills/sql.py",
                '"UPDATE": f"USING ({_TENANT_OF_CONTEXT}) WITH CHECK ({_TENANT_OF_CONTEXT})",',
                '"UPDATE": f"USING ({_TENANT_OF_CONTEXT})",',
            )
        ],
        "tests/test_pg_catalog_golden.py::test_the_catalog_equals_the_reviewed_golden_snapshot",
    ),
    (
        "e2e delegation the Lead may name an agent outside its authorised roster",
        [
            (
                "app/execution/runner.py",
                "target = roster.get(str(request.agent_id))\n        if target is None:",
                'target = roster.get(str(request.agent_id)) or {"tier": "nano"}\n        if target is None:',
            )
        ],
        "tests/test_pg_delegation.py::test_unauthorised_delegations_are_refused_and_create_no_task",
    ),
    (
        "e2e delegation a child may be given tools its parent does not hold",
        [("app/execution/runner.py", "if not set(scope) <= set(task.tool_scope):", "if False:")],
        "tests/test_pg_delegation.py::test_unauthorised_delegations_are_refused_and_create_no_task",
    ),
    (
        "e2e delegation completion is claimed without a recorded plan",
        [
            (
                "app/execution/runner.py",
                'output["complete"] = bool(state.get("complete"))',
                'output["complete"] = True',
            )
        ],
        "tests/test_pg_delegation.py::test_a_lead_delegates_a_specialist_runs_it_on_another_worker_and_the_lead_consolidates_its_real_result[False]",
    ),
    (
        "e2e delegation a failed specialist is reported as complete",
        [
            (
                "app/execution/runner.py",
                'output["complete"] = bool(state.get("complete"))',
                'output["complete"] = True',
            )
        ],
        "tests/test_pg_delegation.py::test_completion_is_derived_from_the_real_execution_result_a_failed_specialist_is_never_reported_as_done",
    ),
]
