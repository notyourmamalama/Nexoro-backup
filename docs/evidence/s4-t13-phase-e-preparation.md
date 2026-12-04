# S4-T13 — Phase E preparation (controlled Agent Identity live verification)

Status: PREPARATION ONLY. Nothing here was executed against a provider. Read-only SQL was run against the
local dev database (`nexoro_it`, port 64116, `default_transaction_read_only = on`). No `can_send` change, no send,
no draft POST, no model call, no DB write, no commit. The tracker is not modified.

Tenant `0980e9ee-c80d-58a4-9e12-7d183223270c`. Owner (human approver) user `5081cb7a-cc25-534b-b136-61e4d40a8c28`.
Authorized recipient: `notyourmamalama67699@gmail.com`.

## 1. Current state (read-only inspection, 2026-11-30)

| Item | Finding |
|---|---|
| Channel | `626a1ef4-df5c-4715-ab3e-1e8139244b76`, provider `agentidentity`, `research-agent@agent-identity.dev`, external id `01a222da-2ed8-78fb-85c5-5831e428cb7e`, status `active`, not shared |
| Connection | `30ab0d1b-…` "Agent Identity", api_key, active, scope `agentidentity.mailbox`; granted to the Research Agent only |
| `can_send` | **false** (only assignment: Research Agent `c2e877bf-8455-46b9-b726-22dd1219c7ae`) |
| Sends ever | 0 `tool_executions` with a send tool; 0 approvals; 0 `reply_proposals` |
| Ledger | 2 `created` drafts (events `0d022950…`, `657ee68c…`); neither draft task has a snapshot (made before S4-T13), so **neither can become a reviewable proposal** |
| Pending, unassigned draft tasks | `fc8a136b…` (event `277a0a2a…`, empty subject) and `57b0f612…` (event `9061f03c…`, body says "do not reply"). Leave untouched. |
| Skills of the Research Agent | "Draft email replies" (`agentidentity.create_draft` only) and "Inbox research (test)" (gmail tools). **No skill requires `agentidentity.send_message`.** |
| Members | owner `5081cb7a…`, one member, one viewer |

## 2. Recipient check

All four stored inbound events have sender `notyourmamalama67699@gmail.com`. A proposal's recipient is always the
parsed sender of the email it answers, and a draft addressed to anyone else is refused (`expect_to == [recipient]`), so
the authorized address can only be reached by emails that address itself sent. It is the only address the test can
reach. The Phase E driver must additionally assert `to == ["notyourmamalama67699@gmail.com"]` on every send request.

## 3. Blockers that need authorization (each is a configuration change, none done)

1. **Send skill missing.** Without a skill requiring `agentidentity.send_message` the proposal is `BLOCKED
   (agent_lacks_send_skill)`. Add a NEW skill "Send approved replies" (required tool `agentidentity.send_message`) and
   assign it to the Research Agent through the owner API. Do not edit the existing draft skill. The draft task's tool
   scope is only `create_draft`, so the model cannot send from the draft task.
2. **`can_send` must be true** for (channel, Research Agent), set through the owner API, for the test window only.
3. **Two new inbound emails** (drafts are one per inbound email, and old ones have no snapshot). The owner sends two
   emails from `notyourmamalama67699@gmail.com` to `research-agent@agent-identity.dev`:
   - Subject `S4T13-A reject test`, body asks one simple question (reference `S4T13-A`).
   - Subject `S4T13-B approve test`, body asks one simple question (reference `S4T13-B`).
   Do not reuse `9061f03c…` ("do not reply") or `277a0a2a…` (empty).
4. **A guard for the send.** `tools/s4_t12_guard.py` refuses every send, so it cannot be reused unchanged. Needed
   before Phase E: `tools/s4_t13_guard.py` (to be built, offline-tested, after authorization) allowing ONLY the
   mailbox list, `mail.received` events, thread reads with `mark_read=false`, at most TWO `POST …/mail/drafts` and at
   most ONE `POST …/identities/{id}/mail/send`; any other method/path, a second send, a send before the approval row is
   `approved`, or a recipient other than the authorized address trips it, and a tripped guard refuses every later
   request. A model guard as in S4-T12 (calls and output-token ceiling).
5. **Paid model calls** for the two drafts (about 2 calls each, ~1.2k–1.5k input tokens, ≤3,000 output ceiling per the
   S4-T12 experience). Needs `NVIDIA_API_KEY`, `NEXORO_LIVE_MODEL`, `NEXORO_LIVE_ALLOW_PAID=1`.

