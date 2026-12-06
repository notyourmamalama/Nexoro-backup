# S4-T20 Slack integration: offline evidence, 2026-12-04

**Level: offline / mock verified. NOT live Slack verified.** No Slack app or workspace was created or connected, no
Slack API was called, no public webhook was exposed and no real message was sent or received. The tracker criterion
("one officially supported platform is connected through delegated access with audit", live run) is **not met**.

Uncommitted, on `prototype/investor-preview` above `b813e4e`. Built on the shared channel foundation
(`channel-foundation-offline-2026-12-04.md`).

## Implementation

- `backend/app/connectors/slack.py`: one adapter for the **client's own** Slack app. A connection is the app's bot
  token (`xoxb-` only; user tokens refused) and signing secret, both owner-entered and sealed in the vault.
- Inbound: `v0` signature over the raw body and a 300 s freshness window, checked before parsing; setup challenge
  answered only after that check; only direct messages and mentions written by people; deduplicated on Slack's
  `event_id`; the workspace id must match the adopted channel.
- Outbound: one `SENSITIVE` tool, `slack.send_message`. `<`, `>` and `&` are escaped (no `<!channel>` pings), link
  previews are off, and the recipient and thread come from the stored event.
- Wiring: production catalog; `slack.send_message` added to `SERVICE_TASK_TOOLS`; channel guard applied to every
  messaging connector; `signing_secret` on the API-key connect and reconnect routes.
- Review wording made neutral ("Replies to review", "Accepted by the provider"); chat and phone replies are called
  messages. Slack is a chat channel.

## Security fix: rejected requests repeated what was submitted

FastAPI's default 422 body repeats the submitted values, including on the route that receives the bot token and
signing secret. (The webhook routes read raw bytes and never did this; they answer a bare 401.)

- Every validation refusal is now `{"detail": "Invalid request"}`. The one exception is a message of type
  `PublicValidationError`, whose text is fixed in code (today: "steps run under the task's agent ...").
- The log line holds our route template and error types only (for example `body:missing`).
- **Behaviour change for all API routes:** field-level validation details are no longer returned. The web client
  only reads string details, so no screen depended on them.
- Regression test: `test_rejected_requests_repeat_nothing_in_the_response_or_the_logs` (fake secret as a value, a
  field name, a metadata key, invalid JSON and a bad UUID; bad, tampered, oversize and malformed webhook bodies).

## Commands and results

Backend (from `backend/`, PostgreSQL 17.11 throwaway clusters created and destroyed by the tests):

```powershell
$env:NEXORO_IT_PG_BIN = "C:/Nexoro-tools/postgresql-17.11-2/pgsql/bin"
```

```powershell
.venv\Scripts\python -m pytest tests/test_slack.py tests/test_pg_slack.py -q -p no:cacheprovider
```

13 passed (7 without a database, 6 on PostgreSQL).

The focused regression set is 107 files (22 of them `test_pg_*`), selected as below and run with the same options:

```bash
( ls tests/test_*.py | grep -E "agentmail|agentidentity|gmail|repl|channel|inbound|draft|email|connector|route|migrate|alembic|principal_sql|delegat|composition|runtime|s4_t|connections|task|slack|mock_chat|identity|webhook|permission|rls|tenant"
  grep -lE "TestClient|build_world|build_connector_catalog|rbac_support" tests/test_*.py ) | grep -v "_live.py$" | sort -u
```

| Run | Result |
|---|---|
| 1, before the final 422 change | 2257 passed, 0 failed (exit 0) |
| 2, after the 422 change | 2256 passed, **2 failed** (exit 1) |
| 3, after fixing both | **2258 passed, 0 failed (exit 0)**, 3 warnings, 23 min 55 s |

The two failures in run 2 were both caused by this work:

1. `test_the_api_refuses_step_level_agent_references_with_a_clear_422`: the generic body removed useful guidance.
   Fixed in code with `PublicValidationError`; the test is unchanged.
2. The new leak test captured no log lines: `alembic/env.py` (imported by other tests) disables existing loggers, so
   its "no secret in the logs" check could have passed on silence. The Slack tests now re-enable loggers and assert
   that expected lines were captured.

Static checks: `ruff check .` clean; `mypy app` clean (242 files). `ruff format --check .` flags one file,
`tools/mutation/stage_1_2d.py`: pre-existing and untouched.

Frontend (from `frontend/`): `vitest run` 67 passed (8 files); `tsc --noEmit`, `eslint src`, `prettier --check src`
clean. Two existing expectations changed with the wording ("Accepted by the email provider" to "Accepted by the
provider"); three tests added for email, chat and phone wording.

## Cases verified (mock Slack)

| Case | Result |
|---|---|
| One signed delivery | one event, one task for the Lead, one delegated child, one proposal |
| Redelivery | no second event, task, proposal or post |
| Bad signature, other app's secret, stale or future timestamp, tampered body | rejected, nothing stored |
| Setup challenge | answered only with a valid signature |
| Bot messages, the connected bot, subtypes, unmentioned channel chatter, other workspace | ignored |
| Before approval, and a direct send without approval | nothing posted (`approval_required`) |
| Approval | bound to tool, agent, connection, send task, workspace, recipient, thread and text; wrong digest and non-owner refused |
| After approval | exactly one `chat.postMessage` with that content; one successful execution record |
| Repeat approval by the same reviewer | returns the record; nothing sent again |
| Slack answers 503 | one attempt, marked outcome unknown, never resent, revision refused |
| No grant, no send permission, or either removed (or revoked) after approval | nothing posted |
| Another tenant, same workspace id | sees nothing, cannot approve, adopt, accept deliveries or send |
| Hostile message text | recipient unchanged, data block not closable, no send tool offered, nothing posted |
| Token and signing secret | absent from responses, logs, prompts, tasks, proposals, execution records; sealed at rest |

Migration downgrade refusal and chat/phone behaviour are covered by `tests/test_pg_mock_chat.py`.

## Limitations

- Request and response formats follow Slack's published documentation, not a live workspace. The pages read do not
  document `bot_id`, `subtype` or `thread_ts` on these two events; handling of them is unconfirmed.
- Direct messages and mentions only. No connect screen: setup is through the API, and the owner builds the event URL
  `/api/v1/webhooks/channels/{tenant_id}/{connection_id}`.
- A reply over 4,000 characters is still offered for approval and then fails as not sent.
- "A newer message arrived" is judged per Slack conversation, so any newer mention in a channel blocks an older
  proposal there.
- Reconnecting with a token for a different workspace leaves the old channel in place; it receives nothing.
- Slack's `Retry-After` is not read. Slack documents no idempotency key.
- Slack expects an answer within 3 seconds; routing runs inside the request and its timing was not measured.
- Review screens were not opened in a browser. The full backend suite was not run.

## Needed before a live Slack test (each needs owner approval)

1. A client-owned Slack app with a bot user: scopes `chat:write`, `im:history`, `app_mentions.read`; events
   `message.im`, `app_mention`; installed in a test workspace.
2. A public HTTPS endpoint for the webhook.
3. Migrations `dl2_0001` and `ck1_0001` on the target database, and a restart of the API and workers on this code.
4. The webhook service identity and credential key configured for that tenant, and a model for drafting.
5. Entry of the bot token and signing secret by the owner, then approval of one real send.
