# S7-T08: stop, time limit and emergency stop for an agent's desktop (design, 2027-01-01)

**Status: D1 to D5 approved by the owner on 2027-01-01. Built and tested offline the same day
(`docs/evidence/s7-t08-controls-offline-2027-01-01.md`). The live run (D5) followed the same day
(`docs/evidence/s7-t08-live-20270101-run-ab6ab4b6711b/`); the owner marked S7-T08 VERIFIED.**

The task asks: *stop, time limit and emergency stop apply to a session and are enforced server-side.* "Session" is the time one
machine lives for one task.

## What worked before (checked in the code and with a temporary test on 2027-01-01)

| Case | Before |
|---|---|
| A task is cancelled, or staff stop the agent, the client or everything, while the agent works | No further action runs, the result is not recorded, and the machine is deleted when the current call ends. |
| The same while the machine waits for an approval or is paused | The machine is deleted at the worker's next round. |
| The agent works too long in one go | Stopped by the work limit of each start. |
| A person pauses and nobody comes back | The task ends after 15 minutes. |
| The worker dies | The provider deletes the machine 30 minutes after it was made. |

## What was missing

1. **No Stop button.** The server can cancel a task, but no client page offers it. People can only pause.
2. **A person can go on after the emergency stop.** In the test, an owner who had taken over a paused computer could still click,
   and hand it back, after staff had stopped the agent or everything. It ends only at the worker's next round.
3. **"The next round" can be minutes away.** The worker does one task at a time. While it works for one client, nobody deletes
   the stopped machines of the others.
4. **A stopped agent's machine stays until its current call returns.** A question to the model may take up to 90 seconds, longer
   with retries. Nothing is done in that time, but the page stays open.
5. **No limit on the whole session.** Each approval starts the clock again. The test kept one machine for 104 minutes over
   seven approvals. At E2B it would be cut off after 30 minutes, in the middle of anything, and the task would end with a
   technical error.

## Decisions

| | Question | Recommendation | Why |
|---|---|---|---|
| D1 | Who may press Stop, and what does it do? | **Owners and members.** The task and its subtasks end for good and the machine is deleted. The page asks once before. Shown on the task page and beside Pause. | The server already allows exactly these people to cancel. To stop for a moment there is Pause. |
| D2 | How fast is the machine gone? | **Within about 10 seconds,** for Stop and for every staff stop, also during a model call and while the worker is busy with another client. | A small watcher in the worker looks every 5 seconds. Faster would mean more questions to the database for little gain. |
| D3 | How long may one session last? | **25 minutes in total, waiting included.** Then the task ends with a clear message and is not repeated by itself. An approval can wait 15 minutes, or less if the session ends sooner. | E2B cuts at 30 minutes; ours must come first. About 7 cents at most per session. Up to 55 minutes is possible and costs about twice as much. |
| D4 | Does the emergency stop also bind people who took over? | **Yes, at once:** no click, no text, no handing back to the agent. | A stop that an open browser page can ignore is not an emergency stop. |
| D5 | Live proof | **Three short machines, no AI:** one ended by Stop, one by the emergency stop during an action, one by a time limit set to about a minute. | The criterion names three cases. About 3 cents in all, limit 24 to 27. **Own approval when the offline build is done.** |

## How it will work

1. The worker gets one watcher thread. Every 5 seconds it goes through the machines this worker holds, working and waiting.
2. For each it asks: is the task still running or waiting, has staff stopped it, is its time over? If it has to end, the machine
   is deleted at once. The worker's own call then fails, and the existing rules decide the outcome: cancelled, stopped or time over.
3. If the database cannot be reached, the machine stays until its time is over. An outage must not delete everyone's work.
4. The 25 minutes count from the moment the machine is made and are kept with it over approvals and pauses. They are checked
   before each action too, not only by the watcher.
5. Each action of a person, and handing back, first asks for a staff stop, before the action is recorded or sent.
6. Stop uses the cancel route that exists. New in the pages: one button and one question.

No migration, image, setting or dependency. E2B's own 30 minutes stay as the last line, also when the worker is dead.

## Tests

Written first, offline: each of the five gaps; a stop during a model call and during an action; another client's machine stays
untouched; a busy worker; a database outage; the time limit over several approvals; no double deletion, no second record. The
staff stops also against real PostgreSQL. The button in the browser, for an owner, a member and a viewer.

## Not in this task

- Different limits per client or plan, and a Stop for everything a client runs.
- Taking back an action that already reached a website. A stop prevents the next one only.
- Staging: desktops stay off there.
