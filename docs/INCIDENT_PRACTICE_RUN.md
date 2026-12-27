# Incident practice run (S8-T06 / M1)

Status: **Story 1 run and passed 2026-12-27. Stories 2 to 4 still to be practised: the owner asked for the answers.** Staging only, made-up data. About 45 minutes.
It tests the runbook (`docs/INCIDENT_RUNBOOK.md`), not the person. An unclear step is a useful result.

**Who:** the owner reads the runbook and presses every button. The assistant keeps the time and notes, and presses nothing.
**Changes on staging:** one agent stop, one full stop, both undone; one chat message; four audit log lines.
**Cost:** none. The demo client may not use the AI model, so its message fails before any AI call. No email or other message is sent.
**While everything is stopped, no staging client's tasks run.** Keep that under 10 minutes, or the queue alert email arrives (harmless).

## Before you start
- [ ] Open the runbook. Keep the answers at the end of this page closed.
- [ ] Two tabs with the admin account: Studio, and the demo client's workspace (`030dbfe0-3eb0-41c1-b3c7-2fd5f7f3ad5a`).
- [ ] Emergency Controls says "Execution is running", and the demo client shows "Active tasks (0)".

## Story 1, live (about 20 minutes)
> 10:00. A client calls: "Your Lead Agent is writing strange things to us." You do not know why yet.

| # | Do | Expect |
|---|---|---|
| 1 | Write down the time. Find in the runbook what comes first | Section 1, then section 3 |
| 2 | Stop the demo client's **Lead Agent** only. Reason: `practice run` | "Stopped the agent." |
| 3 | Now it may affect other clients. Stop **everything**. Reason: `practice run` | The page says "All execution is stopped." |
| 4 | Demo workspace: open a conversation, send `Reply with one word: ready` | "Waiting for the Lead Agent to pick this up" |
| 5 | Wait 2 minutes | Still waiting: nothing runs |
| 6 | Resume **all execution**. Wait 2 minutes | "Execution is running.", but the message **still waits**: the agent's own stop holds |
| 7 | Resume the **Lead Agent** | The message starts, then fails with "model not allowed" (expected for this client) |
| 8 | Read the audit log with the query in runbook section 7 (it only reads) | `set_agent_stop` twice and `set_execution_stop` twice, each with the reason. Opening a client in Studio adds its own lines |

Write down the time of steps 1, 2, 3 and 7. **Goal: the first stop within 5 minutes of step 1.**

**To undo at any point:** Emergency Controls → resume all execution, then resume the agent. If Studio does not open, stop here and tell the assistant.
**After the run:** "Execution is running", the agent resumed, no active task left.

## Stories 2 to 4, on paper (about 20 minutes)
Press nothing. For each one, say what you would do, in order, using only the runbook.

2. Your laptop is stolen from a cafe. Studio was open and signed in. Your phone is still with you.
3. Someone pasted `SUPABASE_SERVICE_ROLE_KEY` into a group chat an hour ago, then deleted the message.
4. A client writes: "I can see a file that belongs to another company."

## Passed when
- the first stop was made within 5 minutes and everything is running again;
- the right section was found for every story without help;
- every unclear step is corrected in the runbook, and the result is recorded in `docs/evidence/S8-T06.md`.

**Not covered:** suspending the services in Render (tried for the worker in S8-T05), really changing a key, telling real people, production, and anyone but the owner. Section 8 is still empty, so "tell the people" cannot be practised.

---

## Answers (open after each story)
**Story 2 (4B, level 1).** Suspend the API and the worker in Render from another device. Set a new password through "Forgot password?"; that ends every open session.
Then wait 1 hour, because a token the thief already holds works until it expires. **Without these steps an open Studio can renew its session and carry on.**
The authenticator stays, because the phone is safe. If the laptop was also signed in to Render, Supabase, GitHub or email, do 4C too. Read the audit log before resuming.

**Story 3 (4D, level 1).** Deleting the message does not help. Make a new secret key in Supabase, put it in the API service only, wait until it is live, delete the old key.
Key being misused right now: delete it first and accept the outage. Then check the Supabase user list for accounts nobody knows, and the audit log.

**Story 4 (4A, level 1).** Suspend the whole service first. Note both workspace ids, the page and the time; ask for no screenshot. Both clients are told without delay once the facts are known.
CERT-In: within 6 hours of noticing, if it applies (section 6; not yet confirmed by a lawyer). Resume only after a test that failed before the fix passes.

## Notes during the run
Run of 2026-12-27, staging, India time. The owner pressed every button. "Audit" = from the audit log the owner pasted; "seen" = read on the app by the assistant.

| Time | What happened | Unclear or slow |
|---|---|---|
| 17:40 | Story given | |
| 17:42:45 | Full stop, inside the 5-minute goal (audit) | The agent stop was meant to come first |
| 17:44, 17:51 | Two messages sent; both waited until the resume (seen) | "Request received" looked like a fault |
| 18:01:56 | Full resume (audit). Both messages then started and failed: `model not allowed` (seen) | A background Studio tab still showed "stopped" and misled the assistant |
| 18:05:12 | Agent stop (audit), after the assistant gave the two ids | Agent Management was empty, so the ids could not be found there |
| 18:05:42 | Third message: waited 6 minutes while execution was running (seen) | |
| 18:11:24 | Agent resume (audit); the message started at 18:11:39 and failed as expected (seen) | |
| 18:15 | Everything running again (seen). All four actions in the audit log with the reason | Audit times are UTC |

**Result:** both stops and both resumes work on staging, and are logged. The full stop lasted 19 minutes, longer than planned; whether the queue alert email came was not noted.
**Not practised:** stories 2 to 4. **Not shown:** stopping a task that is already running, and a successful answer after a resume.
