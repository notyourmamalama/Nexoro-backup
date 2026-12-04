# S4-T15 AgentMail verification against a local mock (2026-12-02)

Acceptance scope, set by the owner on 2026-12-02: **local mock for both the receive and the send half** of "an AgentMail inbox receives and sends through Nexoro with the same guards".
No inbox created, no live credential, no real message, no launch, restart, commit or deploy. No application code or dependency changed. Branch `prototype/investor-preview`, HEAD `aded2cb`.
**Result: VERIFIED — local-mock scope. Live AgentMail was not exercised.**

## What was reused
The existing `Google` recorder and `MockTransport` (`tests/test_gmail.py`), injected through the AgentMail connector's own `transport` argument, and the existing PostgreSQL `Tenant` (`tests/test_pg_agentmail.py`: connection with a registered webhook, channel, viewer service identity, signed deliveries). Both halves could be exercised; no gap required production code.

## New tests: `tests/test_pg_agentmail_mock.py` (PostgreSQL 17, throwaway cluster)
Production code: connector, connection service, webhook verification and ingest, inbound router, task runner, sandbox manager, tool executor with the mailbox guard, reply service, PostgreSQL repositories. Doubles: AgentMail at the HTTP boundary and the model.

| Node | Outcome | Proves |
|---|---|---|
| `test_mock_inbound_becomes_one_task_and_one_approved_reply_is_sent_once` | PASSED | signed delivery stored; one task for the assigned agent with empty tool scope; reply proposal to the sender; nothing sent before approval; a non-owner cannot approve; after approval exactly one `POST /v0/inboxes/<inbox>/messages/<original id>/reply` with body `{"text": ...}`, bearer key and JSON content type; proposal `sent` with the mock's message id; no resend |
| `test_mock_a_redelivery_makes_no_second_task_proposal_or_send` | PASSED | redelivery is `duplicate`; still 2 tasks (inbound, send), 1 proposal, 1 send request |
| `test_mock_without_a_grant_the_reply_is_blocked_and_a_direct_send_is_denied` | PASSED | proposal blocked `connection_unusable`, no send task; direct executor send `denied / connection_not_granted`; no request |
| `test_mock_revoked_after_approval_nothing_is_sent_and_no_new_delivery_is_accepted` | PASSED | revoked after approval: no send request, proposal not `sent`; a new delivery is rejected |
| `test_mock_another_tenant_cannot_see_approve_or_deliver_into_this_one` | PASSED | tenant B cannot approve or list A's proposal, has no task, and its identity cannot deliver into A's connection; nothing sent |
| `test_mock_the_guard_itself_refuses_the_real_transport_and_an_outside_connection` | PASSED | the guard fails the real transport and a non-local socket connection |

**No real provider call:** an autouse fixture in this file makes `UrllibTransport.request` fail and refuses any Python socket connection off this machine, and each test asserts at teardown that nothing was attempted (the guard's own test clears its two deliberate attempts). The guard covers Python-level HTTP and sockets; PostgreSQL's local connection goes through libpq, outside it.

Run (from `backend/`): `NEXORO_IT_PG_BIN=<pg17 bin> .venv/Scripts/python -m pytest tests/test_pg_agentmail_mock.py tests/test_pg_agentmail.py tests/test_agentmail.py tests/test_agentmail_e2e.py tests/test_pg_replies.py -v -p no:cacheprovider`: **50 passed**, 0 failed, 0 skipped. Ruff clean; mypy clean (238 files).

## Untested limitations (not blockers for this scope)
Live AgentMail delivery in either direction; its real response shapes, errors, quotas and idempotency; its webhook signature as AgentMail itself produces it and webhook registration against the real service; inbox provisioning; deliverability, threading and recipients; the deployed webhook route and worker composition (the test composes the components directly); a real model writing the reply.
