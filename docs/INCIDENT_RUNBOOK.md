# Incident runbook (S8-T06 / M1)

Status: **DRAFT, 2026-12-27. Stops practised on staging 2026-12-27, paper stories not yet; section 9 lists what is missing.** Covers AUD-C6 and AUD-T5 (`docs/SECURITY_PLAN.md`).
Written for STAGING. Before the first real client: fill in section 8, repeat it for production, and have a qualified person review section 6.

An incident is anything that may expose a client's data, let someone in who should not be, send something nobody approved, or stop the service.
**If unsure, treat it as one. A needless stop costs a few failed tasks.**

## 1. First 15 minutes
1. **Write down the time** you noticed it. Legal deadlines count from here.
2. **Stop the harm.** Pick from section 3. Do not look for the cause first.
3. **Do not delete anything**: no tasks, users, logs or messages. They are the evidence.
4. **Start a log** (section 7): time, what you saw, what you did. Never write a password, key or client text in it.
5. **Set the level** (section 2) and tell the people in section 8.

## 2. How serious is it?
| Level | Examples | Act |
|---|---|---|
| **1 Critical** | One client can see another's data; a stolen admin account, key or database copy; messages sent without approval | At once, any hour |
| **2 High** | One client's account or mailbox misused; service down for everyone; tasks lost | Within 1 hour |
| **3 Low** | One failed task type, slow answers, an alert that cleared | Same working day |

A level 3 that may involve personal data is a level 1 until shown otherwise.

## 3. Stop it
Use the smallest stop that surely covers the problem. In doubt, the larger one.

| Stop | Where | What it does | What it does NOT do |
|---|---|---|---|
| One agent | Studio → Emergency Controls → One agent. Needs two ids, see below | Its running tasks fail now; its queued tasks wait | Other agents carry on |
| One client | Studio → Emergency Controls → One client workspace | The client loses access; its running tasks fail now | Does not cancel access at Google, Slack etc. |
| Everything | Studio → Emergency Controls → All execution, every client | No new task starts; each running task stops at its next step; incoming messages are kept and wait | People can still sign in and read. A request already sent to an AI or email provider is not called back |
| **Whole service** | Render → `nexoro-staging-api` and `nexoro-staging-worker` → Suspend | Nobody can use Nexoro, staff included | Data stays in Supabase. Google, Slack and other keys stay valid |

- **Ids not at hand? Stop everything: that needs no id.** To find them: Studio → Client Workspaces → open the client by its workspace id → copy the agent's id from its AI workforce tab.
  Agent Management stays empty until the client has been opened in that browser.
- **Reload Studio before you trust what it shows.** A tab left in the background can show an old state.
- Studio asks for a reason and writes it to the audit log. Stopped tasks stay failed after a resume; a person starts them again. After a client is resumed, its waiting tasks can take up to 5 minutes to start.
- **Studio not opening, or an admin account may be stolen: go straight to "Whole service".** It needs only the Render account.
- Suspending the worker makes the worker alert email arrive after about 15 minutes. That is expected.

## 4. What to do for each kind

### A. A client may have seen another client's data (level 1)
1. Suspend the whole service.
2. Note both workspace ids, the page, the time and who reported it. Ask for no screenshot of the other client's data by email or chat.
3. Find the cause and prove the fix with a test that failed before it. Only then resume.
4. Section 6: this is a personal data breach unless shown otherwise.

### B. An admin account may be stolen (level 1)
1. Suspend the API and the worker. **A token already issued works until it expires (1 hour by default)**, so changing the password alone is not enough.
2. The admin sets a new password at once: Studio sign-in page → **Forgot password?** → the link in the email. It works while the API is suspended and ends every open session.
   Mailbox stolen too, or the admin cannot be reached: Supabase → Authentication → Users → the admin → **Ban user** instead. The Supabase page has no button that sets a password.
3. Only if the thief may also have the phone or the authenticator app: section 5.
4. Wait until every old token has expired: 1 hour after step 2. Then resume the API.
5. The admin signs in (and sets up a new code after section 5). Read the audit log (section 7) for everything done under that account.

### C. The Supabase, Render, GitHub or email account is stolen (level 1)
1. From a clean computer: change the password, sign out all sessions, check two-step sign-in and the recovery email and phone.
2. Assume every secret that account could show is leaked, and go to D. Render shows all of Nexoro's keys. Supabase can reach all data. GitHub can change the code.
3. GitHub: check recent commits, access keys and who has access before the next deploy.

