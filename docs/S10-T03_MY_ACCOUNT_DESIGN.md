# S10-T03: My account (DESIGN, 2027-01-02)

**Status: D1 to D5 approved by the owner and built on 2027-01-02. Live on staging since 2027-01-02, with the database change `ac1_0001`.**

## The problem
- People have no name in Nexoro. An approval says "by another owner", and nobody can tell who.
- A password can only be changed with the "forgot password" email. Signing out ends only the session in that browser.
- A stolen owner password is enough to approve emails, connect mailboxes and, since S10-T02, add people. Only staff need a code today.

## The proposal: one page, Settings > My account, for every role
1. **Your name.** Shown on approvals, in task history and on the Team members page.
2. **Change password.** Asks for the current password and the new one. Other sessions of this person are signed out; this one stays.
3. **Sign out everywhere.** Ends every session of this person, this one too, and returns to the sign-in page.
4. **Two-step sign-in for owners.** After the password, a 6-digit code from an authenticator app, as staff have now.

The page also shows the person's email address. Changing it is not part of this task.

## How it works
| Part | How | New? |
|---|---|---|
| Name | In Nexoro's own database, one name per person. People see only the names of those in their own workspace, and of people removed from it, so old history stays readable. 1 to 60 characters, plain text | one migration, two API calls |
| Password, sign out everywhere | The browser asks Supabase directly, as sign-in and password reset do. Nexoro never sees the password | two calls in `session.ts` |
| Two-step for owners | The API rule that protects staff accounts (`require_second_step`) also covers a person acting as **owner** of a workspace. The code and QR screens exist; their text changes from "staff" to "owners" | one check, no new screen |

- **The rule is in the API, not only on the screen.** An owner without the code gets `403 mfa_required` and the page opens the code step.
- Someone who is made an owner sets it up on their next click. Members and viewers see no change.
- **Lost phone:** the steps for staff work for owners too: Nexoro checks who is asking, removes the old authenticator in Supabase, and the owner
  sets up a new one. Someone pretending to have lost a phone is the main risk: `docs/INCIDENT_RUNBOOK.md`, part I of section 4, says how we check.

## What Supabase does (read in its public code on 2027-01-02, not tried)
- Changing the password signs out the person's other sessions. With an authenticator set up, it also needs a session that passed the code.
- It asks for the **current** password only when a project setting says so ("require current password"). An invitation's first password and a
  reset link are exempt. Without the setting, a screen that asks for it protects nothing.
- "Sign out everywhere" stops all sessions from being renewed. **A token already issued works until it expires, 1 hour by default.**
- A working authenticator can be removed only by a session that passed the code.

## Weak points
| Risk | Answer |
|---|---|
| A thief's open session lasts up to 1 hour after "sign out everywhere" | D4: shorten the token life to 15 minutes. The page says how long it can take |
| Someone with the password sets up their own app before the owner does | The owner sets it up in the first session, together with us |
| A person names themselves after a colleague | The Team members page always shows the email address beside the name |
| A fake sign-in page asks for password and code | Not stopped by codes, as for staff. Accepted for now |

## Decisions for the owner
- **D1. Names:** kept in Nexoro's database, one per person, seen only inside their workspaces? Recommended: yes. Without a name the page keeps
  saying "another owner".
- **D2. Two-step sign-in for owners:** (a) required for every owner, or (b) each owner's choice. **Recommended: (a).** It is the smaller and safer
  change. With (b) the API would also have to store who switched it on, and owners who never do stay unprotected. Cost of (a): every owner needs
  an authenticator app. **Once it is live, owners on staging need their phone to sign in.**
- **D3. Changing the password asks for the current one,** by switching on the Supabase setting? Recommended: yes.
- **D4. Token life 15 minutes instead of 1 hour** (a Supabase setting)? Recommended: yes. People notice nothing, because the page renews it by itself.
- **D5. Not now:** changing the email address, a profile picture, a list of devices, two-step for members, recovery codes. Recommended: yes.

## Order
1. Build and test everything here, with the Supabase calls against a stand-in.
2. Commit. **Push only when the phone is available,** because the owner rule works as soon as the API is live.
3. On staging, each with its own approval: the database change (after `wn1_0001` and `tm1_0001`) and the two Supabase settings.
4. The owner tests with a test account: name on an approval, password change, sign out everywhere, code setup, wrong code, lost phone.

## Tests
- API: an owner without the code is refused on every workspace route; with it, accepted; members and viewers are unchanged; a person who owns
  one workspace and is a member of another needs the code only for the first.
- Database: nobody can change another person's name or read names from a workspace they are not in.
- Screens: wrong current password, weak new password, sign-out that Supabase does not confirm.
- The staging test tools that sign in as an owner must send the code too. The local demo already does.

## Result on this computer (2027-01-02)
- Real PostgreSQL: 157 tests in 17 files pass, 13 of them new. The catalog snapshot was regenerated; its difference holds only the additions
  named above. The other PostgreSQL files were not run again.
- All other backend tests: 6,309 pass, 50 skipped (they need a live server or key). 254 web tests, types, style checks and the build pass.
- Browser, with a stand-in for Supabase that asks for real codes: an owner had to set up the code before seeing anything; a wrong code was refused;
  the name appeared in the menu and on the Team members page; a wrong current password and the same password were refused; a failed
  "sign out everywhere" said so and could be tried again. Afterwards the old password was refused and the new one led to the code step, and
  the API refused that owner until the code was given. At 375 px nothing is cut off.
- Names on approvals and in the history of an email are covered by tests only, not clicked through.

## Known limits
- **Tried on staging on 2027-01-02:** the owner switched on the Supabase settings. A client's owner signed in there, and "My account" shows the
  two-step sign-in as on and 15 minutes for other devices. Whether the code was set up at this sign-in (QR code) was not confirmed.
- **Tried there the same day with a client's owner:** a wrong current password was refused and the right one accepted (seen in the browser); this
  browser stayed signed in. "Sign out everywhere" signed out this browser. A second browser (Brave) was signed out within 20 minutes of the
  password change, and the old password was refused. Repeated without a password change: "Sign out everywhere" at 21:40 signed out Brave too. What
  Brave showed is the owner's report. Saving a name was tried with the admin account.
- **Not tried there:** a lost phone.
- **The "require current password" setting must stay on** (Supabase, Authentication, Sign In / Providers, Email). Without it a wrong current password
  is accepted. **This happened on staging on 2027-01-02:** the setting was off although it was believed to be on. The owner switched it on; then a
  wrong one was refused and the right one accepted. Nexoro cannot see the setting, so test it with a wrong password after every setup.
- A name belongs to the person: someone in two workspaces has the same name in both.

## Staging
The database change `ac1_0001` is applied. Without it names cannot be saved and people are shown as before. The rest of the page does not need it.
