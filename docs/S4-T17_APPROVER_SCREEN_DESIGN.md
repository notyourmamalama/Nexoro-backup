# S4-T17: how the approver sees the waiting screen (design, proposed 2026-12-05)

**Status: D1 to D4 approved by the owner (Atul) on 2026-12-30; step 1 (offline build) done, evidence in
`docs/evidence/s4-t17-screen-view-offline-2026-12-30.md`. The desktop image was approved and built the same day
(`docs/evidence/s4-t17-desktop-image-2026-12-30.md`). The later steps are not approved. Where the revision differs from the
text below it, the revision counts.**

## Revision 2026-12-30

What changed since the first version: real desktops exist (S7-T01), staging runs on Render, and desktops have been
photographed live.

| # | Decision | Recommendation | Why |
|---|---|---|---|
| D1 | How the API reaches the worker. Render: a background worker cannot receive requests; a private service can, and costs the same ($7 a month for the current size). | Run the worker as a **private service** when this goes to staging. | The flow below stays as it is and the keys stay in the worker. The other way round (the worker sends pictures to the API) needs a new entrance on the public API and a picture kept there. |
| D2 | What a click may do. The live pictures show the browser's own address bar and menus on the screen. | Show **only the web page** (kiosk window), and keep the rule that the browser only reads: **sending a form stays blocked**. | An approved click must not reach browser settings or an address outside the client's list. Sending forms acts on other people's sites and needs its own design. |
| D3 | When the screen counts as changed. | Keep the **exact match**. | Our desktop has no clock and hides the mouse pointer, so an unchanged page may well give an identical picture; a blinking text cursor or animation will not. The live run measures it. Comparing only an area is weaker and is not added without that evidence. |
| D4 | Limits and the security gate (last sections below). | One worker, 15 minutes to answer, and the director's written approval of this design. | A waiting desktop costs about 4 cents for 15 minutes. If the time runs out the task fails and nothing is clicked. |

**The picture on its way:** Render's private network has no login between services, and we have not confirmed that it is
encrypted. So the request is signed (step 3 below) and the worker encrypts the picture for the API with a key only those
two hold (`NEXORO_SCREEN_VIEW_KEY`, the existing AES-GCM helper). Plain HTTP then exposes nothing readable.

**Added work:** real mouse and keyboard in the desktop driver, inside the page only, and one new build of the image.

**Order:** (1) offline build with the scripted environment, free; (2) image build at E2B, a few cents; (3) one live run
with a vision model, where a person approves one click; (4) later, on staging, the switch to a private service. Steps 2,
3 and 4 each need their own approval, and 3 needs a higher machine limit (18 of 18 used).

**After the approval (added 2026-12-30, while preparing step 3):** the worker itself performs the approved click or text. It
looks at the screen again and, if it is exactly the approved one, does what was approved; the model continues from the
result. Before, the model was asked again and had to name the same pixel, which we do not expect from a real model. All
checks stay: single use, same screen, same session, one action per step (since 2027-01-01 several, each with its own approval: `docs/S7-T04_OBSERVATION_DESIGN.md`).

**To check before step 4:** whether the free API service may call a private service.

Sources: [Render private networking](https://render.com/articles/how-render-handles-private-networking),
[Render pricing](https://render.com/pricing), [Render compute plans](https://render.com/docs/compute-plans).

## Goal

Before approving a click or typing, the owner sees the screen the action applies to, with the target marked.

Constraints already decided: no screenshot is stored; images stay in memory; no screen history; tenant isolation,
single-use approval and the audit trail are unchanged.

## The problem

The waiting environment is held in the **worker** process's memory. Approvals are served by the **API** process, which
has no way to reach it. The task page today only says that the task is waiting; it has no approve button for a computer
action.

## Options

| Option | Verdict |
|---|---|
| Save the screenshot in the database or file storage for the approval page | Rejected: stores screen images. |
| Let the API connect to the environment itself | Rejected: gives the internet-facing process the provider key and the environment master key, and needs a durable session registry (migration). |
| **The worker serves one read-only "current screen" request; the API passes it through** | **Recommended.** Memory only, no migration, no new dependency, keys stay in the worker. |

## Flow

1. The task pauses; the worker keeps the session (as today).
2. The owner opens the approval. The browser asks the API: `GET .../tenants/{tenant}/approvals/{id}/screen`.
3. The API checks: signed-in **owner** of that tenant, not the requester; the approval is `pending` and bound to a
   session. It then asks the worker with a short-lived signed request naming tenant, task and session (the existing
   `environment.issue` / `verify` helpers with a separate key).
4. The worker checks the signature and that it holds exactly that session for that tenant and task and it has not
   expired. It takes a fresh screenshot and returns it. Nothing is kept.
5. The API compares the image's SHA-256 with the one in the approval. Different: `409 screen_changed`, no image.
   Gone: `410 session_lost`. Worker unreachable: `503`.
6. The page shows the image with a marker at `x, y` (or the text to be typed), and the time left. **Approve** is enabled
   only while that image is shown; **Reject** is always available. Approving sends the existing payload digest.

## Rules

- **Read only.** The worker request can only take a screenshot; it carries no action and cannot resume or extend a
  session. A capture holds the session lock so a resume cannot take the environment in the middle of it.
- **Nothing kept:** `Cache-Control: no-store`; the page holds the image as a temporary blob and discards it on leaving.
  Image bytes never reach a log, error message, trace or database.
- **The image is untrusted content:** shown as a PNG only, never interpreted.
- **Network:** the worker listens on loopback by default. On a hosted deployment it must be a private network address,
  never public. Plain HTTP across machines would expose screen contents, so it needs TLS or a private link.
- At most one capture every 2 seconds per session.
- Off unless both `NEXORO_SCREEN_VIEW_KEY` and the worker address are set. Off means no image and no approve button for
  computer actions in the page.

## Changes

| Where | Change |
|---|---|
| `app/sandbox/service.py`, `environment.py` | `view(tenant, task, session)`: a screenshot of a parked session only |
| `app/worker.py` | a small standard-library HTTP listener for that one request |
| `app/api/client/tasks.py` | the owner-only pass-through route (add to the route coverage test) |
| Task page | an approval card for computer actions: image, marker, approve, reject |

Tests, with the scripted environment: owner sees the screen; member, viewer, another tenant and a forged, expired or
mismatched request see nothing; changed, lost and expired sessions; no image in logs or storage; viewing changes no
approval, event or session deadline; a browser check of the card.

## What this does not solve

- **One worker process only.** More workers, or a restart, lose the session. A durable registry needs a migration.
- **A live desktop will rarely be byte-identical** (clock, cursor, animation), so exact-hash matching would show
  `screen_changed` almost always. Comparing only the area around the target is a separate safety decision.
- The server cannot prove a person looked. Direct API approval without viewing stays possible.
- Viewing is not recorded as a task event (a new event type needs a migration).

## Gate

`docs/SECURITY_PLAN.md` §4.8.1 says approval across attempts and interactive flows are "a later milestone that needs its
own design", and requires director approval of the browser-isolation design before Phase 7. The offline approval and
parked-session work (E39, E40) already goes into that area. This document does not satisfy that approval.

## Decisions

D1 to D4 in the revision above, approved 2026-12-30; they replace the three questions of the first version.
