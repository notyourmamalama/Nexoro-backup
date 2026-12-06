# S4-T17: the computer session survives the approval pause (offline, 2026-12-05)

**Offline only.** Scripted model and scripted environment. The scripted environment keeps only a frame counter, so
this shows that the same environment instance is reused, not that real browser or desktop state survives. No E2B,
model call, migration or external action.

## Cause

`SandboxManager.run` destroyed the environment on every exit, including `awaiting_approval`; the next attempt
provisioned a new one.

## Change

- A session that observed a screen and pauses is **parked**: not destroyed, its context deactivated (nothing can act on
  it), its execution record left `running`.
- The resumed attempt of the same tenant and task takes over the same environment, its identity and its last screen.
  Agent version and tool set must match; a different network policy is refused.
- The approval now binds the session id, the screen and the action. A fresh screenshot is compared before execution.
- If the session is gone or expired, the approval is withdrawn and the task fails with `computer_session_lost`
  **before** any environment is created or the model is called.
- Release: the worker's per-tenant sweep destroys parked sessions that expired (15 minutes) or whose task no longer
  waits (rejected, failed, cancelled). At most 5 are parked per process.

## Results

- `tests/test_computer_session.py` (10 cases): the same environment waits and runs the approved action; a scripted
  click resumes against the kept screen; a lost session (expired, process restart, capacity) fails the task and nothing
  replaces it; an environment that died while waiting never runs the action; another tenant cannot reach or release the
  session; a changed screen in the same session needs a new approval; an abandoned session (rejected, expired) is
  released once.
- Approval tests (single use, repeats, retries, cross-tenant, audit): passed, with the session id now checked.
- Computer tests (session, approval, vision, environment): 43 passed.
- 66 related non-PostgreSQL files: 1910 passed, 1 skipped (`test_conversation_lease_expiry.py:83`).
- Related PostgreSQL files (replies, production browser, Slack, sandbox/dispatch/recovery/worker) on throwaway
  PostgreSQL 17: 26 passed.
- After a last thread-safety edit in `app/sandbox/service.py`: computer and sandbox tests rerun; ruff and mypy clean.

## Limits

- **Held in one process's memory.** Another worker process, or a restart, cannot resume: the task fails. Another
  process's sweep would also treat the parked environment as abandoned. A durable registry needs a migration.
- A stopping worker does not destroy its parked sessions; recovery or the provider's own timeout must.
- An approval after 15 minutes finds no session, although approvals themselves last 24 hours.
- Release happens at the next sweep, not at the moment of rejection.
- The 5-session cap is shared by all tenants of a process.
- A real provider may end or change its sandbox while idle; not tested.
- The model is asked again after approval and must propose the identical action.
- Unchanged: one click or type per step; the approver cannot see the screen; `computer` is not in production.
