"""Stage 1.2c security mutations (T9 hook gate, unfilled-record validation, definition fingerprint).

Data only: see run.py and README.md. Each mutation names the exact tests meant to catch it, so a
CAUGHT verdict means the intended test failed on an assertion, not that something else broke.
"""

# ruff: noqa: E501

GATE_ORDER = (
    "tests/test_hook_gate.py::test_the_transaction_runner_orders_precheck_then_gate_then_statements"
)
GATE_STRUCTURE = "tests/test_gate_structure.py::test_the_runner_checks_the_gate_before_it_executes_inside_the_transaction"
GATE_ROLLBACK = "tests/test_gate_structure.py::test_a_gate_failure_rolls_back_and_runs_no_statement"
GATE_REFUSES = (
    "tests/test_hook_gate.py::test_bootstrap_apply_is_refused_by_the_gate_before_any_statement "
    "tests/test_hook_gate.py::test_bootstrap_teardown_is_refused_by_the_gate_before_any_statement "
    "tests/test_hook_gate.py::test_migration_apply_and_rollback_are_refused_by_the_gate"
)
GATE_SUMMARY = "tests/test_hook_gate.py::test_only_an_ok_summary_passes"
GATE_SUMMARY_COUNT = "tests/test_hook_gate.py::test_ok_summary_passes_and_a_missing_summary_refuses"
ALEMBIC_REFUSES = (
    "tests/test_gate_structure.py::test_alembic_runs_no_migration_when_the_gate_refuses"
)
SHA_EXPRESSION = (
    "tests/test_inspection_sql.py::test_the_server_hash_expression_is_the_one_canonical_form"
)
SHA_ALLOWLIST = (
    "tests/test_inspection_sql.py::test_allow_listed_functions_are_qualified_and_side_effect_free"
)

RUNNER = "app/db/bootstrap.py"
GATE = "app/db/hook_gate.py"
RECORDS = "app/db/approval_records.py"
SQL = "app/db/inspection_sql.py"
HASH_TAIL = "    f\"{_FUNCTION_DEFINITION}, 'UTF8')), 'hex')\"\n"

