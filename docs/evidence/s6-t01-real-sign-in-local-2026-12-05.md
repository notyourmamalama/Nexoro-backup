# Real sign-in, local run (2026-12-05)

**Setup:** `tools/dev_stack.py --auth supabase --model scripted` against the staging project's authentication only.
Throwaway local database; no staging row read or written; no paid model call. The owner typed their own credentials;
none passed through chat, logs or this file.

| Check | Result |
|---|---|
| Project publishes ES256 signing keys | Pass |
| Owner signs in with email and password, lands on their workspace | Pass (reported by the owner, then seen in the browser) |
| Signed-in task to the Lead Agent: delegation and result; task history; approvals page (empty) | Pass |
| A valid token for a user with no local account | Refused: API logged `user_invalid` (twice, before the successful sign-in; which account was used was not checked) |
| Owner signs out; a protected page then redirects to the sign-in form | Pass |

**Finding (fixed after this run, see below):** sign-out only discarded the session in the browser. It did not call Supabase to end it, so the issued
tokens stayed valid.

**Fix, offline only:** sign-out now also calls Supabase's logout for this session (`frontend/src/lib/auth/session.ts`;
`session.test.ts`, frontend 75 passed). That stops the refresh token; an access token already issued stays valid until
it expires, because the API checks only its signature and expiry. Not yet run against the real project.

**Not shown:** logout or refresh on token expiry, and a second tenant in the browser. The local
membership was seeded by the dev stack from the owner's user id, so this is not hosted onboarding.
