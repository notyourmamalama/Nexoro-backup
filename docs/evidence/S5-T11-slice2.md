# S5-T11 slice 2 — agent-level emergency stop

Local only: offline tests plus real PostgreSQL 17 throwaway clusters. No dev-database write, no provider call, no E2B, no commit. S5-T11 is NOT verified: global stop and the inbound-worker gate are not built.

## Design (reuses slice 1)
- State: `nexoro.agents.staff_stopped` (migration `ad3_0001`, default false). It is separate from the client's own `enabled` switch, so a resume never undoes the client's choice and the client can never lift a staff stop (the application role holds no INSERT or UPDATE on the column; the golden snapshot shows only `nexoro_admin_definer` may change it).
- `nexoro_admin.set_agent_stop(tenant, agent, stopped, reason)`: same checklist as slice 1 (signed `admin` claim, purpose `platform_set_agent_stop`, exact tenant/agent/direction/reason, one-use nonce, active platform admin read from `users`, non-blank reason up to 500, one audit row in the same transaction). The agent must belong to the signed tenant.
- Stopping ends THAT agent's `running` tasks in the same transaction as `failed` / `agent_stopped` (steps cancelled, one `task.failed` event each, staff user as actor). Queued and retrying tasks are untouched and run again after the resume. Other agents are never touched.
- Unlike a suspended tenant, an agent stop leaves the tenant context working, so workers read the flag themselves.

## Checks extended (where the stop is enforced)
| Place | Check |
| --- | --- |
| `_CLAIM` (`app/tasks/postgres.py`) | `agent_id NOT IN (SELECT a.id FROM nexoro.agents AS a WHERE a.staff_stopped)` |
| `_RENEW` | same filter, so a stopped agent's lease is never extended |
| In-memory repository | `claim_next` and `renew_lease` honour `stopped_agents`; `stop_agent` stands in for the SQL function |
| Runner `_halt_if_stopped` | before each step, each tool attempt and each model turn: tenant first, then agent (`_stop_code`) |
| Runner lost-claim and infrastructure handlers | report `stopped` with the agent or tenant code instead of `lost_claim` |
| Executor `_denial` | `agent_stopped` is checked before the client's `agent_disabled` and is in the "definitely not sent" set |
| Tenant precedence | `_stop_code` and the claim path ask the tenant first; a suspended tenant's context is refused before any agent is read |

## Evidence
1. Agent A stops, Agent B in the same tenant continues: `test_a_stopped_agent_is_refused_claims_while_another_agent_in_the_tenant_continues`, `test_a_stop_ends_only_that_agents_running_tasks_as_agent_stopped` (B's running task and lease untouched), real-runner test (B completes after A is stopped).
2. New claims refused: PG claim test and offline `test_a_stopped_agents_task_is_not_claimed_and_a_resume_allows_it`. Red check: removing the `_CLAIM` filter made the claim and precedence tests fail (2 failed), then restored.
3. Running task stops at a safe boundary: real-runner PG test (step 2 never starts, report `stopped`/`agent_stopped`) and offline test (the call in flight is not recalled; no second call).
4. Tenant precedence: `test_the_tenant_stop_keeps_precedence_and_a_tenant_resume_does_not_clear_an_agent_stop` (PG) and offline `test_the_tenant_stop_wins_when_both_apply` (outcome `tenant_suspended`).
5. Resume restores A: PG claim test (same task is claimed after the resume); stopped tasks stay `failed` and are not retried by themselves.
6. Non-staff and forged/reused claims: non-admin, inactive, unknown user, workspace owner, forged key, wrong secret, wrong agent/direction/tenant/purpose/version, missing nonce, non-boolean `stopped`, reused nonce (23505), blank/oversize reason (22023), unknown or foreign agent (22023); the application role cannot update `staff_stopped`. API: 401/403 for non-staff, 422 for a missing reason (`tests/test_admin_tenants_api.py`).
7. Audit: one row per change with tenant, agent, from, to, reason and `tasks_stopped` (`test_staff_stop_and_resume_with_a_reason_and_one_audit_row_each`).
8. Distinct outcome: `agent_stopped` differs from `lease_expired` and `tenant_suspended`; an in-flight external call is never retried by the stop path.

Route: `POST /api/v1/admin/tenants/{tenant_id}/agents/{agent_id}/stop` (204, staff only). `staff_stopped` is not exposed in the client agent API.

## Limits
- A model or provider call already in flight is not interrupted; the stop takes effect at the next boundary. An external request already sent is not recalled.
- Stopped tasks are final (`failed`); a person re-runs them. A task awaiting approval for a stopped agent stays queued after approval until the agent is resumed.
- Not built: global stop, inbound-worker gate (inbound messages can still reach a stopped agent's conversation path), Studio screen, client-visible stopped state.
- `ad3_0001` is not applied to the dev database. Nothing committed.
