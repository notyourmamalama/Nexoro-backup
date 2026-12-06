# S4-T17: how the approver sees the waiting screen (design, proposed 2026-12-05)

**Status: proposed, not approved, nothing built.**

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

## Decisions needed

1. Approve this design for an offline build (scripted environment, one worker)?
2. Is one worker acceptable for the first demonstration?
3. Keep the 15-minute wait, or set another?