## 4. Drafts

- **Draft A (rejection test)** — from email `S4T13-A`. After the draft task completes, `ReplyService.collect` makes
  one proposal. The owner rejects it with a reason. Expected: zero provider send requests for A.
- **Draft B (approved send)** — from email `S4T13-B`. The owner reviews the exact message, approves with the digest
  shown. Expected: exactly one provider send request, for B's exact subject and body.

Drafts are model-written: they cannot be pre-made offline. The model and the one `POST /mail/drafts` per email happen
only in Phase E.

## 5. Phase E sequence (to run only after explicit authorization)

0. Baseline: counts and the evidence queries below; confirm `can_send=false`, 0 sends, 0 approvals, 0 proposals.
1. Add the send skill; start the stack with `--model nim` and the new guard (`NEXORO_S4T13_GUARD=<log>`).
2. Owner sends emails A and B; one mailbox sync; assign each draft task to the Research Agent (the human decision).
3. Wait for both drafts; `collect` creates proposals A and B (pending, distinct digests, send tasks paused at the gate).
   Verify: provider sends so far = 0, even with `can_send` true.
4. Reject A (UI `/app/<tenant>/replies/<id>` or `POST /replies/<A>/reject`). Verify no send.
5. Approve B with its digest. The worker runs the send task; `sync` records the outcome.
6. Provider read-back (one mailbox list, one thread read with `mark_read=false`, one `mail.sent` events read).
7. Restore: `can_send=false`, unassign the send skill; verify. Optionally revise/renew is not part of Phase E.

## 6. Evidence queries (read-only; run with `default_transaction_read_only = on`)

```sql
-- baseline and final counters
select (select count(*) from nexoro.tool_executions where tool_id like '%send_message') sends,
       (select count(*) from nexoro.approvals) approvals,
       (select count(*) from nexoro.reply_proposals) proposals,
       (select can_send from nexoro.channel_agents where channel_id='626a1ef4-df5c-4715-ab3e-1e8139244b76'
          and agent_id='c2e877bf-8455-46b9-b726-22dd1219c7ae') can_send;

-- proposals (A and B): recipient, state, who decided, hash, provider message id
select id, status, recipient, subject, blocked_reason, reviewer_id, decided_at, decision_reason,
       payload_digest, error_code, message_id, sent_at
from nexoro.reply_proposals order by created_at;

-- approvals: who approved which exact content, when, whether consumed
select id, task_id, status, requested_by, decided_by, decided_at, payload_digest, consumed_at, expires_at
from nexoro.approvals order by created_at;

-- send executions: exactly one, for B's send task
select e.tool_id, e.status, e.error_code, e.task_id, e.created_by, e.created_at
from nexoro.tool_executions e where e.tool_id like '%send_message';

-- the audit trail of each send task (append-only)
select task_id, seq, type, actor_id, created_at from nexoro.task_events
where task_id in (select send_task_id from nexoro.reply_proposals) order by task_id, seq;

-- one draft per email (ledger) and snapshot linkage
select event_id, state, source, provider_draft_id from nexoro.channel_drafts order by created_at;
```

### Expected database evidence

| Moment | Expected |
|---|---|
| After step 3 | 2 new events, 2 completed draft tasks, 2 ledger rows `created` (distinct provider drafts), 2 proposals `pending` with `recipient` = authorized address and no `blocked_reason`, 2 send tasks awaiting approval, 2 approvals `pending`, sends = 0 |
| After step 4 (reject A) | proposal A `rejected`, `reviewer_id` = owner, `decided_at` set, `decision_reason` = the reason; approval A `rejected`; send task A failed `approval_rejected`; **no execution row for A** |
| After step 5 (approve B) | approval B `approved` then `consumed` (`consumed_at` set, `decided_by` = owner, `payload_digest` = proposal digest); exactly 1 execution row, `agentidentity.send_message`, `succeeded`; proposal B `sent`, `message_id` = provider id, `sent_at` set; sends = 1 |
| After step 7 | `can_send` false again; send skill unassigned; counts otherwise unchanged |

## 7. How provider acceptance and duplicate sends are checked

- **What "sent" proves.** The provider replied 202 to `POST /identities/{id}/mail/send` with a message id: it
  ACCEPTED the message. It is not proof of delivery. Nexoro records `sent` as "accepted by the provider".
