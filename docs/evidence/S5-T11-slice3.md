# S5-T11 slice 3 — global stop and inbound gate

Local only: offline tests plus real PostgreSQL 17 throwaway clusters. No dev-database write, no provider call, no E2B, no commit. S5-T11 is NOT verified: no end-to-end run on the running stack, no Studio control.

## Design
- State: one-row table `nexoro.platform_controls` (`ad4_0001`), no access for the application role; forced RLS with policies for the staff function's role only.
- `nexoro_admin.set_execution_stop(stopped, reason)`: same checklist as slices 1 and 2 (signed claim purpose `platform_set_execution_stop`, exact direction and reason, one-use nonce, active platform admin from `users`, non-blank reason up to 500, one audit row in the same transaction). The signed context names the NIL workspace; a context naming a real workspace is refused.
- `nexoro_admin.execution_stopped()`: readable from any workspace's context (the workers' question).
- Decision recorded: this function does NOT end tasks itself. Ending every workspace's tasks in one transaction would need a staff policy over all tenants' tasks, widening the function role's reach. Every workspace's own context still works during a global stop, so each task's worker writes the outcome through the ordinary fenced write, and a task with no live worker is settled by lease expiry.
- Outcome code `execution_stopped`: distinct from `lease_expired`, `tenant_suspended`, `agent_stopped`. Final, never retried.
- Order: all execution, then tenant, then agent (`TaskService.stop_reason`).

## Where it is enforced
| Place | Behaviour while all execution is stopped |
| --- | --- |
| `_CLAIM` and `claim_next` | no claim in any workspace (SQL filter and a clean pre-check) |
| `_RENEW` and `renew_lease` | no lease is extended |
| `_EXPIRE` (lapsed lease) | task ends `failed` / `execution_stopped`, never `retrying`; event carries the same code |
| `TaskService.claim` | settles lapsed leases first (final), then returns None |
| Runner | `run_once` returns idle; checks before each step, tool attempt and model turn; `_stopped_report` writes the final `execution_stopped` failure for the task it holds (also on lost-claim and infrastructure paths) |
| Inbound gate | `InboundRouter.process` and `sweep`, `DraftPlanner.sweep` and `resolve`, and the `InboundWorker` tenant pass hold events: nothing leased, routed, drafted, pulled or sent; no attempt used; the event stays stored and is routed after the resume. Webhook intake still stores events. |
| Inbound, agent stop | an event for a staff-stopped agent's channel is held, not skipped (other agents' channels still route) |

## Evidence
1. Migration and authorization: `tests/test_pg_global_stop.py` (admin-only, claim mismatches, forged and reused claims, app role denied on the table); golden snapshot regenerated and passing; migration and alembic pins updated (`ad4_0001` head).
2. Claims refused in every workspace, resume restores: PG test (service and repository level). Red check: removing the SQL filter and the pre-check made it fail; restored.
3. Running task stops at a boundary: PG real-runner test (step 2 never starts, `stopped`/`execution_stopped`, stopped task not retried after the resume) and offline test.
4. Distinct outcome and no blind retry: lapsed lease while stopped ends `failed`/`execution_stopped` with matching event; the same lapse without the stop is still `retrying`/`lease_expired`.
5. Audit: one row per change with from, to, reason and the staff user.
6. Inbound gate: offline `tests/test_inbound_gate.py` (all three reasons, no attempt used, routed after the resume, worker not rested), `tests/test_draft_planner.py` (planner hold).
7. API: `POST /api/v1/admin/execution/stop` (204, staff only): 401/403 for non-staff, 422 for a missing reason.

## Limits
- A model or provider call already in flight is not interrupted; an external request already sent is not recalled.
- A lease that lapsed while the stop was on stays final (`execution_stopped`) even if it is settled after the resume (`stopped_at`/`resumed_at` and `nexoro_admin.lease_stopped`, added after the first slice-3 run). A lapse before the stop or after the resume is an ordinary retry.
- A planner event held for a stopped agent keeps its 120 s lease until it lapses (the router releases its holds at once).
- Studio screen and read endpoint: built in slice 4. Not built: client-visible stopped state.
- `ad4_0001` is not applied to the dev database. Nothing committed.
