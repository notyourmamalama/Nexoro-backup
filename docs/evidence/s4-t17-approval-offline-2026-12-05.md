# S4-T17: human approval for click and type (offline, 2026-12-05)

**Offline only.** Scripted model, scripted screen, in-memory stores. No real model, desktop, input event or provider call.
No migration: the existing approvals table, statuses and events are reused.

## Behaviour

- `computer.click` and `computer.type` are `SENSITIVE`: the existing approval engine pauses the task; only an owner of
  the same tenant, not the requester, decides; single use; it expires.
- The approval holds tenant, task, step, agent, tool, the exact parameters, and the screen's SHA-256, width and height.
  Its digest binds all of them. No image bytes. **The typed text is in the approval record**, so the approver sees it.
- Before approval or execution the executor takes a fresh screenshot. If it differs from the one the model saw, the
  action is refused (`screen_changed`). Approvals given for another screen are withdrawn (status `revoked`).
- A resumed or retried step starts over, so after a step has used one approval every further click or type in that step
  is refused (`one_action_per_step`).
- History: approval events (requested, approved, rejected, expired, revoked, consumed) on the task; each execution
  outcome is in the task's tool executions (not repeated as a task event).

## Results

- `tests/test_computer_approval.py`: 13 passed.
  - an action waits for approval then runs once (click; type)
  - a rejected action never runs
  - an expired approval never runs (pending; already approved)
  - a changed screen withdraws the approval and asks again
  - a screen that changes after the model looked stops the action
  - an approval for one action does not authorise another (another position; typing)
  - repeats cannot run an action twice
  - another tenant cannot see or decide the approval
  - typed text and the image reach no log, event or step
  - a retried step does not repeat the action
- With the gate switched off (click and type back to `WRITE`) all 13 tests failed; the change was then restored.
- Focused computer tests (approval, vision, environment): 33 passed. Two earlier tests were changed because a click
  now pauses.
- 59 related non-PostgreSQL files: 1774 passed, 1 skipped (`test_conversation_lease_expiry.py:83`), 1 failed: the new
  retry test, whose setup ignored `max_attempts`. The setup was fixed; the 33 focused tests above are after the fix.
- `test_pg_replies.py`, `test_pg_production_browser.py`, `test_pg_slack.py` (throwaway PostgreSQL 17): 14 passed.
- ruff, ruff format (app, tests) and mypy (246 files) clean.

## Limits before a real demonstration

- *(Superseded the same day by `s4-t17-session-offline-2026-12-05.md`, E40.)* **No environment survives the pause.** Each attempt opens a new one, so an approved action runs only if the new screen
  is byte-identical. A real desktop (clock, cursor, lost application state) would not be; it must be kept alive or restored.
- **One click or type per step.** Scripted `tool_call` steps cannot click at all: the screenshot step's screen is gone.
- **The approver sees no screen**, only its hash and size. Approving bare coordinates is not an informed decision.
- Approval for a screen action is not run against PostgreSQL; the database code is unchanged.
- The model must propose the identical action again after approval; a real model may not.
- The screen can still change between the fresh screenshot and the input.
- `browser.click` and `browser.type` are unchanged (`WRITE`, no approval); the browser driver sends only GET and HEAD.
- `computer` is still not registered in production and has no real backend.
