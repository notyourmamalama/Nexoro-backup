# S7-T06 and S7-T07: pause an agent, use its computer, hand it back (design, approved 2026-12-31)

**Status: D1 to D5 approved by the owner on 2026-12-31; step 1 (offline build and tests) is done.** Steps 2 to 4 each need
their own approval. It also covers S7-T09 (who did what), because every
action a person takes must be recorded from the first day.

## Goal

From the agent's screen, a person pauses the agent. An owner can then use that computer and hand it back. The agent cannot
act in between, and afterwards it goes on where it was.

## What the code decides for us

1. **The worker does one task at a time, for all clients.** A paused task must let go of the worker, or everyone else waits.
   The approval pause (S4-T17) already does this: the machine is kept, the worker goes on.
2. **After that pause the agent's step starts again from its first turn;** what the model had already seen and said is lost.
   For S7-T07 ("without losing state") the worker must keep the conversation with the machine.
3. **The browser on the desktop only reads.** It opens the client's allowed sites, sends no form and fills no password field
   (SECURITY_PLAN 4.8.1). A person who takes over gets the same browser.

## Decisions

| # | Decision | Recommendation | Why |
|---|---|---|---|
| D1 | How a person uses the computer | **Click on the picture; a new picture comes back.** Typing goes through a text box and a few buttons (Enter, Tab, Backspace, scroll up and down). | Uses the connection we have. It is slow: a picture took 1.1 to 2.9 seconds on the real machine, so expect 2 to 4 seconds per click. A smooth remote screen needs a way into the machine from the internet, which we keep closed. |
| D2 | Who may do it | **Pause and resume: owners and members. Use the computer: owners only,** one person at a time. | Only owners may approve an agent's click today. A member who takes over would get around that. |
| D3 | What a person may do there | **The same limits as the agent:** allowed sites only, no form sent, no password field, no upload or download. No separate approval for an owner's own click. | Opening logins and forms for people means customer passwords and actions on other people's sites. That needs its own design and the director's approval. |
| D4 | If nobody hands it back | **After 15 minutes the task stops and the machine is deleted.** The page shows the time left. The agent never goes on by itself. | The task asks for an explicit hand-back. A waiting machine costs about 4 cents for 15 minutes; the same limit as an approval. |
| D5 | What is recorded | **Who paused, took control, handed back, and each action:** a click with its position, a key, or "typed 12 characters". **Not the text, and no picture.** | Answers "who did this?" without storing what somebody typed. Stored pictures are S7-T05. |

**What D3 means in practice.** Useful for: closing a cookie notice, opening the right link or menu, a search that works by
a plain page address, showing the agent where to go on. **Not possible: signing in, sending a contact form, buying.**

## Flow

1. **Pause.** The panel asks the API, the API asks the worker over the existing signed connection. From then on the agent
   starts no new action. One action already under way ends first; an AI answer that arrives later is thrown away and asked
   for again after the pause. The panel shows "Pausing…" until the task is really paused.
2. The worker keeps the machine and, in its memory, the model conversation. It sets the task to `paused` and is free.
3. **Take control** (owner). The database decides who holds it: the newest control record of the task, read under a lock on
   the task, so two owners at the same moment cannot both get it. The panel shows a coloured frame, "You are in control" and the
   time left. Everyone else who may watch sees the screen and who is in control.
4. **Each action:** the API checks the owner, writes the record, then sends the signed request; no record, no action. The
   worker checks the signature and that the task is still paused, acts, and answers with the new picture.
5. **Hand back** (or **Resume** if nobody took control). The control ends in the same step in which the task is
   queued again; a click under way ends before the agent starts. The agent continues in the same machine with its conversation, is told that a person used the computer, and must
   look at the screen before it may ask for a click.
6. **Stop** is the existing cancel; it also deletes the machine.

## Rules

- **The agent cannot act meanwhile:** its session is closed while paused, as in the approval pause, and every action asks for
  an open one. A test tries it.
- A person's request is signed for its own purpose, for one tenant, task, person and action, for seconds and one use. It
  cannot be used as a look, a live picture or an agent's action.
- Closing the page does not hand back. The same owner can open it again within the time.
- A task that waits for an approval cannot be paused or taken over: decide the approval first.
- Stopping an agent, a client or everything (Nexoro staff) ends a paused session as it ends a running one.
- What a person types into a page is visible to the agent afterwards, and so to the AI provider. The text box says so.
- Everything on the screen stays untrusted content for the agent, also after a person used it.
- Only tasks with a desktop can be paused. Without `NEXORO_SCREEN_VIEW_*` the buttons are not shown.

## Changes

| Where | Change |
|---|---|
| New migration | task status `paused` and until when; event types `task.paused`, `task.resumed`, `control.taken`, `control.action`, `control.returned`. The existing append-only task history stores who and when. No new table. |
| `app/tasks/` | pause, resume and expiry, next to the approval pause; one more allowed attempt per pause, up to the existing 10 |
| `app/execution/runner.py` | pause between two turns; keep the conversation and continue from it |
| `app/sandbox/service.py`, `screen_view.py` | the kept session serves a person too; two new requests: pause and act |
| `app/sandbox/browser_driver.py`, `driver_runtime/engine.py` | scroll and three keys, for people only. **Needs a new build of the desktop image.** |
| `app/api/client/tasks.py` | the routes and their permission checks |
| `frontend`: `live-screen.tsx`, `agent-panel.tsx` | Pause, Take control, Hand back; clicking on the picture; text box, keys, time left |

No new service, dependency or key.

**Tests (offline, free):** pause during an AI answer and during an action; nothing of the agent runs while paused; the
conversation continues without repeating what was done; member, viewer, second owner and other client refused; hand-back while
a click is under way; expiry; stop by staff; worker restart; forged, repeated and wrong-purpose requests; no typed text in
history or log; the database rules on PostgreSQL; the panel in the browser.

## Options not chosen

| Option | Why not |
|---|---|
| The provider's remote screen (VNC) | Smooth, but the browser of the person would connect to the machine itself; ours refuse all public traffic. |
| Keep the worker waiting during the pause | Much less code, but every other client waits for up to 15 minutes. |
| Start the step again after the pause | Less code, but the agent repeats its work and the client pays for it twice; it does not meet S7-T07. |

## Order, each step with its own approval

1. Offline build and tests: free.
2. New desktop image at E2B: a few cents.
3. One live run: one real machine (about 1 cent, limit 19 to 20), a scripted agent, no AI. **The owner takes control on the
   local page,** clicks a link and hands back. It is the evidence for S7-T06, S7-T07 and S7-T09.
4. Staging: the migration, then together with the private service for the worker, once desktops are turned on.

## What this does not solve

- Signing in or sending forms (D3), smooth video, drag and drop, right click.
- **A worker restart loses a paused session** (the task then fails), as for approvals today. A deployment is a restart.
- A machine lives 30 minutes in total. A pause late in a long task, or several pauses, can end sooner than 15 minutes.
- If the action was sent and the answer got lost, the history still shows it: it records what was asked, not that it worked.
- Two workers: the kept session is in one process. A second worker needs a shared record first.
- Clicking on a picture cannot be done with the keyboard alone or a screen reader.
- Pausing tasks without a desktop, and pausing a whole team at once (S7-T08 looks at stop and limits).
