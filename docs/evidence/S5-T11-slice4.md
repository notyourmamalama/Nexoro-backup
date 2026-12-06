# S5-T11 slice 4 - end-to-end run and Studio control

Local only: throwaway PostgreSQL 17, scripted model, fake sign-in. No dev-database write, no provider call, no E2B, no commit. S5-T11 is NOT marked VERIFIED.

## Built
- `GET /api/v1/admin/execution` (staff only): `{stopped}`.
- Studio "Emergency controls" (`frontend/src/components/studio-emergency.tsx`): shows the global state; stop or resume all execution, one client, or one agent; the reason is required (1-500); the server checks everything again.
- `backend/tools/s5_t11_check.py`: HTTP run against a running throwaway stack. `tools/dev_stack_two.py --delay` makes scripted model calls slow enough to stop mid-task.
- `tests/test_pg_stop_e2e.py`: one real-PostgreSQL test of the whole sequence.

## Evidence
1. HTTP run on a throwaway stack (API, worker, fake sign-in): 17 of 17 checks passed, 0 failed. Non-staff refused (403), missing reason refused (422), staff global stop (204), state reads stopped, running task ends `failed`/`execution_stopped`, a new task stays queued while stopped, resume lets the waiting task finish, the stopped task is not retried, agent stop of one agent leaves another agent's task finishing, resume of that agent completes its task.
2. Real-PostgreSQL e2e test: stop mid-task, claims refused everywhere, inbound held, task stops at a boundary, resume, held events routed, precedence all execution > client > agent.
3. Frontend: studio unit tests, typecheck, eslint, prettier clean. Production build with the new component succeeded.

## Not done
- Browser pass of the Studio screen: the built-in browser was not allowed to open `localhost:3000` (no access granted), so the screen was built and served (HTTP 200 on /login) but not clicked through.
- Tenant-level stop is not in the HTTP script (the dispatcher backs off 300 s for suspended tenants); it is covered by the PG tests and e2e test.
- An in-flight provider call is not interrupted. Planner agent hold keeps its 120 s lease. No client-visible stopped state.
- `ad2_0001`, `ad3_0001`, `ad4_0001` not applied to the dev database. Nothing committed.

## Closeout (2026-12-06)
- Full backend suite on the final code: 6275 passed, 13 failed, 72 skipped (49 min 55 s). Rerun of the failed files after one fix: 12 failed.
- One confirmed T11 regression, fixed: `test_pg_draft_reconcile.py::test_without_dl2_...` runs an old schema (`dl1_0001`) and the agent row now reads `staff_stopped` (`ad3_0001`); the test now adds that column. 5 of 5 pass.
- Not T11 (12): two fail on the unmodified HEAD too (`test_live_events` timeline, `test_usage_budgets_repo` head revision). Ten pass at HEAD only because they depend on other uncommitted work: Gmail profile call at connect (5 in `test_task_scope`), `revoke_connection` signature (`test_pg_agentmail`), Slack test fixtures (`test_secret_hygiene`), `ad1` budget policy (`test_pg_budgets`), `connection_events_channel_move` trigger (`test_inspection_event_triggers`). None touches stop, agent_stopped or execution_stopped.
- Studio browser verification: DONE after access was granted (throwaway stack, production build). `staff@example.test`: Emergency controls showed "Execution is running."; Stop with a blank reason sent nothing (the field is required); Stop with a reason showed "All execution is STOPPED." and "Stopped. The reason is in the audit log."; Resume with a reason showed "Execution is running." and "Resumed. ...". Client account `a@example.test` opening `/studio` saw only "This area is for Nexoro staff." (403), no controls. The One client and One agent scopes were checked in a later run (below).
- Cleanup (after the browser run too): no PostgreSQL, frontend or backend process left; 14 temp folders from today's runs removed (21 pre-existing remain); `C:\Nexoro-tools\t07-state` kept; baseline worktree removed.

## Tenant and agent scopes (2026-12-06, fresh throwaway stack)
- Arrangement: no application change. The dispatcher's 300 s rest for a suspended workspace is set by the existing `NEXORO_WORKER_BACKOFF_SECONDS` (minimum 1); `tools/dev_stack.py` now forwards that one variable to its worker (dev tool only), and the stack was started with it set to 1. Production default is untouched.
- `tools/s5_t11_scopes.py`: 15 of 15 checks passed, 0 failed. Agent scope: running task ends `failed` / `agent_stopped`; another agent in the same workspace keeps working; a new task of the stopped agent waits; after the resume it completes and the stopped task stays failed (not retried). Client scope: running task ends `failed` / `tenant_suspended`; the OTHER workspace's task completes during the stop; after the resume new work in the workspace completes and the stopped task stays failed (not retried).
- Browser (staff, built-in browser): "One client" Stop and Resume and "One agent" Stop and Resume each showed "Stopped. / Resumed. The reason is in the audit log." For both, a task running at the click ended `failed` / `tenant_suspended` and `failed` / `agent_stopped`, and was still failed 8 s after the resume.
- Audit (read from the throwaway database): one row per change with the supplied reason, scope (`set_tenant_status` with `tenant_id`, or `set_agent_stop` with `agent_id` and `tenant_id`), from and to, and `tasks_stopped` (1 on stop, 0 on resume), e.g. "browser check: stop one client | suspended | 1".
- New-claim refusal for a suspended client is covered by the slice 1 PostgreSQL tests (and a suspended workspace's API answers 404); it was not separately watched on the stack.
- Cleanup: no PostgreSQL or Python process, ports 3000, 8000, 8001 free, 21 pre-existing temp folders remain, `t07-state` kept.
