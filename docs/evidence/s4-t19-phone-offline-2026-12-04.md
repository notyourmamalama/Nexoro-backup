# S4-T19a Inbound phone: offline evidence, 2026-12-04

**Level: MOCK-VERIFIED. NOT live verified.** No Agent Identity request was made, no number was bought, moved or
released, no call was placed or received, and no public webhook was exposed. The tracker criterion needs a live run
and is **not met**. S4-T19b (controlled outbound) was not implemented and stays BLOCKED.

Uncommitted, on `prototype/investor-preview` above `b813e4e`. Owner decisions: initial market US/Canada; provider
Agent Identity first; inbound default `auto_reject`; number operations owner/service only; outbound needs the owner's
approval of each destination and purpose.

## Test environment

PostgreSQL 17.11 throwaway clusters, created and destroyed by the tests. No development or staging database was
used, and `ph1_0001` was applied to neither. Agent Identity is `backend/tests/phone_mock.py`: a scripted HTTP
transport and HMAC-signed events, synthetic values only.

## Files

Added: `app/connectors/agentidentity_phone.py` (the `agentidentity_phone` connector, no tools),
`app/comms/phone.py` (owner operations), `app/comms/phone_sql.py` and `alembic/versions/ph1_0001_phone_inbound.py`
(tables `phone_numbers`, `call_sessions`, channel kind `voice`), `app/api/client/phone.py`, `tests/phone_mock.py`,
`tests/test_phone.py`, `tests/test_pg_phone.py` (all under `backend/`).

Changed for this task: `app/comms/{models,repository,postgres,service,inbound}.py`,
`app/connectors/{models,repository,postgres,agentidentity}.py`, `app/{tasks,usage}/service.py`,
`app/execution/runtime.py`, `app/api/client/channels.py`, `app/db/migrate.py`, `app/main.py`,
`tests/test_{alembic_config,migrate_revisions,route_coverage}.py`.

## Named results

`tests/test_phone.py` (mock provider, in-memory stores): 10 passed, 0 failed, 0 errors, 0 skipped, 0 xfailed (after the webhook change below).

| Test | Result |
|---|---|
| `test_missing_or_invalid_signature_is_rejected` | PASS |
| `test_agent_key_cannot_provision_assign_or_release` | PASS |
| `test_default_incoming_action_is_auto_reject` | PASS |
| `test_unconfirmed_incoming_action_leaves_number_unsafe[reads_back_differently]` | PASS |
| `test_unconfirmed_incoming_action_leaves_number_unsafe[setting_refused]` | PASS |
| `test_unconfirmed_incoming_action_leaves_number_unsafe[voicemail_refused]` | PASS |
| `test_uncertain_provision_is_not_retried` | PASS |
| `test_the_webhook_is_subscribed_once_with_the_organisation_key_at_link` | PASS |
| `test_a_moved_number_can_be_linked_again_and_its_old_channel_stops` | PASS |
| `test_no_phone_route_or_log_line_returns_a_key_secret_or_transcript` | PASS |

`tests/test_pg_phone.py` (mock provider, real PostgreSQL): 12 passed, 0 failed, 0 errors, 0 skipped, 0 xfailed.

| Test | Result |
|---|---|
| `test_first_trigger_event_creates_exactly_one_record_and_one_task` | PASS |
| `test_duplicate_webhook_delivery_creates_no_duplicates` | PASS |
| `test_revoked_connection_stops_handling` | PASS |
| `test_cross_tenant_call_access_is_denied` | PASS |
| `test_cross_agent_call_access_is_denied` | PASS |
| `test_transcript_cannot_change_task_goal_or_permissions` | PASS |
| `test_missed_call_without_transcript_is_recorded` | PASS |
| `test_release_requires_separate_owner_approval` | PASS |
| `test_events_in_any_order_converge_on_one_record` | PASS |
| `test_one_number_per_agent` | PASS |
| `test_call_tasks_create_no_reply_proposal` | PASS |
| `test_a_moved_number_is_linked_again_in_the_database` | PASS |

