# S6-T07 / S6-T10: plan for one live run

**Status: preparation done on 2026-12-05 (see `S6-T07-live-prep.md`). The live run is NOT approved and has not run.**
Passing it does not make Nexoro production-ready: see "Limits" below.

## The one action
`gmail.send_message` from a **new throwaway Gmail account to itself**.

| Field | Exact value |
|---|---|
| To | the throwaway account's own address (nobody else) |
| Subject | `Nexoro approval check S6-T07` |
| Text | `This is one test email approved from the Nexoro approval inbox. No reply is needed.` |

It is decided on the **Approvals** page. The page shows the payload as JSON (`to`, `subject`, `text`, and `inbox_id`,
which is the sending address). Email replies are approved on a different page, so a reply would not test this one.

## Setup
- Local app on a production build, throwaway PostgreSQL holding every migration up to `rl1_0001`, deleted on stop.
  **No development database migration is needed.**
- Scripted agent that makes exactly one tool call per request. No paid model, no E2B.
- Test sign-in (loopback stand-in, account in `backend/tools/dev_stack_two.py`); no real Supabase account.
- `backend/tools/s6_t07_live.py --live` **blocks everything** from the app except: Google token and revoke calls, Gmail
  profile and message reads (40 at most), and **one** `messages/send` matching the table above after your approval.
- The steps with no page use `backend/tools/s6_t07_live_setup.py` (loopback only; it never connects or decides).

## What you do before the run (I never see or type these)
1. Create the throwaway Google account, with no personal mail.
2. In Google Cloud: create a project and **enable the Gmail API**.
3. Create an OAuth client (web application), redirect URI exactly `http://localhost:3000/oauth/callback`; consent screen
   in testing mode with that account as the only test user; scopes `gmail.readonly`, `gmail.compose`, `gmail.send`.
4. Save `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` and `NEXORO_TEST_ACCOUNT` (the throwaway address), one
   `KEY=value` per line, in `C:\Nexoro-tools\google-test.env`. Never in chat.

During the run you also sign in to Google, give or cancel consent, click Reject / Approve, and remove access.

## Start (me)
- A **new, empty** state folder `C:\Nexoro-tools\t07-state`. Keep it: it holds the one-send claim.
- From `backend`, with `PYTHONPATH=.` and `NEXORO_IT_PG_BIN` set:
  `.venv\Scripts\python.exe tools/s6_t07_live.py --live --settings C:\Nexoro-tools\google-test.env --state-dir C:\Nexoro-tools\t07-state --stop-file C:\Nexoro-tools\t07-stop`
- Web app: preview configuration `prototype-web` (`next start` on 127.0.0.1:3000). The current build is for the
  stand-in sign-in; rebuild before using real sign-in again, or if frontend code changes.
- The whole run is one session: stopping the launcher deletes the database.

Helper below means `.venv\Scripts\python.exe tools/s6_t07_live_setup.py C:\Nexoro-tools\t07-state <command>`.

## Primary acceptance sequence (steps 1-13)

| # | Who | Step | Expected | Task |
|---|---|---|---|---|
| 1 | me | Start launcher and web app | "LIVE Google; guard tripped: False" | |
| 2 | you | Integrations: Connect Gmail, then **cancel** at Google | nothing connected | T10 |
| 3 | you | Connect again and consent | Connected | T10 |
| 4 | me | Helper `setup` (mailbox, send permission, grant, skill) | PASS lines, exit 0 | |
| 5 | me, you | Helper `ask send`; you open Approvals | one pending item, exact To / Subject / Text; nothing sent | T07 |
| 6 | you | **Reject** | task fails; mailbox still empty | T07 |
| 7 | me, you | Helper `ask send`; check the payload; **Approve** | one email arrives and matches; item shows used | T07 |
| 8 | me | Helper `repeat-check <approval id>` | refused; still one email | T07 |
| 9 | me | Helper `ask read` | one read succeeds | T10 |
| 10 | you | In the Google account, remove Nexoro's access | | T10 |
| 11 | me | Helper `rotate` (no button for this) | "Reauthorisation required" on Integrations | T10 |
| 12 | you | **Reconnect** and consent | Connected, warning gone | T10 |
| 13 | you | **Disconnect**; check the Google account | access ended | T10 |

Without step 11 the removed access would not show for about an hour: the current access token has not expired, and a
refused read alone does not mark the connection.

**Never request a second send after step 7.** The helper refuses it; any other way trips the launcher.

## Step 14, optional: live mailbox move
**Needs its own explicit approval.** Not part of passing S6-T07 or S6-T10. After step 13: connect the same account
again, then helper `setup --move-mailbox`. It exercises the `rl1_0001` move against a real account address.

## Pass
- **S6-T07:** steps 5-8 pass. It also needs your acceptance that "changed" (editing) means email and chat replies on
  the review page, which stay shown with a fake provider.
- **S6-T10:** steps 2, 3 and 9-13 pass.

A second connection to one account (checklist item 5 in `S6-T10.md`) is **not** in the live run: the page cannot create
one. It is covered by the fake-Google dry run only.

## Stop conditions
**Refused by the launcher** (it records `tripped` and refuses everything after, also after a restart): another Google
account, wrong OAuth client / grant / redirect, any other Google endpoint, more than 40 reads, a send without a consumed
human approval, another recipient, subject, text or header, a second send.

**Watched by hand** (stop the run): the page shows other content (Reject first), a consent screen with another account or
extra scopes, personal data appears, a code or token appears in any log.

A tripped launcher also blocks Disconnect's revoke call: remove access in the Google account by hand. An unclear send
result is checked in the mailbox by hand and never retried. The network lock covers the Python launcher only, not your
browser or the web server.

## Afterwards
Disconnect, remove access in the Google account, delete the OAuth client and `google-test.env`, stop the launcher
(stop file) and the web app. Evidence records pass or fail only: no address, token, code or message id.

## Limits (not covered, so no production-readiness claim)
- **Hosting and proxy logs are not checked.** The OAuth redirect carries the code in the address. Locally the dev
  request log skips `/oauth/callback` and the page sends `Referrer-Policy: no-referrer`; a real host or proxy log is
  unverified.
- **OAuth least privilege:** the Integrations page asks for all three scopes at once; there is no way to ask for fewer
  there. Google's `gmail.compose` also permits sending; the app's approval gate, not the Google grant, is what limits it.
- Editing ("changed") is shown with a fake provider only. Inbound email push is not configured.
- Real Supabase sign-in and a deployed environment are not part of this run.
