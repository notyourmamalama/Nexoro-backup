# S8-T01: plans, overdue payments and the timer (offline, 2027-01-01)

Design: `docs/S8-T01_COMPLETION_DESIGN.md`, D1 to D6 approved by the owner on 2027-01-01. Everything ran on this computer with
made-up data. **Nothing was applied to staging**: the migration `pl2_0001` needs its own approval.

## Built
- `pl2_0001` (`app/admin/grace_sql.py`): two columns on `subscriptions`; new functions `end_grace()`, `read_subscription()`,
  `list_plans()`; `set_subscription`, `enforce_grace`, `suspend_for_subscription` and `set_tenant_status` replaced with the same arguments.
- The worker calls `end_grace()` on its normal visits, at most every five minutes per client (`app/admin/grace.py`).
- API: staff `GET /plans` and `GET /tenants/{id}/subscription`; owners `GET /client/tenants/{id}/subscription`.
- Studio shows the present plan, state, limits and end of grace; the forms start from them; the plan is chosen from a list.
  Owners see one line with the date on every workspace page.

## The whole story, in the browser
The local demo system: the real API, the real worker and a throwaway PostgreSQL 17 at `pl2_0001`. The one difference: the
worker's check ran every 5 seconds instead of every 5 minutes.

| Step | Seen |
|---|---|
| Studio before any plan | "None was set", "None: everything is allowed", "No plans yet" |
| Plan `growth` made with 12 agents | in the list, with its limits |
| Client set to past due, 7 days | "Grace ends Jan 8, 2027"; limit 12 copied |
| The owner's page | "A payment is overdue. Access to this workspace ends on January 8. Please contact Nexoro." |
| End of grace moved into the past in the database, nothing pressed | closed by the worker within 8 seconds; one audit row, `automatic: true` |
| The client's page | nothing of the workspace can be read |
| Studio | "Closed by its subscription. Setting it to active opens it again." |
| Set to active | "Open" |
| Suspended by hand, then past due, then active | stays suspended: "Suspended by hand. Changing the subscription does not open it." |

Before this change a payment opened a workspace that staff had suspended by hand (shown on a throwaway database the same day).

## Tests
All passed: `test_pg_plans.py` 16 on a real PostgreSQL 17, one of them with the real worker; 68 more in the PostgreSQL files that
touch the changed functions, the catalogue, the worker or desktops; the routes, staff access, worker, alerts, sign-in and
migration files; web 246, types, lint and build. The catalogue record gained exactly two columns and three functions.
**The full backend suite was not run after this change.**

## Limits
- Clients closed before `pl2_0001`: who closed them is unknown, so a payment does not open them. Staff open them by hand.
- A client on a plan that is no longer offered cannot be saved with another state until it gets an offered plan. This rule is from `pl1_0001`.
- A closed client sees "That could not be found", not the reason, as with every suspension today.
- If the worker is down, nobody is closed until it runs again.
- No list of all overdue clients. No prices, cards or provider (S8-T02).
