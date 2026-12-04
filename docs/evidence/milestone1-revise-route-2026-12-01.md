# Milestone 1: the email revision route works on the production app (2026-12-01)

Task: fix `POST /replies/{id}/revise` returning 503 in the production app, and verify the customer's edit workflow. No real email, no
provider call, no model call, no paid inference, no E2B. The existing dev database (`nexoro-it-pg-uhl7vqou`, port 64116) was NOT started or touched.

## Root cause

`build_api` in `backend/app/production_app.py` called `create_app(...)` without `webhook_identities`; `create_app` defaults it to `None`, so
`revise_reply` (`backend/app/api/client/channels.py`, `POST /replies/{reply_id}/revise`) always took its `identity is None` branch and raised a bare
`HTTPException(503)` (no log line). Only the test composition (`app/db/composition.py`) ever set it, which is why offline tests passed. `ReplyService.revise`
needs the viewer-only platform identity only to create the revision's send task. No migration, no database change.

## Fix (smallest)

- `backend/app/production_app.py`: build `ServiceIdentities(parse_targets(environ), directories.users, directories.memberships, forbidden_users=<dispatcher users>)`
  from `NEXORO_WEBHOOK_TARGETS` and pass `webhook_identities=identities.resolve`. With no target configured every tenant resolves to `None` and the route stays 503.
- `backend/tools/dev_stack.py`: pass `NEXORO_WEBHOOK_TARGETS` to the API environment when set in the shell (the worker already received it).
- `backend/tests/test_pg_usage_api.py`: `production_client` takes an optional `extra_env` (default unchanged).
- Side effect (by design, off unless the variable is set): the inbound webhook routes, which share the same identity lookup, are now servable on the production app; they still verify signatures.

## Focused tests

New `backend/tests/test_pg_revise_route.py` (real PostgreSQL 17, production app, real JWT authentication):
`python -m pytest tests/test_pg_revise_route.py -q` gave 2 passed; with the wiring line removed both fail (2 failed).
- `test_the_production_app_cannot_revise_without_a_platform_identity_and_can_with_one`: 503 without targets; 200 with them; new proposal, new digest, new approval;
  original preserved and shown superseded; its approval rejected; same request twice gives the same revision; the old digest is refused (409) on the new proposal;
  the superseded proposal cannot be decided (409); approving with the new digest binds the approval to the new digest and the owner; 0 succeeded sends.
- `test_revising_checks_the_payload_the_draft_and_the_roles_and_a_rejected_revision_is_final`: empty body and unknown field give 422; a missing draft 404; a subject with a
  line break 409; a member 403; another tenant's owner 403/404; unauthenticated 401; every refusal changed nothing; rejecting the revision is final (approve 409, revise 409); 0 sends.
Directly related regression run (`tests/test_pg_revise_route.py tests/test_production_app.py tests/test_reply_revisions.py tests/test_customer_task_history_api.py tests/test_draft_approval.py
tests/test_reply_workflow.py tests/test_draft_collector_origins.py tests/test_pg_replies.py tests/test_pg_usage_api.py tests/test_s4_t13_guard.py tests/test_s4_t13_live_offline.py`): 149 passed.
Ruff check passes; mypy on `app` clean; `ruff format --check` flags only `tools/mutation/stage_1_2d.py` (untouched).

## Browser verification (disposable environment)

Environment: a NEW throwaway PostgreSQL cluster (`C:\Users\HP\AppData\Local\Temp\nexoro-it-pg-ik9s53qp`, port 53666) provisioned with the repo's own migrations and the dev stack's demo seed,
plus one disposable tenant `5b735463-dcee-477f-9900-9c0407d0b583` (AgentMail connection with a FAKE key, granted agent, a draft proposal), the demo user made its owner. The local stack ran attached to it
through the safe launcher (destructive exit cleanup disabled), scripted model, `NEXORO_WEBHOOK_TARGETS=<tenant>:<viewer service user>` for this session only, and the S4-T13 guard installed with
0 drafts, 0 sends and 0 model calls (log `m1-revise-guard-20261201.jsonl`). `can_send` is true for the disposable tenant's channel only: a proposal made while sending is off is blocked and
cannot be revised, so the flow needs it; sending is impossible because the key is fake, no task of that tenant is dispatched, and the guard refuses every send.

