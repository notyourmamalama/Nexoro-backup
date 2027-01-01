# S8-T01: plans and the contract state (offline, 2027-01-01)

**Owner decision, 2027-01-01:** Nexoro is sold by contract and payment happens outside the software. The features about late
payments, built the same day in commit `c2748ca`, were removed again before they were used anywhere. Manual payments were
never committed. Everything here ran on this computer with made-up data. `pl2_0001` is not applied to staging.

## What there is now
- **Plans:** the limits a contract allows (agents, desktops, tasks at once, mailboxes). No prices.
- **Contract state, set by hand:** active or ended (`canceled` in the database). Ended closes the workspace and deletes nothing.
- **Studio** shows a client's present plan, state and limits, and the list of plans. Each read is in the audit log.
- **A suspension by hand stays** when the contract is changed. Before, such a change could open the workspace.
- `pl2_0001` (`app/admin/contract_sql.py`): one column, two staff reads, three functions replaced with the same arguments. It was
  made smaller under the same name, because no database has it.

## Removed
Past due and grace days, the worker closing a client by itself, the "Check grace period" button, the owner's overdue line, and
their API routes. The database on staging still has the `past_due` state and `enforce_grace` from `pl1_0001`: the application no
longer offers them, and nothing acts on them.

## The story, in the browser
The local demo system: the real API, the real worker, and a throwaway PostgreSQL 17 at `pl2_0001`.

| Step | Seen |
|---|---|
| Before any plan | "None was set", "None: everything is allowed"; the contract can only be active or ended |
| Plan `growth` with 12 agents, contract active | limits copied, "Open" |
| Contract ended | "Closed because its contract ended. Setting the contract to active opens it again." |
| Active again | "Open" |
| Suspended by hand, then the contract saved as active | "Suspended by hand. Changing the contract does not open it." |
| An old `past_due` row, its date one day in the past | still open after 15 seconds of worker visits; no overdue line for the owner |

## Tests
All passed: 49 in the PostgreSQL files for plans, limits, staff access, worker enrolment, evidence and the catalogue; 216 for the
routes, staff access, worker, alerts and migrations; web 245, types, lint and build. The catalogue record gained exactly one
column and two functions. **The full backend suite was not run after this change.** The run started on `c2748ca` was stopped
after 15 of its 22 parts, without a failure, because that version was replaced.

## Limits
- When a contract ends, nobody is closed until an admin sets it to ended.
- Clients closed before `pl2_0001`: who closed them is unknown, so staff open them by hand.
- A client on a plan that is no longer offered needs an offered plan before its contract state can be changed.
- A closed client sees "That could not be found", not the reason.
