# S7-T03: watching an agent's screen, and the full-screen agent panel (offline, 2026-12-30)

**Scope: offline only.** Real API routes, worker listener and web page; a scripted agent, a scripted desktop and
in-memory records. No E2B machine, no model provider, no staging, no cost. S7-T03 is IMPLEMENTED — UNVERIFIED.

## What was built (design: `docs/S7-T03_LIVE_SCREEN_DESIGN.md`, D1 to D4)

- **Worker:** `SandboxManager.watch(tenant, task)` finds the running session of exactly that tenant and task. One picture
  serves everyone for 2 seconds, then it is forgotten. While the agent acts, no picture is taken; the agent waits only for
  a picture that has already begun. The request is signed for its own purpose, separate from an approval look.
- **API:** `GET .../tasks/{task}/screen` for owners and members, only while the task runs and has `computer.*` tools.
- **Page:** the panel follows the owner's drawing: close, info and settings, name and mascot with arrows, the screen, the
  chat with that agent. The chat is the one of the conversation page, now a component; it works for any agent through the
  existing routes. When no agent can answer, both now say that the message was only saved.

## Tests

- `backend/tests/test_live_screen.py`: 11 passed. Owner and member see it, served by one picture; viewer, signed-out,
  outsider and another workspace do not, and no picture is taken for them; not before the start, while waiting, after the
  end or without a desktop; agent first; a look never counts as the agent's own; forged, expired, repeated and
  wrong-purpose requests refused; nothing in the log; off without the settings.
- All 109 backend test files that touch this code: 2450 passed, 1 skipped. Not the whole backend suite.
- Frontend: 236 passed. Ruff, mypy (app), eslint, types, prettier and the build are clean. One frontend test failed in one
  early run and passed in every run since; its name was not captured.

## Browser check (local, made-up data)

- A new picture every 3 seconds; the last one stays while the agent acts; requests stop and the picture is freed when the
  panel closes; while an approval waits there is a link and no picture.
- Arrows go round three agents; focus and Escape work; an existing chat opens and a message is stored; phone width works.
- The switch itself takes about 30 ms of the page's time. In the test pane a second press shortly after the first showed
  the next agent 0.5 to 1.3 seconds later. An almost blank page there also needed 1.1 to 1.7 seconds for a 0.25 second
  transition, so this is put down to the pane; it was not timed in a normal browser.
- This computer asks for less motion (Windows animation effects off), so the soft fade was seen, and the sideways slide
  was not.

## Not done

- A real machine: how long a picture takes there, and a second client refused live (the task's evidence). Staging.
- An agent's answer in the panel's chat (the test server has no model).