### D. A key or password leaked (level 1)
**Replace it; deleting the message or commit is not enough.** Make the new one, put it in Render, wait until the service is live, then cancel the old one.
If it is being misused right now, cancel the old one first and accept the outage. Enter secrets only in Render, Supabase or a hidden prompt.

| Leaked | Replace it | Also |
|---|---|---|
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase → Settings → API Keys: new secret key; put it in the API service only; delete the old one | It can create and delete any sign-in user: check the user list |
| Database password (`DATABASE_ADMIN_URL`) | Supabase → Database settings: reset password; update Render and `backend/.env.staging` | Reaches ALL data: treat as A |
| `NEXORO_APP_DB_PASSWORD` | **No practised steps yet** (section 9). Suspend the service first | Same database |
| `NEXORO_PRINCIPAL_KEY`, `NEXORO_DISPATCHER_KEY` | `python -m app.db.context_keys` (its help text has the options; `--key dispatcher` for the second one): take the old pair out of `backend/.env.staging`, `generate`, `load`; new id and key into Render; then `retire` and `revoke` the old id | Signs who may see which client: suspend the service first |
| `NEXORO_CREDENTIAL_KEY` | `docs/S8-T08_KEY_SAFEKEEPING_DESIGN.md`, "Changing the key". **The re-lock tool is not built.** | If a database copy is out too, every connected account must be cancelled at its provider and connected again |
| AI provider or other service key | New key at the provider, into Render, then delete the old one | Check the provider's usage page for spending |
| Supabase sign-in signing key | Supabase → JWT signing keys: rotate, then revoke the old one | Revoking makes old tokens useless. Nexoro may trust the old key for up to 10 more minutes; restart the API to end that |
| Alert ping address | New check address at Healthchecks.io, into the worker | It can only fake or hide an alert |

### E. A client's mailbox or connected account is misused (level 2; level 1 if messages went out)
1. Suspend the client.
2. **Cancel Nexoro's access at the provider** (Google, Slack, AgentMail). Suspending does not do this, and for keys "Disconnect" in Nexoro only deletes our copy.
3. List what was sent and to whom from the client's Replies and the provider's own sent folder.
4. Resume, connect again with a new key, and give agents access again one at a time.

### F. An agent did something wrong or was tricked by a message (level 2; level 1 if data left)
1. Stop the agent. If other clients' agents could be tricked the same way, stop everything.
2. Keep the task id and the message that caused it. Do not run the task again "to see".
3. Check which tools and accounts the agent could use, and what it did use (Studio → Agent Activity).
4. Remove the permission it did not need before you resume it.

### G. The service is down or data is lost (level 2)
1. Look at the alert email, Render's service page and logs, then the Render and Supabase status pages.
2. Worker down: restart it in Render. Waiting tasks are kept. A bad deploy: roll back to the last good one in Render, unless it included a database change.
3. Data lost: stop everything first, so nothing new is written. Restore into a NEW project, never over the old one (`docs/evidence/S8-T08.md`).
   Work done since the last backup is lost, and staging backups are made by hand today.

### H. Lost phone, admin locked out (level 3; use B if the phone may be in someone's hands unlocked)
1. Use the second device that scanned the QR code.
2. No second device: check who is asking by a phone call to a known number, then section 5.

### I. A client's owner says the phone is lost (level 3 once checked; B if the phone may be in someone's hands unlocked)
Anyone can claim this, so check first. **A call, email or chat that comes in proves nothing, whoever it seems to be.**
1. Call the owner back on the phone number in the signed contract, never on a number given in the request.
2. If nobody confirms on that number, remove nothing. Ask another owner of the same workspace, also by calling a number from the contract.
3. Once confirmed: section 5 for that account. Write who called whom, when and on which number in the log.
4. Stay on the call until the owner has set up the new code. Until then the password alone is enough to set one up.

## 5. Remove an admin's authenticator (tried on staging 2026-12-27: worked)
Until the new code is set up, anyone with the password can set up their own. **Only for a confirmed person, and do all steps in one go.**
1. Supabase → Authentication → Users → the admin → the button that removes the MFA factors. Not delete, not ban.
2. If the account may be stolen, do section 4, B first: removing the factors does not sign anyone out.
3. In the authenticator app, delete **every** old Nexoro entry for this account. They look the same as the new one and their codes are refused.
4. Open ONE private window, sign in, and scan the new QR code, with two devices if possible. Do not refresh: each new setup page cancels the QR code before it.
5. Type the code the app shows now. Then sign out and in once: only the code is asked for.

