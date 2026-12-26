# S8-T05: monitoring and alerts (OPTIONS, 2026-12-26)

Status: **owner chose option 1 on 2026-12-26; built (`backend/app/monitoring/alerts.py`), proven on staging the same day (`docs/evidence/S8-T05.md`).**

Criterion: "Failures, queue depth and worker health raise alerts." Proof: force a failure and see the alert arrive.

## What exists today
- The worker loop knows every run's result and error code (`app/worker.py`, `app/execution/dispatcher.py`) but only writes log lines.
- Studio and the customer monitoring route show health when someone looks (`app/monitoring`, S5-T10). Nothing sends an alert.
- `app/telemetry` has OpenTelemetry hooks, but no exporter is installed, so nothing leaves the process.
- The API has `/health` and `/ready`. `/ready` answers 503 on staging because of a missing provider key, so it cannot be an alert source yet.

A worker cannot report its own death, so something outside Nexoro must notice when it goes quiet.

## Options
| | 1. Healthchecks.io (recommended) | 2. Built inside Nexoro | 3. Sentry |
|---|---|---|---|
| Worker dead or stuck | Yes: expected signal does not arrive | No: needs a second, always-on program | Yes, 1 monitor on the free plan |
| Failures and queue | Worker sends a failure signal | Worker sends an email | Needs rules and extra monitors |
| New code | Small: one module, uses `httpx` (already installed) | Largest: sending, storage, repeat control, watcher | Small, plus a new dependency |
| Data sent out | Counts and fixed codes only | None | Error details unless carefully filtered |
| Cost | $0 for 20 checks; open source, can be self-hosted later | $0 | $0, one user |

## Option 1 in detail
Three checks, each with its own secret ping address set on the worker in Render. No address set means that check is off.

| Check | Signal | Alert when |
|---|---|---|
| Worker health | after each worker pass that reached the database, at most once a minute | no signal within the waiting time set at Healthchecks.io, or a pass failed |
| Failures | failure signal when a task ends failed for good, or a client is put on hold by an error | at once; clears after 1 hour without a new one |
| Queue | normal signal, or failure signal | a client's task has waited more than 10 minutes to start, or 200 of its tasks are waiting |

- Sent: counts and fixed error codes. Never client names, ids, task text, email addresses or keys.
- A failed or slow ping never stops or fails a task (short timeout, errors ignored).
- Retries, tasks waiting for approval, rejected or expired approvals, and work staff stopped on purpose do not alert.
- No migration, no new dependency, no change to the API or website.

Known limits:
- The worker runs one task at a time and sends nothing during it, so the worker-health waiting time must be longer than the longest normal task.
  Proposed 15 minutes; a dead worker is then noticed in about 15 minutes.
- Tasks lost in a worker crash are closed by the recovery sweep, not by a normal run; those are counted too.
- An address is a secret of low value: someone holding it could fake signals, not read anything.
- API and website uptime is left out on staging: both sleep on the free plan, and checking them would only wake them. Add it for production.
- Restarting the worker clears an open failure alert (the email has already gone out).
- Queued tasks of an agent that staff stopped still count as waiting.

Not confirmed from the vendor's pages, to check on the account page before relying on it: email alerts on the free plan, whether commercial use is
allowed on it, and whether a check that stays down sends one email or several.

Also worth turning on, no code: Render's own email notifications for failed deploys and unhealthy services.

## Setup (owner)
At Healthchecks.io create three checks and set the alert email. For each: period 5 minutes, and this grace time.

| Check | Grace time | Variable on `nexoro-staging-worker` |
|---|---|---|
| Nexoro worker | 10 minutes | `NEXORO_ALERT_WORKER_URL` |
| Nexoro failures | 1 hour | `NEXORO_ALERT_FAILURES_URL` |
| Nexoro queue | 1 hour | `NEXORO_ALERT_QUEUE_URL` |

Paste each check's ping address (`https://hc-ping.com/...`) into its variable, without `/fail`, never into chat. The worker logs
`alerts on: worker, failures, queue` when it starts, never the addresses. The long grace on the last two avoids three emails for one dead worker.

## Proving it on staging (each step needs the owner's approval)
1. Suspend the worker for about 20 minutes: worker-health alert, then recovery after resuming.
2. Make one task fail without an AI call: failure alert.
3. Queue: a task waits past the limit while the worker is suspended; it alerts when the worker returns, before the queue clears.
   If that proves unreliable, lower the limit for the test.

## Decisions
- D1: option 1, 2 or 3. **Option 1, 2026-12-26.**
- D2: limits: 15 minutes for worker health, 10 minutes for the queue, every final failure alerts. **Accepted, 2026-12-26.**
- D3: which email address receives alerts (set at the service, not in the code).
