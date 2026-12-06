# S6-T07 and S6-T10: live run with Google (2026-12-06)

Local app on a production build, throwaway PostgreSQL, loopback stand-in sign-in, scripted agent (one tool call per request),
no paid model, no E2B. Google was reached only through `tools/s6_t07_guard.py`. One throwaway Gmail account, the existing
OAuth client (project number `174084500236`). No address, token, code or message id is recorded here. Nothing committed.

## Setup problems found (not product defects)
1. First connect: Google `403 access_denied` (account not a test user of the OAuth app). Test user added in the project that
   owns the client (a first attempt used the wrong project; the client id's number identifies it).
2. Second connect: token exchange answered 200, then the guard's identity lookup (`users/me/profile`) did not return 200, so
   the guard refused (`identity_unverified`) and tripped; the app showed "An external service refused or could not complete
   that request". The status of that call was not logged. After the Gmail API was enabled in the project, the same flow
   passed. The exact status was not observed, so the cause (API disabled) is inferred, not proven.
3. With approval, the `tripped` marker was deleted and `s6_t07_guard.py` now logs the status (no body) of a failed identity
   lookup; the launcher was restarted (new throwaway database, same state folder). 54 guard and helper tests pass.

## S6-T07, steps 5 to 8: PASS
- Step 5: one pending item with exactly the approved payload (To the throwaway account itself, Subject `Nexoro approval check
  S6-T07`, the fixed Text); nothing sent.
- Step 6: owner pressed Reject: task `failed` / `approval_rejected`, no `messages/send` call, no send claim.
- Step 7: second request, owner pressed Approve in the page: task completed, the guard forwarded exactly one
  `messages/send`, the page shows "Approved and used once", and the owner confirmed one email arrived.
- Step 8: `repeat-check` refused approving the used item again; still one send.
- "Changed" applies to email and chat replies on their review page (fake provider): offline only, as the plan states.

## S6-T10, steps 3 and 9 to 13
| Check | Result |
|---|---|
| Real Google consent, connect | PASS (after the setup fixes above) |
| Cancel at Google (step 2) | NOT run as a cancel: the first attempt ended in Google's `access_denied` |
| Read through an agent tool call (step 9) | PASS (one live `messages` read) |
| Access removed in the Google account, forced renewal (step 11) | PASS: renewal refused, Integrations shows "Reauthorisation required — renewing access was refused" with Reconnect; stored connection stayed `active` with the flag |
| Agent tool call with the refused credential | PASS: task failed `unauthorized` after one attempt, not retried |
| Reconnect with the same account (step 12) | PASS by log (token exchange, identity lookup OK); the Connected page was not watched before the disconnect |
| Disconnect (step 13) | PASS: Google's revoke call forwarded, connection `revoked`, page says "Gmail confirmed that access was revoked". The owner did not separately report the Google-account page |
| Callback codes in logs | PASS locally: 0 matches for `code=`, authorization-code and token patterns in the API, web and guard logs |
| Guard | not tripped at the end; one send in total |

## Offline only (not exercised against Google)
- Reconnect refusing a different or unproven Google account (only one account available).
- Disconnect leaving Google access in place when another connection may share the account (the page cannot create one).
- Refused refresh while sending a reply, in sync and in draft reconciliation.
- Hosting or proxy request logs.

## Limits
Throwaway account and OAuth client in testing mode; scripted agent; local app; no production hosting; no push or inbound mail.
The identity guard and approval gate are the tool's, not Google's. Cleanup: no PostgreSQL or Python process, ports 3000,
8000, 8001 free, 21 pre-existing temp folders, `t07-state` kept (it holds the send claim). OAuth client file and
`google-test.env` were not deleted.
