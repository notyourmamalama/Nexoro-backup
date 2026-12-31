# S7-T03: watching an agent's screen live (design, proposed 2026-12-30)

**Status: D1 to D4 approved by the owner on 2026-12-30. Built and tested offline the same day. Live run on one
real machine on 2026-12-31, VERIFIED by the owner. Not on staging.** The panel's layout follows the owner's drawing of the same day (below).

## Goal

A person of the client's team clicks an agent's mascot and sees, in the panel that opens, what is on that agent's
screen while it works. Another client never can. Looking changes nothing.

## Decisions

| # | Decision | Recommendation | Why |
|---|---|---|---|
| D1 | How the screen reaches the page | **A new picture about every 3 seconds**, over the connection S4-T17 already built (page → API → worker → machine). | No new service, dependency or key. Real video (options below) would need a way into the machine from the internet, which we keep closed. |
| D2 | Who may watch | **Owners and members of that workspace.** Not viewers, not other clients, not Nexoro staff. | A screen can show more than a task's result does. Viewers can be added later; taking a right away is harder. |
| D3 | What is kept | **Nothing is recorded.** The worker holds only the newest picture, in memory, for at most 2 seconds, so several people can watch. | Same rule as S4-T17. Stored pictures are S7-T05 and need their own retention decision. |
| D4 | While the agent waits for an approval | The panel shows **a link to the approval**, not a live picture. | The approval page shows the exact screen the decision is about. Two pages asking for pictures at once would get in each other's way. |

## Options for D1

| Option | Verdict |
|---|---|
| **Pictures every ~3 s through the existing connection** | **Recommended.** Not smooth video, and movements between two pictures are not seen. |
| The provider's own video stream (VNC in the browser) | Rejected for now. The page would connect to the machine itself; ours refuse all public traffic (`allow_public_traffic: False`). It also adds a remote-control program to the image and a second access secret. |
| Our own video (WebRTC, or a stream the worker sends) | Rejected for now: a new service and dependency for a smoother picture. Look again if S7-T06 (a person takes over) needs it. |

## Flow

1. The panel opens for an agent whose current task is running and uses a desktop. It asks the API:
   `GET .../tenants/{tenant}/tasks/{task}/screen`.
2. The API checks: signed in, owner or member of that tenant, and the task is that tenant's, is running and has
   `computer.*` tools. Another tenant's task answers 404, as everywhere.
3. The API sends the worker the existing signed, single-use, seconds-long request, signed for a **different purpose**
   (`live`) than an approval look, so neither can be used as the other.
4. The worker finds the running session of exactly that tenant and task, and answers with the newest picture if it is
   under 2 seconds old, else takes a new one. It is encrypted for that one request, as today.
5. The page swaps the picture and asks again 3 seconds after the answer. It stops when the panel closes, the browser tab
   is hidden or the task ends.

## Rules

- **Look only.** The request carries no action. It cannot extend, pause, resume or approve anything.
- **The agent comes first.** The machine does one thing at a time. While the agent acts, no picture is requested (the page
  keeps the last one); a look that has begun delays the agent by the time of one picture, at most once in 2 seconds
  however many people watch.
- **A look never counts as the agent's look.** The screen the model must have seen before a click is kept in the worker's
  session and only the agent's own screenshot sets it. A test proves it.
- The machine shows a picture only while the page is one the client allowed (existing rule). Then the panel says the
  screen cannot be shown.
- `Cache-Control: no-store`; no picture in a log, error or database; shown as PNG only.
- Off unless the S4-T17 settings (`NEXORO_SCREEN_VIEW_*`) are present. Off means the place of the screen says
  that screens are not switched on.

## Changes

| Where | Change |
|---|---|
| `app/sandbox/service.py`, `environment.py` | `watch(tenant, task)`: the running session, the 2-second picture, "agent first" |
| `app/sandbox/screen_view.py` | the second purpose on the same listener and client |
| `app/api/client/tasks.py`, `app/tasks/service.py` | the route and its permission check (and the route coverage test) |
| `frontend/src/components/agent-panel.tsx`, `live-screen.tsx` | the full-screen panel and the screen in it; the mascot already opens it |
| `frontend/src/components/chat.tsx`, `agent-chat.tsx` | the chat of the conversation page as a component, and the newest one with this agent |
| `frontend/src/lib/api/tasks.ts` | read the picture; the task's tools, which the API already returns |

No migration, no new image, no new dependency, no new setting.

**Layout (owner's drawing, 2026-12-30):** close at the top left; info and settings on the left; name and mascot at the
top with arrows to the previous and next agent; the screen in the middle; the chat with that agent on the right. The
arrows go round the whole office with a slide (a soft fade where the person's device asks for less motion). The chat uses
the existing conversation routes, for any agent, and never opens a conversation about a customer.

**Tests (offline, free):** owner and member see it; viewer, other tenant, signed-out, finished, waiting and desktop-less
tasks do not; an approval request cannot be used to watch or the reverse; expired, repeated and forged requests; two
people share one picture; no look while the agent acts; the agent's clicks still need its own look; nothing in logs or
storage; a browser check of the panel with a scripted machine.

## Cost

Watching starts no machine and calls no model. A picture was 20 to 71 KB in the S7-T01 live run (the limit is 600 KB), so
one person watching uses roughly 25 to 85 MB an hour of the hosting's data allowance.

## Order

1. Offline build and tests: free.
2. One live run: one real machine (about 3 cents, limit 18 → 19), scripted steps, no AI model. It measures how long one
   picture takes and shows that a second client is refused. Own approval.
3. Staging: together with S4-T17's switch of the worker to a private service, once desktops are turned on. Own approval.

## What this does not solve

- Smooth video, sound, or seeing what happened between two pictures.
- A person cannot act on the screen (S7-T06) or look back later (S7-T05).
- Who watched, and when, is not recorded as a task event: a new event type needs a migration.
- One worker process only, as in S4-T17.
- `docs/SECURITY_PLAN.md` §4.8.1 still describes a browser without screenshots; its written approval by the director stays
  open, as for S4-T17. The build updates that text.
