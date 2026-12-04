# S4-T14 Gmail live verification: approval packet (2026-12-01)

Status: PROPOSED. Nothing in this packet has been done. No OAuth, no mailbox access, no provider call, no restart.
Correction to section 4.2 of `milestone3-2026-12-01.md`: it said inbound is Pub/Sub push only. Code and `docs/GMAIL_INTEGRATION.md` also have a safety-net poll (`GmailSync.reconcile_due`, run by the inbound worker, every 10 minutes for a mailbox that has a history cursor). The cursor is set by `users.watch` or a first push, so a watch (which needs a Pub/Sub topic) is still required; a public HTTPS endpoint is needed only to verify PUSH.

## What this would prove (S4-T14: "a user authorises Gmail; mail is pulled into events")
1. The real consent flow stores a sealed credential for the named account in the named tenant, with the granted scopes recorded.
2. One real inbound message becomes exactly one event and one task, routed to the named agent.
3. Pulling again (duplicate) creates no second event or task.
4. After revocation the connection is denied (no further Gmail call, credential gone).
5. Nothing is sent, deleted or modified.

## Two paths (choose one)
- Path 1, pull only (recommended first). Verifies consent, mailbox read, ingestion, deduplication, revocation, by the 10-minute reconcile pull. Needs a Google Cloud project, an OAuth client and a Pub/Sub TOPIC (for `users.watch`), but NO public endpoint and NO push subscription. Result would be recorded as "pull verified; push NOT verified", and S4-T14's criterion ("mail is pulled into events") would be met.
- Path 2, push as well. Adds a public HTTPS endpoint, a push subscription with OIDC, and one real signed Pub/Sub delivery. Needed only if you want Google push proven.

## What I need from you (never through chat: keys, secrets, tokens)
| # | Item |
|---|---|
| 1 | The exact Gmail account (a disposable one you own), listed as a test user on a consent screen in Testing mode |
| 2 | A Google Cloud project with the Gmail API and Cloud Pub/Sub API enabled, an OAuth client (Web) whose redirect URI equals the local stack's callback, and a topic `projects/<p>/topics/<t>` with `gmail-api-push@system.gserviceaccount.com` as Publisher |
| 3 | You set `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI` and `NEXORO_GMAIL_TOPIC` in your own shell for the disposable stack. The three push variables are all-or-nothing in the code, so audience and service account get placeholder values in Path 1 (to be confirmed at launch) |
| 4 | You perform the OAuth consent in your browser (I cannot and will not click consent) |
| 5 | One message in that mailbox that you send yourself from another account beforehand (name the sender), or separate approval for one inbound email to the account naming the sender; Nexoro sends nothing |
| 6 | Approval to launch a NEW disposable stack (throwaway PostgreSQL cluster, scripted model, no paid call, same safe launcher as Milestone 2). The real dev database and the real Agent Identity connection stay untouched |

## Named targets (to fill in)
Account: ____________  Tenant: the disposable stack's demo tenant (id will be recorded)  Agent: the seeded Research Agent (receives the inbound task)  Scope requested: `gmail.readonly` ONLY (no compose, no send); mailbox adopted with `can_send=false`; no send tool granted.

## Expected external calls (a limiter will count them; anything outside this list is refused)
| Call | Count | Kind |
|---|---|---|
| Google OAuth token exchange | 1 | auth, no mailbox access |
| `users.getProfile` (address check on adoption) | 1 | read |
| `users.watch` on INBOX with the topic | 1 | EXTERNAL STATE CHANGE (expires within 7 days; ends sooner if you stop it or revoke) |
| `users.history.list` | 2 (first pull, duplicate re-pull) | read |
| `users.messages.get` | up to 2 (first pull; the duplicate pull may refetch, deduplicated by event key `gmail:<message id>`) | read |
| Token refresh | 0 to 1 | auth |
| Google revoke endpoint (revocation test) | 1 | invalidates the disposable token; your account itself is unchanged |
Total mailbox reads: 4 to 5 (getProfile, 2 history, up to 2 get). No `messages.send`, `drafts.*`, `modify`, `trash`, `delete`. Path 2 adds one inbound Pub/Sub delivery to your endpoint and the subscription setup in your project.

## Sequence and abort rules
1. Launch the disposable stack with the limiter (allow-list above, counting, refusing everything else).
2. You consent; I verify the connection row (account, tenant, scopes, sealed credential, no secret in logs).
3. Adopt the mailbox, run the watch, wait for the reconcile pull (up to 10 minutes) or trigger the existing pull route; verify one event and one task for the named agent.
4. Trigger the duplicate pull; verify no new event or task.
5. Revoke through Nexoro; verify credential gone and the next call denied with no Gmail request.
6. Save the limiter log, the database facts and the call counts to `docs/evidence/`; mark S4-T14 VERIFIED only if every item above holds.
Abort if: a call outside the list is attempted, a second watch or send tool appears, the account differs, the inbound message is not the one named, or more than one task appears.
Cost: none from models (scripted); Google APIs are free at this volume. Rollback: revoke the connection in Nexoro, remove the app's access at myaccount.google.com, delete the topic; the Nexoro data lives only in the throwaway database.

## Not claimed even if everything passes (Path 1)
Google push delivery and its OIDC verification live; long-running behaviour (watch renewal, 7-day Testing-mode token expiry); the model processing the inbound task (scripted); anything about mailboxes other than the one named.