MUTATIONS: list[tuple[str, list[tuple[str, str, str]], str]] = [
    (
        "T9 gate call removed from the transaction runner",
        [
            (
                RUNNER,
                "            refusal = hook_gate_refusal(conn, env)\n",
                "            refusal = None\n",
            )
        ],
        f"{GATE_ORDER} {GATE_STRUCTURE}",
    ),
    (
        "T9 gate moved after statement execution",
        [
            (
                RUNNER,
                "            refusal = hook_gate_refusal(conn, env)\n"
                "            if refusal is not None:\n"
                "                raise BootstrapError(refusal)\n"
                "            execute_statements(conn, statements)\n",
                "            execute_statements(conn, statements)\n"
                "            refusal = hook_gate_refusal(conn, env)\n"
                "            if refusal is not None:\n"
                "                raise BootstrapError(refusal)\n",
            )
        ],
        f"{GATE_ORDER} {GATE_STRUCTURE} {GATE_ROLLBACK}",
    ),
    (
        "T9 gate refusal ignored",
        [
            (
                RUNNER,
                "            if refusal is not None:\n                raise BootstrapError(refusal)\n",
                "            if False:\n                raise BootstrapError(refusal)\n",
            )
        ],
        f"{GATE_REFUSES} {GATE_ROLLBACK}",
    ),
    (
        "T9 gate call removed from the Alembic online path",
        [
            (
                "alembic/env.py",
                "            refusal = hook_gate_refusal(connection)\n",
                "            refusal = None\n",
            )
        ],
        ALEMBIC_REFUSES,
    ),
    (
        "T9 gate passes a summary that is not OK",
        [(GATE, '    if summary[0].status != "OK":', '    if summary[0].status == "UNKNOWN":')],
        GATE_SUMMARY,
    ),
    (
        "T9 gate passes when the summary is not unique",
        [(GATE, "    if len(summary) != 1:", "    if len(summary) < 1:")],
        GATE_SUMMARY_COUNT,
    ),
    (
        "unfilled detector never detects",
        [
            (
                RECORDS,
                '    return value.strip().startswith(UNFILLED_MARKER) or "unfilled" in value.lower()\n',
                "    return False\n",
            )
        ],
        "tests/test_unfilled_validation.py",
    ),
    (
        "unfilled reviewer or approver accepted",
        [
            (
                RECORDS,
                "    if is_unfilled(record.reviewed_by) or is_unfilled(record.approved_by):",
                "    if False:",
            )
        ],
        "tests/test_unfilled_validation.py::test_a_placeholder_reviewer_or_approver_alone_blocks",
    ),
    (
        "unfilled free-text statement accepted",
        [(RECORDS, "                elif is_unfilled(found[key]):", "                elif False:")],
        "tests/test_unfilled_validation.py::test_a_placeholder_statement_alone_blocks",
    ),
    (
        "unfilled disposition rationale accepted",
        [(RECORDS, "    if is_unfilled(rationale):", "    if False:")],
        "tests/test_unfilled_validation.py::test_a_placeholder_rationale_alone_blocks",
    ),
    (
        "fingerprint input encoding changed to LATIN1",
        [(SQL, HASH_TAIL, "    f\"{_FUNCTION_DEFINITION}, 'LATIN1')), 'hex')\"\n")],
        SHA_EXPRESSION,
    ),
    (
        "fingerprint output encoding changed to base64",
        [(SQL, HASH_TAIL, "    f\"{_FUNCTION_DEFINITION}, 'UTF8')), 'base64')\"\n")],
        SHA_EXPRESSION,
    ),
    (
        "fingerprint hashes lower-cased text",
        [(SQL, HASH_TAIL, "    f\"pg_catalog.lower({_FUNCTION_DEFINITION}), 'UTF8')), 'hex')\"\n")],
        SHA_EXPRESSION,
    ),
    (
        "fingerprint algorithm changed to md5 [fail-closed import]",
        [
            (
                SQL,
                '    "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to("\n',
                '    "pg_catalog.encode(pg_catalog.md5(pg_catalog.convert_to("\n',
            )
        ],
        SHA_ALLOWLIST,
    ),
    (
        "tls-capability logs in a second time after a successful channel-binding login",
        [
            (
                "app/db/inspection.py",
                '    if binding_result.detail.startswith("yes"):',
                "    if False:",
            )
        ],
        "tests/test_inspection.py::test_tls_capability_is_still_one_login_when_channel_binding_is_supported",
    ),
    (
        "capability probe accepts a connection without TLS",
        [("app/db/inspection.py", "        if not over_tls:\n", "        if False:\n")],
        "tests/test_inspection.py::test_a_capability_connection_without_tls_is_flagged",
    ),
    (
        "read-only helper no longer switches the transaction to READ ONLY",
        [
            (
                "app/db/engine.py",
                '            conn.exec_driver_sql("SET TRANSACTION READ ONLY")\n',
                '            conn.exec_driver_sql("SELECT 1")\n',
            )
        ],
        "tests/test_engine_connection_budget.py::test_the_migration_engine_check_costs_exactly_one_login "
        "tests/test_engine_connection_budget.py::test_the_pooled_engine_fresh_and_pre_pinged_checks_share_one_login",
    ),
    (
        "signing keys: role not reset before the hook gate",
        [
            (
                "app/db/context_keys.py",
                '        conn.exec_driver_sql("RESET ROLE")  # the hook gate and the statements start as postgres\n',
                "",
            )
        ],
        "tests/test_context_keys.py::test_role_switches_are_paired_and_the_gate_runs_as_the_bootstrap_role",
    ),
    (
        "signing keys: table lock removed",
        [("app/db/context_keys.py", "        conn.exec_driver_sql(LOCK_KEYS)\n", "")],
        "tests/test_context_keys.py::test_the_table_is_locked_and_a_checked_row_is_locked",
    ),
    (
        "signing keys: row lock removed",
        [("app/db/context_keys.py", 'WHERE kid = %s FOR UPDATE"', 'WHERE kid = %s"')],
        "tests/test_context_keys.py::test_the_table_is_locked_and_a_checked_row_is_locked",
    ),
    (
        "signing keys: a non-active key can be retired",
        [("app/db/context_keys.py", '        if status != "active":', "        if False:")],
        "tests/test_context_keys.py::test_every_unsafe_state_is_refused_before_any_write",
    ),
    (
        "signing keys: a non-retiring key can be revoked",
        [("app/db/context_keys.py", '    if status != "retiring":', "    if False:")],
        "tests/test_context_keys.py::test_every_unsafe_state_is_refused_before_any_write",
    ),
    (
        "signing keys: the only active key can be retired",
        [
            (
                "app/db/context_keys.py",
                "        if _count(conn, COUNT_OTHER_ACTIVE, kid) < 1:",
                "        if False:",
            )
        ],
        "tests/test_context_keys.py::test_every_unsafe_state_is_refused_before_any_write",
    ),
    (
        "signing keys: a secret already stored can be loaded again",
        [
            (
                "app/db/context_keys.py",
                "        if _count(conn, COUNT_SECRET, secret_hex) != 0:",
                "        if False:",
            )
        ],
        "tests/test_context_keys.py::test_every_unsafe_state_is_refused_before_any_write",
    ),
    (
        "signing keys: no limit on live keys",
        [
            (
                "app/db/context_keys.py",
                "        if _count(conn, COUNT_LIVE) >= MAX_LIVE_KEYS:",
                "        if False:",
            )
        ],
        "tests/test_context_keys.py::test_every_unsafe_state_is_refused_before_any_write",
    ),
    (
        "signing keys: --env accepts dev",
        [
            (
                "app/db/context_keys.py",
                "choices=ENV_CHOICES, required=True)  # explicit",
                'choices=(*ENV_CHOICES, "dev"), required=True)  # explicit',
            )
        ],
        "tests/test_context_keys.py::test_authorization_is_test_only_and_precedes_any_engine",
    ),
    (
        "canary: connection not pinned to one address (a second login is possible)",
        [
            (
                "app/db/canary.py",
                "        settings, bdir, for_migrations=True, hostaddr=address\n",
                "        settings, bdir, for_migrations=True\n",
            )
        ],
        "tests/test_canary.py::test_the_connection_is_pinned_to_one_address_and_uses_no_pool",
    ),
    (
        "runner drops the nested step and SQLSTATE from the failure message",
        [
            (
                "app/db/bootstrap.py",
                '        cause = f"; nested {inner}" if inner else ""\n',
                '        cause = ""\n',
            )
        ],
        "tests/test_canary.py::test_the_error_the_operator_sees_carries_the_nested_step",
    ),
    (
        "bootstrap: real engine not pinned to one address (a second login is possible)",
        [
            (
                "app/db/bootstrap.py",
                '        kwargs["hostaddr"] = pinned_address(settings, resolve)\n',
                "        pass\n",
            )
        ],
        "tests/test_bootstrap_tool.py::test_the_real_engine_is_pinned_to_one_resolved_address",
    ),
    (
        "policy generator: reviewer may equal approver",
        [
            (
                "app/db/hook_policy_gen.py",
                "    if not problems and gov.reviewed_by.lower() == gov.approved_by.lower():",
                "    if False:",
            )
        ],
        "tests/test_hook_policy_gen.py::test_missing_or_placeholder_identities_are_refused",
    ),
    (
        "policy generator: placeholder statements and names accepted",
        [
            (
                "app/db/hook_policy_gen.py",
                "    if is_unfilled(value) or value.strip().lower() in _UNINFORMATIVE:",
                "    if False:",
            )
        ],
        "tests/test_hook_policy_gen.py::test_missing_or_unwritten_statements_are_refused",
    ),
    (
        "policy generator: definitions hash comparison skipped",
        [
            (
                "app/db/hook_policy_gen.py",
                "        verify_definitions(definitions, stage_a, stage_b, expected, optional)\n",
                "",
            )
        ],
        "tests/test_hook_policy_gen.py::test_the_hash_comparison_is_mandatory_and_mismatched_definitions_are_refused",
    ),
]
