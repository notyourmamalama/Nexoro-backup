# S7-T03: the live run, prepared and rehearsed offline (2026-12-31)

Fake provider, scripted agent and pages, in-memory records. **No call to E2B or to a model provider, no cost.** This proves
the test, not a real machine.

## The live test: `backend/tests/live/test_e2b_live_screen_live.py`

One machine, no retry, no model. A scripted agent opens two pages of our synthetic site and pauses on each. The owner's
screen requests go through the real API route, screen client, worker listener and `SandboxManager`; every 3 seconds, as on
the page, and twice a second while the agent opens the second page. Ten checks, among them: every picture is new and a
whole screen; it follows the agent to the next page; two people share one picture; the owner of another workspace gets
nothing through either workspace, nor straight from the worker with a correctly signed question; a reader and a signed-out
caller are refused; nothing before the start or after the end; the machine is gone. It records the seconds per picture.

Not covered: the hosted worker, API and PostgreSQL, and the web page (checked in the browser on 2026-12-30).

## Rehearsal

- `backend/tests/test_live_screen_live_offline.py`, 4 passed: the whole run; a screen that cannot be shown; a leak to the
  other client fails the run; no machine left in the limit starts none.
- Once at the real 3-second pace: all ten checks passed.
- The live gate with a fake key: settings accepted, the synthetic site answers. The local ledger stands at 18 of 18.

## Before it can run

The owner approved raising `MAX_PROVISIONS` from 18 to 19 for one live screen run (done 2026-12-31) and starts it. At most about 1.4 cents at the published
rates (5 minutes at the provider's timeout).
