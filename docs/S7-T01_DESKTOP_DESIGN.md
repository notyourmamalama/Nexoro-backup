# S7-T01 — Per-agent isolated desktop: design note (approved 2026-12-09)

**Status: design APPROVED 2026-12-09 (D1-D5 as recommended); offline build done (dk1_0001, desktop.py, fake backend). Nothing live, nothing applied beyond throwaway databases.**
Criterion (`PROJECT_STAGES.md`): "Each agent gets its own graphical desktop bound to it alone, with ownership, health
check, reset and shutdown; two agents never share one." Evidence required: a live run with two agents.

## What exists (read from the code)
- `app/sandbox/e2b_backend.py`: one E2B microVM per **task attempt**. Deny-all egress unless the task's policy names
  hosts, hosts resolved and pinned by us, no DNS, no secret in the environment (a per-environment key in a file only the
  driver user reads), fixed error codes, a recovery path (`destroy_task`) that finds orphans by provider metadata (task
  id, attempt, policy digest and nothing else). Verified live on 2026-11-24 (S3-T15) and 2026-12-03 (S3-T16, seven
  isolation checks).
- `app/sandbox/template.py`: the template is **headless** Chromium under Playwright, two unprivileged users
  (`nexoro-driver` owns the key and the daemon, `nexoro-browser` runs Chromium), entry points `start` and `act`.
  2 CPU, 4 GB.
- `app/connectors/computer.py`: `computer.screenshot`, `computer.click`, `computer.type` (click and type need human
  approval), screenshots capped at 1280 x 800. Not registered in production: no environment backend serves it.
- `sandbox_executions` (`sb1_0001`): the audit row per (tenant, task, attempt). Nothing records an AGENT's desktop.

**The gap:** a sandbox belongs to a task and dies with its attempt. Nothing binds an environment to an agent, nothing
runs a graphical session, and nothing checks the health of or resets a long-lived environment.

## Proposed shape
A new thing, an **agent desktop**: one row per (tenant, agent), at most one live at a time (a partial unique index), with
a state machine `provisioning, ready, busy, resetting, closing, closed, failed`. The agent's tasks attach to it one at a
time; tasks of another agent can never attach.

1. **Ownership (database-enforced, like `sb1_0001`).** Forced RLS on the signed tenant context; a composite foreign key
   to the agent in the same tenant; identity columns immutable; the application role may only move the state forward.
   "Two agents never share a desktop" is then a constraint, not a convention: a second live desktop for one agent and a
   task attaching to another agent's desktop are both refused by the database.
2. **Attach lease.** A task attaches with a fenced lease (the task claim already has attempt and worker fencing); one
   task at a time per desktop, a second task of the same agent waits (it is queued, not failed).
3. **Health check.** The driver answers a ping and a screenshot request on a schedule; two misses mark it `failed` and the
   manager destroys and (if the agent still has work) replaces it. Orphans are found by provider metadata, extending the
   existing recovery.
4. **Reset.** Between tasks the desktop is cleaned: browser profile, cookies, downloads, clipboard, open windows. The
   S3-T16 rule "cookies absent in a fresh sandbox" must still hold, so by default a reset means a clean profile, and any
   isolation doubt means destroy and recreate rather than clean.
5. **Shutdown.** On: the agent's last task ending plus a short idle grace, the agent being stopped (S5-T11), the tenant
   being suspended, the global stop, the maximum lifetime, or a failed health check. Every path ends in the provider
   kill and an audit row, and the recovery path covers a dead worker.
6. **Graphical session.** A virtual display with a lightweight window manager and a headed Chromium, screenshots and
   input through the existing driver (the per-action credential stays), no remote-viewing server inside the VM in this
   task. Streaming to a person is S7-T03 and is NOT introduced here.

## Decisions I need from you
| # | Question | Recommendation | Why it matters |
|---|---|---|---|
| D1 | Technology: **(a)** E2B's ready-made Desktop sandbox (virtual Linux desktop with a built-in VNC stream; Python SDK `e2b-desktop`, per [E2B's computer-use docs](https://www.e2b.dev/docs/use-cases/computer-use) and its [open-source repo](https://raw.githubusercontent.com/e2b-dev/desktop/main/README.md)), or **(b)** extend our own template with a virtual display and window manager. | (b). | Our isolation work (S3-T15, S3-T16) was done on our template, our driver and our egress. A third-party desktop image brings a new SDK, a new image and a remote-viewing server that opens an inbound path in a deny-all sandbox, all to be re-verified. (a) is faster to a demo and gives streaming for S7-T03 for free; (b) is slower to build and keeps the security story intact. |
| D2 | Binding: an agent desktop is a new entity (table, state machine) and tasks attach to it, rather than extending the per-attempt sandbox row. | Yes. | The per-attempt row cannot express ownership, health or reset. One new migration (`dk1_0001`) plus a link column on `sandbox_executions`. |
| D3 | Two tasks of one agent at once: queue the second. | Queue. | One keyboard and screen per desktop; parallel tasks would fight over the same window. |
| D4 | Reset between tasks wipes the browser profile; keeping logged-in state across tasks is an opt-in for later (needs its own credential and secrecy design). | Wipe by default. | Customer cookies surviving between tasks is a new secret store and conflicts with S3-T16. |
| D5 | Cost controls: a per-client cap on live desktops (an entitlement, like `max_agents`) and a platform cap, desktops live only while the agent has work plus a short idle grace. | Yes. | A desktop is a billable VM; an idle one burns money and, if it holds a session, risk. |

## Offline build, in order (nothing live)
1. Models, state machine and the `dk1_0001` migration with RLS, constraints and the catalog snapshot, on a throwaway
   PostgreSQL. 2. An in-process fake desktop backend implementing the new calls. 3. The manager: attach, queue, health,
   reset, shutdown, stop propagation. 4. Template additions for the virtual display, built only through the existing
   live gate (a provider call, needs your approval each time).

## Tests planned (offline)
Two agents never get one desktop (and the database refuses it directly); a task of agent B cannot attach to A's desktop;
tenant B cannot see A's desktops; a second task queues; health failure replaces; reset leaves no cookie, file or
clipboard in the fake; every shutdown path kills the provider handle exactly once; recovery finds an orphan after a
worker dies; agent stop, tenant suspend and global stop end the desktop; the entitlement cap refuses the extra desktop.

## What the offline work cannot show (stays open)
- The criterion's **live run with two agents** needs a template build and E2B sandboxes, which need your explicit approval,
  a confirmed provider spending limit, and E2B provisions (the 2026-12-07 provisions were exhausted).
- Whether a headed browser on a virtual display works under the two unprivileged users, how long a desktop takes to
  start, its price and memory, and whether E2B's firewall behaves the same with a graphical session are **unknown** until
  a live run.
- S7-T03 (streaming) will need an inbound channel from the browser to the VM; its design is separate and must not be
  decided here.

Sources: [E2B computer-use docs](https://www.e2b.dev/docs/use-cases/computer-use), [E2B desktop README](https://raw.githubusercontent.com/e2b-dev/desktop/main/README.md). Search results mixed official pages and third-party mirrors; confirm method names on docs.e2b.dev before any use.
