# S4-T14 Tier 1: Gmail verification against a local mock (2026-12-02)

No Google Cloud Console, OAuth, Gmail, Pub/Sub, mailbox or provider call. No stack launch, restart, commit or deploy. No application code or dependency changed. Branch `prototype/investor-preview`, HEAD `aded2cb`.
**Result: mock verification only. S4-T14 stays IMPLEMENTED — UNVERIFIED.**

## What the connector actually uses (from `app/connectors/gmail.py`, `app/comms/gmail_sync.py`)
| Area | Used |
|---|---|
| OAuth | `accounts.google.com/o/oauth2/v2/auth` (code + PKCE S256, `access_type=offline`, `prompt=consent`, single-use state); `POST oauth2.googleapis.com/token` (`authorization_code` with `code_verifier`, and `refresh_token`); `POST oauth2.googleapis.com/revoke` |
| Adopt and baseline | `GET users/me/profile` (`emailAddress`, `historyId`); `POST users/me/watch` (`topicName`, `labelIds=[INBOX]`; reads `historyId`, `expiration`) |
| Pull | `GET users/me/history` (`startHistoryId`, `historyTypes=messageAdded`, `labelId=INBOX`, `maxResults=100`, `pageToken`; reads `history[].id`, `messagesAdded[].message.id/labelIds`, `historyId`, `nextPageToken`; 404 means resync) |
| Message | `GET users/me/messages/{id}?format=full` (`id`, `threadId`, `internalDate`, `snippet`, `payload.headers` From/Subject/Message-ID, first `text/plain` body, base64url) |
| Resync | `GET users/me/messages?q=in:inbox after:<epoch>` |
| Tools | `messages` list/get, `drafts`, `messages/send` (not used by Path 1) |
| Push | Pub/Sub POST with a Google OIDC token (not part of Tier 1) |

## Mock options evaluated
No specific third-party mock was named in this conversation, so none was evaluated, and no claim is made about any.
- Existing infrastructure (chosen): `FakeGmail` (`tests/test_gmail_inbound.py`) over `httpx.MockTransport`, injected through the connector's own `transport` argument. It serves token, profile, watch, history pages, messages get and list, and send, so every endpoint above except revoke (which the connector ignores the status of) is answered. No dependency, no production change.
- A standalone mock HTTP server: NOT usable by a launched stack without a code change. The Google URLs are module constants, and the production catalog builds `GmailProvider(gmail.load_config(environ))` with the real transport; only an in-process caller can inject another. So the mock cannot sit behind a running Nexoro stack, and Tier 1 therefore runs in-process.

## New tests: `tests/test_pg_gmail_mock.py` (PostgreSQL 17, throwaway cluster)
Production code: connector, connection service, mailbox adoption, `GmailSync`, `InboundWorker`, inbound router, tool executor, PostgreSQL repositories. Only Google (HTTP) is doubled; the sync clock is advanced past the 10-minute quiet period.

| Node | Outcome | Proves |
|---|---|---|
| `test_mock_oauth_uses_pkce_and_stores_only_a_sealed_credential` | PASSED | PKCE S256, offline access, read-only scope; exchange sends `code_verifier`; one credential row with no plaintext token; one watch; no send |
| `test_mock_one_message_becomes_one_event_and_one_task_and_a_repull_adds_nothing` | PASSED | history parameters; sender, subject, body parsed; one event `gmail:m1`, one task for the assigned agent with an empty tool scope; a second report of the same message is fetched again and adds no event or task |
| `test_mock_a_revoked_connection_imports_nothing_and_is_denied` | PASSED | revoke calls the revoke URL, deletes the credential; the next poll makes no Google request, stores nothing |
| `test_mock_an_agent_without_a_grant_is_denied_and_google_is_not_called` | PASSED | executor: `denied / connection_not_granted`, no request |
| `test_mock_an_unassigned_mailbox_stores_the_event_but_creates_no_task` | PASSED | event stored, `no_assignment`, no task |
| `test_mock_two_tenants_never_see_or_use_each_others_mail` | PASSED | separate events and tasks; B's sync ignores A's connection; B cannot name it or list its events |

Run (from `backend/`): `NEXORO_IT_PG_BIN=<pg17 bin> .venv/Scripts/python -m pytest tests/test_pg_gmail_mock.py tests/test_gmail.py tests/test_gmail_inbound.py tests/test_email_hardening.py -v -p no:cacheprovider`: **65 passed**, 0 failed, 0 skipped (2 warnings). Ruff clean; mypy clean (238 files).
Already covered by those existing files and re-run: token refresh before expiry, provider failure codes, history paging and expired-history resync, reconcile timing, expired connection.

## What the mock does NOT prove
- Real OAuth: consent screen, test-user rules, redirect registration, granted-versus-requested scopes, refresh-token issuance, 7-day Testing-mode expiry, real revocation.
- Real Gmail API: response shapes, history ids and paging as Google returns them, label behaviour, multipart or HTML-only mail beyond the plain-text path, quotas, errors. The mock does not check the client secret, PKCE verifier, Authorization header or query parameters; those assertions are only what the tests state.
- Real `users.watch` and any Pub/Sub delivery or OIDC verification.
- The production composition for the worker (`build_inbound_worker` needs the three push variables and webhook service identities); the test composes `InboundWorker` directly.
- A model processing the created task; it is only queued.
- Refresh on PostgreSQL (covered offline in memory only).

## Remaining for S4-T14 VERIFIED
The bounded real-Gmail confirmation in `milestone3-s4-t14-approval-packet-2026-12-01.md` (Path 1), with the owner's account, project, topic, consent and approval.

## Owner decision, 2026-12-02 (supersedes the "Result" line and the "Remaining" section above, which record the state before it)

The owner set the acceptance scope of S4-T14 for this milestone to the local mock and directed: **VERIFIED — local-mock scope**. The bounded real-Gmail run is not required for this milestone.
What was verified: the existing `FakeGmail` double exercised the connector through its `transport` argument, and the PostgreSQL tests verified the pull-to-task behaviour.
Live Google integration was NOT verified. Untested limitations (not blockers for this scope): real OAuth, live Gmail API behaviour, Pub/Sub (including `users.watch` and push), the production inbound-worker builder, and a model executing the created task.
