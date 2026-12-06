# S6-T07 / S6-T10: preparation for the live run (2026-12-05)

Local only. No Google, no email, no paid model, no E2B, no development or production database. Nothing committed.
**The live run has not started.** No tracker status changed.

## Added
- `backend/tools/s6_t07_live_setup.py`: `setup`, `ask send|read`, `status`, `rotate`, `repeat-check`. Reuses the dry
  run's `Owner`. It refuses a second `setup` (without `--move-mailbox`), a second send request once the send claim
  exists, and repeating an approval that was not used.
- `backend/tests/test_s6_t07_live_setup.py` (those refusals).
- `backend/tools/s6_t07_dry_run.py`: task title says "check", not "dry run".
- `S6-T07-live-plan.md` rewritten (Gmail API step, helper, forced renewal, steps 1-13, optional step 14, limits).

## Checks
| Check | Result |
|---|---|
| Helper and launcher guard tests | 54 passed; ruff clean |
| Fake-Google dry run `main` | 0 failed |
| Fake-Google dry run `refusals` (other account, other recipient) | 0 failed |
| Fake-Google dry run `unclear` (no second send) | 0 failed |
| Throwaway database (read-only query) | at `rl1_0001`; `relink_mailbox` is SECURITY DEFINER owned by `nexoro_auth_definer`; both relink triggers present |
| Production web build with stand-in fonts and a blocked proxy | succeeded |

## Browser rehearsal (fake Google, built-in browser): passed
Connect (API: a fake has no consent page), helper setup, Approvals showed the exact payload with nothing sent, Reject
in the page, ask again, Approve in the page, one fake email, shown "Approved and used once", repeat refused (409), one
read, access removed + `rotate` showed "Reauthorisation required", reconnect (API), Disconnect in the page showed
"access was revoked". Guard not tripped. Reloaded pages called only `localhost:3000` and `127.0.0.1:8000`.

Not exercised: Connect and Reconnect **buttons** (they leave for Google) and the real consent screen.

## Observations
- The browser console held 2 failures of status 400 and about 40 of status 404 from earlier page loads. Their addresses
  were no longer available. Reloading the workspace, Approvals, Integrations and a task page produced none and added no
  new console errors. Cause not established.
- The stack log held two `ConnectionResetError` traces from asyncio on Windows (a client closing a connection).
- Every temporary folder present before is present after, and no new one remains; no server left running.

## Uncommitted files: secret and artifact review
Pattern scan of 98 changed and 143 untracked files (keys, tokens, JWTs, database URLs with passwords, SCRAM
verifiers, emails, project hosts, phone numbers). **No real credential found.** A pattern scan can miss a secret.

| Files | Finding |
|---|---|
| `backend/definations.json`, `definitions_2.json/.sql`, `definitions_3.json/.raw.json/.sql` | database function definitions and the query that read them; no secret pattern. Look like leftovers (one name is misspelled) |
| `backend/ds1_verify.sql` | one read-only catalog query for the `nexoro-test` project; no secret pattern |
| `backend/ds1_result.json` | empty file (0 bytes); leftover |
| `backend/app/db/migrate.py.recovery-copy` | older copy of `migrate.py`; leftover, would not belong in a commit |
| test and tool files | matches are made-up test passwords, keys, phone numbers and addresses |
| `docs/PROJECT_STAGES.md`, `docs/evidence/s4-t19a-live-approval-packet-2026-12-04.md`, `frontend/src/lib/api/reply-view.test.ts` | contain `agent-identity.dev` addresses; decide whether those may be committed |
| 42 `.jpg` screenshots under `docs/evidence/stage6-*` | **not checked**: images cannot be pattern-scanned |

Nothing was deleted, moved or committed.

## Blockers before a live run
1. The throwaway Google account, Google Cloud project with the Gmail API, OAuth client and
   `C:\Nexoro-tools\google-test.env` (absent on 2026-12-05).
2. Explicit approval for the live run (Google connection and one real email).
3. Step 14 only: its own approval.

## Left as found (not in this step's scope)
- `S6-T10.md` header still says "IN PROGRESS" / OAuth cannot connect.
- The tracker's pending-migration list omits `rl1_0001`, states an old HEAD, and S6-T07 does not cite the dry run.
