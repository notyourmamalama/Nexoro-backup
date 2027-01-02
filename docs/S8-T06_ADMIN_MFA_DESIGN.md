# S8-T06 / M4: a second sign-in step for platform admins (DESIGN, 2026-12-26)

Status: **D1 to D3 APPROVED by the owner (2026-12-26). The API rule and the screens are built and tested locally against a stand-in for Supabase. Live on staging, where the owner's four checks passed on 2026-12-27 (`docs/evidence/S8-T06.md`). The lost-phone steps passed too.** Covers AUTH-C9 and ADM-C7 (`docs/SECURITY_PLAN.md`), required before real customer data (RG1).

## The problem
A platform admin can manage every client from Master Studio. Today a stolen password is enough to do so.

## The proposal
After the password, a platform admin types a 6-digit code from an authenticator app on their phone. Supabase already provides this, free on every plan.
Text-message codes are a paid extra, so they are not used. No new package, no database change, no secret stored by Nexoro.

1. **First time:** sign in, scan a QR code with the app, type a code to confirm.
2. **Every sign-in after that:** password, then code.
3. Clients see no change.

## How it is enforced
- Supabase signs the token and marks it `aal2` only after a correct code. Nexoro already verifies that signature and reads the mark (`assurance_level`); it now
  also requires it.
- **In the API, not only on the screen.** An admin account without the second step gets `403` with the code `mfa_required`, so the page knows to ask for it.
- `/api/v1/me` stays open to the password-only session, so the page can tell who is signing in. It returns only the account's id, admin flag and memberships.
- **No off switch.** Setup happens between the browser and Supabase, so an admin who has not set it up yet can still do so when the rule is active.
- This does not weaken AUTH-C3: who is an admin still comes only from the database. The token says only how the person signed in.

## What Supabase does (read in its docs and source code on 2026-12-26; to confirm on staging)
- A password-only session cannot add another authenticator, or remove the working one, once one is set up.
- A correct code signs out the account's other password-only sessions.
- With an authenticator set up, changing the password also needs the code. **So the "forgot password" page must ask for it, or it fails for admins.**

## Weak points and answers
| Risk | Answer |
|---|---|
| Someone with the password sets up THEIR app before the admin does | Every admin sets it up at once. Before production, the owner checks that each admin has exactly the authenticator they set up. |
| Phone lost | Scan the QR code with two devices at setup. Last resort: the owner removes the authenticator in Supabase and the admin sets it up again. The exact steps are written and tried on staging before production. |
| Supabase, Render or GitHub account stolen: this rule does not help | The owner turns on two-step sign-in on those three accounts. |
| A fake sign-in page asks for the password and the code | Not stopped by codes; only passkeys would. Accepted for now. |
| Session copied from an unlocked computer | Not stopped. The session ends when the tab closes. A time limit on the code can be added later. |

## What changes
| Part | Change |
|---|---|
| API | one check (`require_second_step` in `app/api/deps.py`) in front of every guarded route, which reads the verified token's mark for admin accounts only; the `mfa_required` answer. The frozen contract file is unchanged |
| Sign-in page and Studio | the code step, and first-time setup with the QR code |
| Forgot-password page | ask for the code when Supabase requires it |
| Local development sign-in | its test tokens carry the mark, for local use only |
| `tools/staging_load.py` | ask for the code, because it signs in as admin |

**Order:** the API rule and the code screens are committed and pushed together. The API rule must not go live without the code screen, or Studio is locked.

## Tests
- API: every admin route refuses an admin without the code, and with a missing or odd mark; accepts with it; a normal user is still refused; clients are unaffected.
- Screen: first setup, wrong code, right code, forgot password.
- Staging, by the owner: setup, sign-in, wrong code, forgot password, lost phone.

## Decisions for the owner (all as recommended, 2026-12-26)
- **D1. Authenticator app codes** (free)? Recommended: yes.
- **D2. What needs the code?** (a) Master Studio only, or (b) everything an admin account does, including client workspaces it belongs to. Recommended: (b), so
  that an admin's password alone opens nothing.
- **D3. Clients:** leave as they are now, and offer it to client owners later? Recommended: yes.
  **Changed 2027-01-02:** required for every client owner (`docs/S10-T03_MY_ACCOUNT_DESIGN.md`, D2).