| Step | Result |
|---|---|
| Sign in (dev demo user), open `/app/<tenant>/replies/4b3d3e3d-79e9-5c6d-98bf-9049c4d3a04b` | "Waiting for your decision", version `3f13bf3db1b7`, body "Hi Jane, we will call you tomorrow." |
| "Edit this email", type the new body, "Save as a new version" | the page moved to `/replies/ac37ecac-ef4f-5d14-ae4d-8509bb7b12a7`: version `f45eb71b278e`, body "Hi Jane, thanks for your note. We will call you tomorrow at 10:00 to go through your questions.", link "See the version this replaced" |
| Content hash before and after | `3f13bf3db1b7383dcc6684a0fb37cb65ac4cb9aa5135761a43a871b08b741639` then `f45eb71b278eb317ae01c65a393f8125c32c732ae025353ee547fee1c511d112` |
| Approval binding (database) | new approval `pending`, its `payload_digest` equals the new proposal's; old approval `rejected` ("superseded by a revision") with the old digest |
| Old approval refused | approving the NEW proposal with the OLD digest: 409; approving the superseded OLD proposal: 409; the old proposal's review reads SUPERSEDED, `superseded_by` the new id; both approvals unchanged afterwards |
| Original preserved | old body, digest, recipient, subject, event, channel and agent unchanged; new proposal's origin is the old send task |
| Reject the revision in the UI (with a reason) | "Rejected: nothing was sent"; history shows "Rejected version f45eb71b278e: ... — You"; approval `rejected` |
| After rejection | approve with its own digest 409; revise 409; no `message_id`, no `sent_at` |
| Zero provider calls and sends | 0 `tool_executions` rows; 0 succeeded sends; guard log 0 HTTP rows, 0 drafts, 0 send requests, no claim, 0 trips, 0 model calls; the stack log has no provider or model HTTP request |

## Atomicity and races (analysis)

- Not one transaction. `ReplyService.revise` runs: withdraw the old approval (reject or revoke, its own transaction), create the send task (own transaction, idempotent by key `reply:<proposal id>`),
  request the new approval (own transaction; the same digest is deduplicated by a unique index), insert the proposal (own transaction, `ON CONFLICT (tenant, origin_task_id) DO NOTHING`). The order is
  deliberate: the old approval is made unusable BEFORE a successor exists, so there is never a moment with two live approvals for one message.
- A crash between steps is recoverable and unsafe in no direction: if it stops after the old approval was withdrawn and before the proposal exists, the old proposal is left with a rejected approval (it cannot send);
  repeating the revision finds the approval already withdrawn and completes it, with deterministic ids and the idempotency key. Nothing sends in between.
- Revise racing approve: both orders are safe. If the approve wins, `_withdraw` cannot reject or revoke a no-longer-pending approval and refuses (409): no revision is created and the approved
  message stays the one. If the revise wins, the approve fails on the rejected approval (409). If the approval was already consumed (a send running), revise refuses. Concurrent different revisions
  collapse to one (unique origin); the loser gets 409 and, because the idempotency key is bound to the exact request, creates no orphan approval. Covered by `test_reply_revisions.py`
  (concurrent revisions, revise racing approve) and the PostgreSQL concurrent-revision test.
- Residual: the proposal row of a superseded message keeps raw status `pending` until the worker's sync marks it; the review and the task view derive SUPERSEDED from the chain, so no screen shows it as decidable.

## Limitations

1. `can_send` could not be false for this verification (see above); safety rested on the disposable database, the fake credential, the undispatched tenant and the zero-send guard.
2. The revision has no provider draft of its own (the workflow makes none); a real send of a revision goes out through the send API (proven live in S4-T13).
3. The browser run created two proposals in the disposable database only; no existing dev proposal was modified. The disposable cluster and stack were left running; nothing was deleted.
4. With `NEXORO_WEBHOOK_TARGETS` set on the production API, inbound webhook routes become servable (signatures are still verified).
