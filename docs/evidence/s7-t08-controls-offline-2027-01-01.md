# S7-T08: stop, time limit and emergency stop (offline, 2027-01-01)

Scripted model and desktop. **No call to E2B or to a model provider.** Design: `docs/S7-T08_EXECUTION_CONTROLS_DESIGN.md`, D1 to D5
approved by the owner.

## What works

- **Stop button** for owners and members, on the task page and beside Pause. It asks once. The task and its subtasks end for good.
- **The machine goes at once.** The worker looks every 5 seconds, from a thread of its own, at every machine it holds: working,
  paused or waiting for an approval. It deletes the machine when the task was cancelled, when staff stopped the agent, the
  client or everything, or when the time is over. This also works during a model call, during an action and while the
  worker is busy with another client. A deletion the provider refuses on a working machine is tried again at the next look.
- **25 minutes for one machine,** every wait included, kept over approvals and pauses and checked before each action. Then the
  task ends as `session_time_limit` and is not repeated by itself. An approval or a pause never lasts longer than the machine.
  With less than one minute left nobody is asked any more.
- **The emergency stop binds people too:** taking control, a click or text, and handing back are refused and not recorded.
- **A database outage deletes nothing** until the time is over. A client whose context the database refuses (suspended) keeps no
  machine.
- The task says why it ended, in plain words, also for stops by Nexoro staff.

## Checks

- New: `tests/test_execution_controls.py` (22 tests), one test on real PostgreSQL 17 (`tests/test_pg_takeover.py`) and one of the worker's start.
  The five gaps had been shown first with a temporary test on the old code.
- All test files that touch this path, real PostgreSQL 17 included: 4,160 passed and 7 skipped (old, unrelated)
  in the first round; 4 failed. Three expected the former rule (two jumped an hour ahead, past the new limit; one expected a
  person's click after a staff stop to get as far as the missing machine). Corrected; their files pass. The fourth is
  the two-worker load test: all 20 tasks were done, each once, but the first worker did them all. The likely cause is its fixed 4-second wait for the
  second worker to start, too short on a slow computer (not proven). Run again three times with this change it
  passes, as it does once without it.
- ruff, format and mypy (285 files) clean. Web app: lint, types, format, 242 tests and the build pass.
- In the browser, with the built web app, the real routes and a made-up machine: an owner stopped a working agent from the
  task page, and a paused one they controlled from the agent's panel; a member stopped a paused one. The machine was gone
  within one look each time (3.6 seconds in the member's case), once while the made-up model call went on for
  15 more seconds.
- A viewer cannot open tasks at all; the server refuses their Stop (test, not looked at in the browser).

## Not shown

A real machine (D5: three short machines without AI, own approval); staging; the full backend suite.