- **Acceptance evidence.** (a) the guard log: one send request, status code, duration, no body; (b) one provider
  read-back of the thread (`mark_read=false`): an outbound message, folder/status `sent`, recipient exactly the
  authorized address, subject and body hash equal to proposal B's, message id equal to `reply_proposals.message_id`;
  (c) one `mail.sent` events read (never yet seen live; 0 events is recorded as an observation, not a failure).
  (d) Delivery itself can only be attested by the owner opening the Gmail inbox; the report will say so explicitly.
- **Duplicate checks.** guard counter `POST send == 1`; `tool_executions` send rows == 1; approvals consumed == 1;
  outbound non-draft messages in the mailbox before/after differ by exactly 1; no send task for A; the ledger shows
  one draft per email; proposal B was finished once (compare-and-set) and a re-run of `sync`/`collect` changes nothing.
- **If the outcome is uncertain** (timeout, crash after accept): the proposal becomes `SEND_UNCERTAIN`; nothing is
  retried; the owner checks the mailbox Sent folder and records the result with `POST /replies/<id>/resolve` (the
  guard allows no second send in any case).

## 8. Commands (placeholders; none run)

```powershell
# read-only preflight (safe at any time)
cd C:\Nexoro-worktrees\prototype\backend
.\.venv\Scripts\python.exe tools\s4_t13_live.py preflight --port 64116        # to be built with the guard
# the live run (ONLY after explicit authorization)
$env:NEXORO_S4T13_APPROVED = "1"; $env:NEXORO_LIVE_ALLOW_PAID = "1"
.\.venv\Scripts\python.exe tools\dev_stack.py --model nim                      # with NEXORO_S4T13_GUARD=<log>
.\.venv\Scripts\python.exe tools\s4_t13_live.py run --port 64116 --recipient notyourmamalama67699@gmail.com
```

`tools/s4_t13_guard.py` and `tools/s4_t13_live.py` do not exist yet; they follow `s4_t12_guard.py`/`s4_t12_live.py`.

## 9. Risks to accept explicitly before Phase E

- Agent Identity's `idempotency-key` header on send has never been exercised live; a crash after acceptance is
  handled by the uncertain path, not by provider deduplication.
- `mail.sent` has never been observed; the thread read-back is the primary acceptance evidence.
- The local dev stack is single-tenant; tenant RLS is per tenant, not per role (S1-T15).
- The model's draft text is unpredictable; the owner reviews it before approving and may reject B too.

---

# Update: local real-stack integration verification (2026-11-30)

Status: OFFLINE ONLY. No Agent Identity request, no email, no paid model call, no E2B, no shared or staging database,
no change to the live dev database, `can_send`, skills or any provider setting. A throwaway PostgreSQL 17 cluster
(`NEXORO_IT_PG_BIN`), deleted after the run. No commit.

## What was run

`backend/tests/test_pg_s4_t13_stack.py` builds, for one throwaway tenant: the PRODUCTION API app (real routes, real JWT
authentication), the PRODUCTION worker runtime (`build_runtime`: dispatcher, executor, mailbox automation, draft
planner, reply collection), the REAL guard installed through `tools/s4_t13_guard.install`, and the REAL driver
(`tools/s4_t13_live.Driver` over `PgStore`). The only doubles are a local Agent Identity provider object (it answers the
mailbox list, creates drafts and "sends", and records every request; nothing leaves the process) and the dev stack's
scripted brain (no model, no cost). The people act only through the real API (reject, approve, assign, send permission).

| # | Test | Result |
|---|---|---|
| 1 | Guard installs (`rail=s4t13`); the scheduled pull goes through it as reads only; two pending, agent-less draft tasks; driver preflight passes with `can_send` false | PASS |
| 2 | Full sequence: both drafts become separate proposals with their own approvals and different digests; A rejected by the owner through the API with 0 provider sends; B's content and digest unchanged from display to send; authorization, then approval; exactly 1 provider send (`sent_1`, 202); one succeeded execution; approvals end `rejected` and `consumed`; `can_send` false at the end; evidence has no credential | PASS |
| 3 | After the send, 8 concurrent send attempts through the guarded transport: all refused, provider sends stay 1 | PASS |
| 4 | A human approval WITHOUT the explicit send authorization: the worker's send is refused by the guard (`live_send_not_authorized`), 0 provider sends, no claim; `finish` refuses and closes the window | PASS |
| 5 | Uncertain outcome (provider timeout during the send): exit code 5 (manual reconciliation), exactly 1 provider attempt even after more worker passes, claim persists, outcome `unknown`, window closed | PASS |
| 6 | Cleanup after a mid-run stop (nobody rejects A): the wait times out, the window is closed, 0 sends | PASS |

