# Milestone 1: customer task history, task detail, and email review with audit history (2026-11-30)

Scope: make existing Nexoro capabilities usable in the customer application. Nothing in S4-T13 or S4-T21 was reopened or rebuilt;
no backend code changed; no live provider call, model call or email was made for this milestone.

## What already existed (reused)

- Task API: `GET /tasks` (status, agent and parent filters), `/tasks/{id}`, `/steps`, `/progress`, `/result`, `/events`; approvals
  `GET /approvals?task_id=`; the verified reply routes (review, approve, reject, revise, resolve) and their review page from S4-T13.
- Tenant isolation and roles: `tests/test_tasks.py` (foreign task id is 404; viewers get 403 everywhere), `tests/test_approvals.py`.
- The task events already hold the approval audit trail (`approval.requested/approved/consumed/rejected`); the proposal row holds
  the reviewer, decision time, version digest, provider message id and send time.

## What was added (frontend only)

| Item | Files |
|---|---|
| Typed task, step, event and approval calls | `frontend/src/lib/api/tasks.ts` |
| Pure customer display logic (labels, which tasks to show, failure text, audit rows, revision chain, steps, activity) | `frontend/src/lib/api/task-view.ts`, `task-view.test.ts` (14 tests) |
| Task history page with filters, 5-second refresh, empty/loading/error states | `frontend/src/app/(workspace)/app/[tenantId]/tasks/page.tsx` |
| Task detail page: goal, agent, status, times, failure explanation, result, specialist results, steps, activity, related emails | `.../tasks/[taskId]/page.tsx` |
| Audit history panel on the email review page (who prepared it, the task, every decision with version and who, provider acceptance and message id) | `frontend/src/components/reply-audit.tsx`, `.../replies/[replyId]/page.tsx` |
| Workspace link "Task history"; frontend `TaskStatus` now includes `awaiting_approval` | `.../[tenantId]/page.tsx`, `lib/api/nexoro.ts` |
| Backend HTTP tests for exactly what the screens read | `backend/tests/test_customer_task_history_api.py` (6 tests) |

Customer-facing behaviour: only a whitelist of fields is typed and shown (the API's `input`, `tool_scope`, `idempotency_key` and
`error_message` are never rendered); failures show a plain sentence mapped from the error code, never the raw message; internal tasks
(the send task behind a proposal, delegated children, consolidation, escalation) are hidden from the history and shown inside their parent.

## Verification

| Check | Result |
|---|---|
| Frontend: vitest | 61 passed (7 files; 14 of them new for task-view) |
| Frontend: `tsc --noEmit`, ESLint, Prettier check | clean |
| Backend: new `test_customer_task_history_api.py` | 6 passed |
| Backend regression (task, approval, reply, revision, collector, S4-T13 guard/driver and PostgreSQL stack suites) | 221 passed |
| Ruff, mypy on `app` | pass (238 files); `ruff format --check` flags only `tools/mutation/stage_1_2d.py`, not touched |
| Browser run on the real local stack and its real data | history, detail, review pages rendered; see below |

### Tenant and authorization evidence (HTTP tests)

- `owner_a` and `member_a` list tasks and see the draft task with its agent, status and timestamps.
- `viewer_a` gets 403 on `/tasks`, `/tasks/{id}`, `/result`, `/events` and `/approvals`; a user of another tenant gets 403 or 404 on the same paths and the
  response leaks neither the recipient nor the agent; an unauthenticated call is 401.
- Approval: a member cannot approve (403); a wrong digest is 409 and nothing is sent; the owner's approval followed by a double click gives exactly
  one send; the approval ends `consumed` with `decided_by` different from `requested_by`; the events show `approval.requested`,
  `approval.approved`, `approval.consumed` in order; the sent text and recipient equal the approved proposal.
- Rejection: the owner's reject is final, nothing is sent, the send task fails, a later approve is 409, and the approval carries the reason.
- Another tenant's user can neither approve nor reject, and nothing is sent.

### Browser run (existing live data, read-only; no decision button was used)

- `/tasks`: 15 customer tasks with agent, status label, start and finish times; internal consolidation tasks hidden after a fix found in this run.
- `/tasks/57508a3f-...` (the S4T13-B draft task): goal, Research Agent, times, the written result, one step "Done", the activity trail,
  and both email versions, "Replaced by a newer version: nothing was sent" and "Accepted by the email provider".
- `/replies/9f9b9dc2-...` (the sent email): exact body, version `ad083573b6ca`, history including "Approved version ad083573b6ca — You", "Approval used
  for the action", and "Accepted by the email provider (message 01a22d49-...)"; `/replies/8d3775fb-...` (rejected): "Rejected: nothing was sent",
  "Rejected version a6372c24f846 — You".
- Found and fixed in this run: delegated, consolidation and escalation tasks appeared as top-level rows; the task-to-email link missed a
  revision (its origin is the predecessor's send task), so it now follows the revision chain.

## The customer workflow

Request, Lead Agent, worker task, result, draft, review, approval or rejection, send, outcome: the request and Lead/worker stages run through
the existing chat and task machinery (S2/S6-T03); intake and the draft through S4-T21 and S4-T12; approval, rejection and the single send through S4-T13
(live evidence E25, where the owner approved and rejected in this same review screen). The new screens expose each stage (history, result, email, history of decisions).
A new live send was NOT repeated for this milestone.

## Limitations

1. The task detail's "audit" for a plain task is its activity trail; reviewer names are shown as "You" or "A team member" (the API gives user ids, not names).
2. There is no generic approval inbox (S6-T07 stays open); the email-specific inbox is "Emails to review".
3. A task that an agent delegated shows its specialists' results but not each specialist's own steps; the task-to-email link follows revisions but not
   unrelated tasks.
4. The pages poll every 5 seconds (the existing pattern); there is no push update.
5. Frontend tests are pure-logic tests (the project has no DOM test setup); the screens were checked in the browser against the running stack.
6. `POST /replies/{id}/revise` is still unwired on the production app (S4-T13 note); the review page's edit button depends on it.