"That code was not accepted" again and again: start again from step 3, and check that the phone sets its time automatically.
A session that was already open may keep working until its token expires (not checked). If that matters, suspend the API first (section 4, B).

## 6. Who must be told
**This is a starting point, not legal advice. A qualified person must confirm which rules apply to Nexoro and its clients before real customer data.**

| Who | When | State |
|---|---|---|
| The affected client | Without delay, once the facts below are known. Do not wait for the cause | Our rule |
| CERT-In (India) | **Within 6 hours** of noticing a listed cyber incident. It also asks for 180 days of logs, kept in India | In force since June 2022; confirm that it applies |
| Data Protection Board (India) and affected people | Without delay; details to the Board within 72 hours | Rule 7 is reported to start in May 2027; confirm the date |
| EU regulator, if EU people are affected | The client (as controller) within 72 hours; Nexoro (as processor) tells the client without delay | GDPR Article 33; confirm |

**Say:** what happened, when, whose and what kind of data, what we did, what they should do, when they hear from us next.
**Do not say:** guesses, blame, other clients' names, or "no data was affected" unless it was checked.

> On [date, time] we found [what happened]. It affects [which data] in your Nexoro workspace. We [what was stopped] at [time].
> Please [what to do now]. We do not yet know [open question] and will write again by [time].

Sources: [CERT-In directions, government note](https://pib.gov.in/PressReleasePage.aspx?PRID=1820904), [Linklaters on CERT-In](https://www.linklaters.com/en/insights/blogs/digilinks/2022/may/india-new-and-onerous-cyber-security-framework-and-breach-reporting-obligations),
[DSCI on the DPDP Rules](https://www.dsci.in/files/content/knowledge-centre/2025/Insight-Brief-on-DPDP-Rules.pdf), [GDPR Article 33](https://gdpr-info.eu/art-33-gdpr/). Read 2026-12-27; the first three through search summaries only.

## 7. Find out, recover, learn
**Where to look**
- **What staff did:** Supabase SQL editor, read-only: `SELECT at, admin_user_id, function, detail FROM nexoro.audit_logs ORDER BY at DESC LIMIT 100;` Times are UTC: add 5:30 for India.
- **What agents did:** Studio → Agent Activity, and the client's own Tasks and Replies.
- **Who signed in:** Supabase → Logs → Auth. **What the service did:** Render → Logs. Both are kept for a limited time, so **export them on the first day**.

**Before you resume:** the cause is known or cut off; leaked secrets are replaced; a test shows the fix; one test client works; then resume one client, then all.

**Within 5 days,** write `docs/incidents/YYYY-MM-DD.md`: what happened, times (noticed, stopped, told, resumed), who was affected, the cause, what worked, and what changes, each with a person and a date.

**Log line:** `time | what I saw or did | who | next`

## 8. Contacts (owner fills in; keep a copy outside Nexoro, Render and Supabase)
No password or recovery code here.

| Role | Name | How to reach |
|---|---|---|
| Incident lead (decides and stops) | | |
| Second person, if the lead cannot be reached | | |
| Legal or privacy adviser | | |
| Each client's contact | kept with the client's contract | |
| Supabase, Render, GitHub support | through each dashboard | |

## 9. Known gaps
| Gap | Needed before |
|---|---|
| Practice run (section 10): the live part passed 2026-12-27; the three paper stories were explained, not practised | First real client |
| A list of workspace ids, kept with the contacts. Studio cannot list clients by name | First real client |
| Contacts, second person, legal review of section 6 | First real client |
| **No way to take admin rights away in Nexoro.** Today: ban the person in Supabase | A second admin |
| Practised steps for changing `NEXORO_APP_DB_PASSWORD` | First real client |
| Re-lock tool for the credential key | First real client |
| Logs kept long enough. Render and Supabase keep them for a limited time and nothing exports them | First real client |
| Automatic backups (S8-T10) | First real client |

## 10. Practice run (about 45 minutes, staging, synthetic data)
Exact steps and answers: `docs/INCIDENT_PRACTICE_RUN.md`.
Read each story aloud, follow this runbook, and write down the time and every place where it was unclear. Only story 1 presses real buttons.
1. **Live:** an agent sends odd replies. Stop the agent, then everything, check that a new task waits, resume, find both actions in the audit log.
2. **On paper:** your laptop with Studio open is stolen. What is first? How long can the thief still act?
3. **On paper:** the service-role key was pasted into a chat. Which steps, in which order?
4. **On paper:** a client says they see someone else's file. Who is told, and by when?

Passed when every step was found without help, and each unclear step was corrected here. Record it in `docs/evidence/S8-T06.md`.