Combined run: 150 passed (these 6, the 54 offline guard and driver tests, `test_pg_replies.py` 7, `test_reply_revisions.py`,
`test_draft_approval.py`, `test_reply_workflow.py`, `test_gmail_inbound.py`, `test_pg_service_paths.py`). Ruff check
passes; `ruff format --check` flags only `tools/mutation/stage_1_2d.py` (not touched). `mypy app`: no issues in 238 files.

## The send-window sequencing question: answer

`can_send` CANNOT stay disabled during draft creation and be enabled only for the approved-send phase, without
weakening a safety property. I tried it and reverted it. Reason: a proposal gets its send task and approval at the moment
it is collected, and the worker runs that send task immediately. The channel guard checks `can_send` BEFORE any approval is
asked (a forbidden call never asks for approval; existing tests assert `approval_id is None` for `send_not_permitted`), so
with sending off the send task fails at once as `send_not_permitted`. A proposal made while sending is off is stored as
BLOCKED with no send task or approval, and those columns are insert-only, so it can never be unblocked later.

Therefore the window must open before the draft tasks are assigned, as the driver already does (`draft` needs
`--authorize-window`). While it is open nothing can send: the send task pauses at the approval gate; it needs the owner's
approval of the exact content; and the guard additionally requires the explicit `authorize` step for that proposal and
digest, exactly one claim, and the fixed channel and recipient. The window is closed at the end of `finish`, on every stop
in `draft`, and by `cleanup`.

## Findings from the real stack (all fixed in the driver, none in application code)

1. A rejected draft's send task is settled by the worker and leaves a DENIED execution row (`approval_rejected`): that is
   audit, not a send. The check is now "no execution that reached the provider", not "no execution row".
2. B's send task also has a DENIED row (`approval_required`) from its first pause at the gate, then one SUCCEEDED row.
   The check is now "exactly one executed send".
3. The preflight required an empty guard log; the mailbox sync that stores the emails goes through the guard as reads.
   It now requires no drafts or sends, no trips, no claim and no authorization.
4. The driver's baseline counts and channel lookup were not scoped to the tenant; they are now.
5. The guard's fixed boundary is now read at call time so this offline test can point it at the throwaway tenant; the
   values in the file are unchanged and are not configurable from the environment.

## Changed files

- `backend/tools/s4_t13_guard.py` (boundary read at call time), `backend/tools/s4_t13_live.py` (the fixes above)
- `backend/tests/test_pg_s4_t13_stack.py` (new, 6 tests); `backend/tools/dev_stack.py` (guard hook, earlier)
- `docs/evidence/s4-t13-phase-e-preparation.md` (this section)
- Application code under `backend/app/`: unchanged by this step (the sequencing experiment was reverted).

## Remaining blockers before a separately approved live test

1. The send skill (`agentidentity.send_message`) must be assigned to the Research Agent: a live configuration change.
2. Two new inbound emails from the authorized address must be stored (one sync) before `preflight`.
3. `can_send` is enabled only inside the window by `draft --authorize-window` (a live change, restored by `finish`).
4. The paid model calls for the two real drafts.
5. Not proven here: the real Agent Identity wire (the double answers like the connector's tests expect), the provider's
   `Idempotency-Key` behaviour, the `mail.sent` event, and the real provider read-back.

---

# Update: Phase E outcome (2026-11-30)

Phase E was run live and S4-T13 was marked VERIFIED. The full record is `s4-t13-live-record-2026-11-30.md` (tracker evidence E25):
Draft A rejected by the owner (0 sends); Draft B revised with the owner's wording and approved by the owner; one authorized send, 202,
provider message id `01a22d49-e400-78fd-a070-2bfe7cf660e9`; approval consumed; one succeeded send execution; content hash equal to the
approved hash; the owner confirmed receipt; `can_send` closed again. Findings made live and fixed: the proposal collector ignored
owner-planned (`api` origin) draft tasks (`tests/test_draft_collector_origins.py`, 13 tests), and the driver's per-event proposal lookup now
returns the latest proposal. Open: no provider `mail.sent` read-back, `POST /replies/{id}/revise` is not wired on the production app, and the
provider-side idempotency-key behaviour is unproven.
