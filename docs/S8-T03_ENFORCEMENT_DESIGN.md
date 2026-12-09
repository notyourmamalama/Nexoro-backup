# S8-T03 — Entitlement enforcement: design note (approved 2026-12-09)

**Status: design APPROVED 2026-12-09 (D1-D5 as recommended); built offline. The concurrency column went into pl1_0001 (amended) instead of a separate pl2_0001 because pl1 is applied nowhere but throwaway databases.**
Criterion: "Limits and features follow the plan and are enforced by the API and workers." Verification: exceed a limit.
Depends on S5-T09 (limits set by staff) and S8-T01 (plans copy their limits into the entitlements): both built.

## What is enforced today (read from the code)
| Limit or feature | Where | Enforced by |
|---|---|---|
| `max_agents` | `app/agents/postgres.py` (agent create), with a per-client lock | API |
| `mailboxes_enabled` | `app/comms/service.py`: `provision`, `adopt`, `adopt_identity` | API, before a provider is paid |
| `max_desktops` | `DesktopManager.ensure` reads it | nothing calls the manager yet (no worker wiring) |
| workspace `status` (suspended) | tasks refused, running tasks ended (`ad2_0001`, `pl1_0001`) | API and database |
| token budget | `token_budgets` (separate from plans) | worker |

## The gaps against the criterion
1. **Workers enforce nothing from the plan.** A client whose plan turns mailboxes OFF keeps every mailbox it already has:
   the worker still sends and handles inbound mail. A plan downgrade also leaves extra agents running (`max_agents` is
   checked only when one is CREATED).
2. **No plan limit on work volume.** Nothing caps concurrent running tasks or tasks per period per client.
3. **Plans do not set the token budget**, so the commercial limit and the token limit are two unrelated knobs.
4. **`max_desktops` is not enforced end to end** until the worker uses the desktop manager (S7-T01 wiring).

## Proposal (smallest set that meets the criterion)
1. **One reader, used by API and worker.** `app.entitlements` already reads a client's row inside a transaction. Add
   `current(c, tenant) -> Entitlements` (mailboxes, max_agents, max_desktops, plus the new limits below) so the worker
   does not copy the SQL.
2. **Worker: mailbox feature.** Before sending a message or handling inbound mail, the worker checks
   `mailboxes_enabled`; if off the proposal is blocked with the fixed code `mailboxes_not_enabled` (same words as the API)
   and recorded. Existing mailboxes and history are kept, not deleted.
3. **Downgrade over the agent limit.** Not auto-deleted. Over-limit agents beyond the allowed number (oldest kept) are
   treated as not runnable: tasks for them fail with `agent_limit_reached` instead of running. The client can disable
   or remove agents to get back under the limit. Staff see it in monitoring.
4. **One new limit: `max_concurrent_tasks`** (null = none), a plan field copied into the entitlements like the others
   (migration `pl2_0001`: one column on `plans`, `tenant_entitlements` and the staff functions). The worker's claim
   refuses to start another task for a client at its limit; the task stays queued (not failed).
5. **Token budget from the plan: NOT in this task.** It stays a separate staff setting; folding it into plans is a
   billing-model decision for S8-T02.
6. **Desktops:** the worker wiring that calls `DesktopManager` is part of S7-T01's live work; this task only adds the
   check there is a test for (a client at `max_desktops` is refused and the task waits).

## Decisions I need from you
| # | Question | Recommendation |
|---|---|---|
| D1 | Over-limit agents after a downgrade stop running but are not deleted. | Yes. Deleting a client's agents is irreversible. |
| D2 | Blocked mail after turning mailboxes off keeps existing mailboxes and history. | Yes. |
| D3 | Add `max_concurrent_tasks` now (one migration, `pl2_0001`). | Yes. Without it a plan has no work-volume limit. |
| D4 | A task at the concurrency limit waits (queued) rather than fails. | Wait. |
| D5 | Leave the token budget separate from plans for now. | Yes. |

## Tests planned
Real PostgreSQL and the worker path: mailboxes off blocks an existing mailbox's send with the fixed code and no provider
call; a downgrade to 2 agents leaves the 3rd not runnable and the other two running; a client at 1 concurrent task
starts its second only after the first ends, and one client's limit never delays another's; a plan change is
reflected on the next claim without restarting a worker; the API and the worker report the same codes.

## Not shown by offline work
A hosted worker applying a real plan change; a real provider send being blocked; load behaviour of the claim check.