## Regressions and static checks

A focused set of 116 files (23 `test_pg_*`): channel, Slack, Agent Identity, email, task, approval, usage,
connection, permission, tenant, migration and route tests, plus every API-client test.

**2425 passed, 1 failed** (23 min 48 s). The failure is
`test_usage_budgets_repo.py::test_the_revision_follows_the_current_head_and_is_the_new_head`, the stale
migration-order pin already recorded as D6 (it fixes the budget migration at `REVISIONS[-7]`). Not modified.

`ruff check .` clean; `mypy app` clean (246 files); `ruff format --check .` flags only
`tools/mutation/stage_1_2d.py` (pre-existing, untouched). Frontend unchanged for this task and not re-run. The full
backend suite was not run.

## Mock behaviour verified

- A purchase sends `auto_reject`; the setting is saved again, voicemail switched on with a greeting saying it is
  recorded, and the setting read back. Anything unconfirmed leaves the number `unsafe` and unlinkable.
- A purchase of unknown outcome is not repeated. Releasing needs its own approval of the exact number, used once.
- A signed event creates one call record; events in any order converge. The first missed or voicemail event creates
  one task for the Lead, with no tool and no transcript in its prompt. No reply is proposed and nothing is dialled.
- A transcript is stored as untrusted data only. Seconds are recorded once per call in usage.

## Faults found by these tests and fixed

- A moved number could never be linked again (channel uniqueness). `ph1_0001` now lets a deactivated **voice**
  channel free its number; other kinds are unchanged.
- A second trigger event for one call failed on "one event per task". It is now skipped as `call_already_handled`.
- An event stored before a revocation would still have been routed. Voice routing now re-checks the connection.

## Change after the first run: webhook subscription

The documentation shows webhook creation only with the organisation key, so the agent key no longer subscribes. The
owner's `link` step subscribes with the organisation key (`identity_id` of the number) and seals the returned secret
on the phone connection, once. Until then nothing is accepted. If sealing failed after the provider created the
webhook, an unused webhook would remain there and the next `link` would create another.

After this change: both phone files pass, and 23 phone, connection, channel, Slack, Agent Identity and route test files
gave **352 passed, 0 failed**. `ruff check .` and `mypy app` clean. The 116-file set above was run before the change.

## Unconfirmed provider assumptions

The mock follows documentation, not a live account. Unconfirmed: the event envelope (`id`, `type`, `data`,
`created_at`); the number list shape for an agent key (`items`); what the
hosted-agent voicemail setting changes besides voicemail; whether a hosted voice can answer between purchase and
setup; Canadian number purchase; plan limits and the monthly number fee. No voicemail transcript is documented, so
handling of a transcript may never be exercised live.

Documentation re-read while preparing the live packet (2026-12-04): the delivery envelope (`id`, `type`,
`created_at`, `data`) is shown for mail events; the only documented webhook creation uses the organisation key; and no
event is documented for a caller who hangs up before leaving a message, so `call.missed` may never fire here.

## Limitations

- Declined and blocked calls produce no provider event and are not recorded.
- A number left `uncertain` or `provisioning` by an unknown purchase outcome keeps the agent's one slot, and no
  operation resolves it yet; the owner would have to check the provider.
- Transcripts are kept in the append-only event ledger; a retention rule is needed before real calls.
- No daily cap: each nuisance missed call costs one model run.
- Existing email and chat routing does not re-check the connection after storing an event (not changed here).
- No screen; setup is through `/api/v1/client/tenants/{tenant_id}/phone`.
- The release route needs the tenant's platform service identity, otherwise it answers 503.

## Needed before a live test (each needs separate owner approval)

A live approval packet: the provider account and plan, organisation and agent keys entered by the owner, one number
purchase (cost to be confirmed), a public HTTPS endpoint, `ck1_0001` and `ph1_0001` on the target database, a restart
on this code, a retention rule, one real inbound call, and the release or keeping of the number.
