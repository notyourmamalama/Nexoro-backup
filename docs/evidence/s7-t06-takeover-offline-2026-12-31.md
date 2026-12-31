# S7-T06, S7-T07, S7-T09: pause an agent, use its computer, give it back (offline, 2026-12-31)

**Scope: offline only.** Real API routes, worker listener, runner and web page; a scripted agent and a scripted desktop.
The database rules ran on a local PostgreSQL 17. No E2B machine, no model provider, no staging, no cost.

## What was built (design: `docs/S7-T06_TAKEOVER_DESIGN.md`, D1 to D5)

- **Pause:** the agent ends the action under way, then its session is closed and the worker is free. The machine and the
  conversation are kept for 15 minutes. An AI answer that arrives after the request is dropped and asked for again.
- **Control:** one owner at a time, decided in the database under a lock. Click, text, Enter, Tab, Backspace, scroll. Each
  action is recorded first, then sent encrypted and signed for that person and that action, once.
- **Give back or continue:** the agent goes on in the same machine with its conversation and must look at the screen again.
- **Nobody comes back:** the task fails with `pause_expired` and the machine is deleted. Machine lost: `computer_session_lost`.
- **Migration `tk1_0001`:** status `paused` and five event types. The rollback refuses while such rows exist.

## Tests

- `backend/tests/test_takeover.py`: 29 passed. The whole way; pause during an AI answer and during an action; nothing done
  twice; member, viewer, outsider, second owner and other client refused; a task waiting for an approval untouched; expiry,
  cancel, staff stop, restart, lost machine; hand-back during a click; forged, changed, repeated, expired and wrong-purpose
  requests refused; the typed text is in no history and no log.
- `backend/tests/test_pg_takeover.py` on PostgreSQL 17: 7 passed. Six people at the same moment and one gets control; other
  client sees nothing; history cannot be changed; expiry; rollback refused and rules restored.
- Whole backend suite with PostgreSQL: 6730 passed, 76 skipped, 3 failed. Two were lists in tests that this change made
  outdated (routes, request size); corrected, and both files pass. The third, the staging load test, wants both workers to
  take part; it ran while the web app was being built, and passed 3 of 3 times alone afterwards.
- Frontend: 242 passed. Ruff, mypy (app), eslint, types, prettier and the build are clean.

## Browser check (local, made-up data)

- Owner: pause, take control, click (1 dot off the aimed point, in a scaled preview), text, scroll, Enter, give back; the
  agent worked again. A click on the empty bar beside the picture did nothing. A member may pause and continue, and has no
  "Take control". Opening the page again keeps the control.
- The task page lists each step ("A person typed 10 characters").
- On a phone the controls squeezed the picture; corrected and looked at again.

## Not done

- **A person on a real machine.** How long a click takes there is an estimate (2 to 4 seconds). Staging.
- The page says "a person", not which one; the person's id is in the history record.

## Afterwards, the same day: the new desktop image, and the live run prepared

- **Image** `nexoro-desktop` (`vnvrcz4eoflghd7qgje6`), build `30ac32c8-09ea-47ee-b028-926561d619fc`, ready in 60 s, started and
  approved by the owner. The build's own check (`smoke.py`) now also types, presses Backspace, Tab and Enter and scrolls on the
  real virtual screen, and a build fails if one of them does nothing: `nexoro-smoke-ok` twice. The price is in the E2B console.
- **Live run** `backend/tests/live/test_e2b_takeover_live.py`: run later that day, see
  `s7-t06-live-20261231-run-6cf2d37c88b4/README.md`. It starts the
  machine only after the owner has signed in to the local page. Offline twin: `backend/tests/test_takeover_live_offline.py`,
  3 passed. Rehearsed once in the browser with a pretend machine by the builder: all 8 checks passed.
