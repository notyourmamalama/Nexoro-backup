# S8-T01: finishing plans and subscriptions (design, 2027-01-01)

**Status: D1, D4 and D5 withdrawn by the owner on 2027-01-01: payment happens outside Nexoro, so nothing here acts on a late payment any more. D2 and D3 are built (`docs/evidence/s8-t01-contract-offline-2027-01-01.md`). The rest of this text is kept as history.** It continues `docs/S8-T01_PLANS_DESIGN.md`
(approved 2026-12-09, built as `pl1_0001`).

The task asks: *plans and a tenant's subscription state are stored and drive status.* Evidence required: an end-to-end run.

## What exists

- Plans, one subscription per client (`trialing`, `active`, `past_due`, `canceled`) and the limits they set, in the database.
  `pl1_0001` is applied on staging (`docs/evidence/S8-T04.md`).
- Studio has the forms to save a plan, save a client's subscription and check a grace period by hand.
- `canceled` suspends the client at once. `past_due` gives it a grace period (7 days unless staff choose otherwise).

## What is missing

1. **Nothing acts when the grace period ends.** Someone must press a button for each client.
2. **Studio cannot show the present plan.** Staff type a plan code from memory and overwrite what they cannot see.
3. **The client is not told** that a payment is overdue and when the access ends.
4. **A fault, shown on a throwaway database (2027-01-01):** if staff suspend a client by hand, for example for misuse, and it is also past due,
   then setting it to `active` after it has paid opens the workspace again. The hand-made suspension is lost. With automatic
   payments (S8-T02) this would happen without anyone looking.

## Proposal

**One migration, `pl2_0001`** (after `ev2_0001`). No new table, service, setting or dependency.

- **Two columns on `subscriptions`:** whether the subscription is what suspended the client, and when its grace was enforced.
- **The timer is the worker.** It already visits every client again and again with that client's own signed identity. On the visit it
  calls one new function, `nexoro_admin.end_grace()`, at most every few minutes per client. The function takes no argument: it
  looks only at the client of the signed request, decides from the database's own date, and does nothing unless the grace
  has ended. Then it suspends the client, ends its running tasks and writes one audit row. So no rule is needed that lets
  anything see several clients, and a call at the wrong moment changes nothing.
- **Once per overdue period.** If staff open the workspace again by hand, for example because they agreed to wait, the timer does not
  close it again.
- **A suspension by hand stays.** A change of the subscription opens a workspace only if the subscription had closed it.
- **Reading in Studio:** one audited read for a client (plan, state, limits, end of grace) and one for the list of plans, in
  the same pattern as the monitoring reads. The form then shows the present values, and the plan is chosen from a list.
- **For the client:** `GET /subscription` returns its own state and end of grace, which the database already lets it read. Owners see a line on
  every workspace page: "A payment is overdue. Access ends on 8 January."

## Decisions

| # | Question | Recommendation |
|---|---|---|
| D1 | What checks overdue clients? | **The worker, on its normal visits.** Alternative: a separate scheduled job, which is one more service to pay for and watch. |
| D2 | A client suspended by hand pays. What happens? | **It stays suspended until staff open it.** Alternative: paying opens it, as today. |
| D3 | What does Studio show? | **Present plan, state, limits and end of grace; plans in a list.** Each read is in the audit log. |
| D4 | Is the client told? | **Yes, owners only, with the date, on the workspace pages.** No e-mail for now. Alternative: all members see it. |
| D5 | What happens when the grace ends? | **As approved before: the whole workspace is closed, nothing is deleted,** and it opens again when staff set it to active. Alternative: the client can still read but not start work. That is kinder, but touches every route. |
| D6 | How is it proven? | **First free and local:** real PostgreSQL, then Studio and a client's page in the browser, from a new plan to an overdue client and back. Staging later, with its own approval for the migration. |

## Tests planned

On a real PostgreSQL: the worker closes a client only after the end of its grace, and only that client; twice in a row changes
nothing more; a workspace opened by hand stays open; a hand-made suspension survives a payment; a member's own request cannot
close a client early; every read needs an active administrator and leaves an audit row; the rollback refuses while it would lose
information. Offline: the worker's visit goes on when the check fails. In the browser: the whole story of D6.

## Limits

- If the worker is down, nobody is suspended until it runs again. A client that is not enrolled with the worker is never checked; it cannot run
  agents either.
- There is no list of all overdue clients. Staff see it on each client's page. A list needs the workspace list
  (`docs/STUDIO_WORKSPACE_LIST_DESIGN.md`), which is undecided.
- A closed client sees only that it has no access, as with every suspension today, not the reason.

## Not part of this

Prices, cards, invoices and a payment provider (S8-T02); e-mails about payments; a client choosing or changing its own plan.
