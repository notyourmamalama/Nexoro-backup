# S8-T01 — Plans and subscriptions model: design note (approved 2026-12-09)

**Status: design approved 2026-12-09 (D1-D5 as recommended); backend and API built offline (pl1_0001), nothing applied beyond throwaway databases. `enforce_grace` is per client: a sweeper that lists past-due clients is not built.**
Criterion: "Plans and a tenant's subscription state are stored and drive status." Verification: change a plan.
Not in scope: charging money (S8-T02, provider not chosen) and enforcing limits everywhere (S8-T03).

## What exists
- `tenants.status` is `active` or `suspended` (`ad2_0001`, staff-set; suspending ends running tasks).
- `tenant_entitlements` (`ad11_0001`): per client `mailboxes_enabled` and `max_agents`, set by staff through a signed
  admin function; no row means everything on and no limit. The API enforces it (`app/entitlements.py`).
- Nothing stores a plan, a price, a subscription or a billing state.

## Proposal (the smallest thing that meets the criterion)
1. **`nexoro.plans`**: a platform-wide catalog, staff-managed: `code` (primary key, e.g. `starter`), `name`,
   `mailboxes_enabled`, `max_agents`, `max_desktops` (the per-client desktop cap S7-T01 was waiting for),
   `active`. No prices and no provider ids: those belong to S8-T02.
2. **`nexoro.subscriptions`**: one row per client: `plan_code`, `state` (`trialing`, `active`, `past_due`, `canceled`),
   `current_period_end`, `changed_at`. The application role may only read its own row (forced RLS). Staff write it
   through a signed admin function in the same pattern as `ad11_0001` (one audit row with old and new values).
3. **A plan drives the entitlements.** Setting a plan writes that plan's limits into `tenant_entitlements` in the same
   transaction, so the existing enforcement keeps working unchanged and "change a plan" changes what a client may do.
4. **State drives status.** `canceled` suspends the workspace (reusing the `ad2_0001` effects: running tasks end with
   a fixed code); `past_due` keeps working for a grace period set by staff, then suspends; `active` and `trialing`
   keep it active. Re-activating a canceled subscription resumes it. Suspension stays one mechanism, not two.
5. **Staff only for now.** Because S8-T02 (a provider with verified webhooks) comes later, state changes are made by
   staff in the Studio; the same function is what a webhook handler will call.
6. **Two migrations** (`pl1_0001` tables and policies, `pl2_0001` the staff functions), each with a downgrade that
   refuses while data exists. Existing clients get no subscription row, which behaves as today (no plan limits).

## Decisions I need from you
| # | Question | Recommendation |
|---|---|---|
| D1 | Existing and new clients with no subscription row keep today's behaviour (everything on, no limit). | Yes: nothing changes until staff assigns a plan. |
| D2 | A plan's limits are copied into `tenant_entitlements` when assigned (so a later edit to the plan does not silently change existing clients). | Copy at assignment. A staff action re-applies a changed plan. |
| D3 | `past_due` gets a staff-set grace period, then suspends. | Yes, default 7 days, stored on the subscription. |
| D4 | Add `max_desktops` to plans now and to entitlements (enforced by the desktop manager later). | Yes, so S7-T01's cap has a source. |
| D5 | Studio screen: plan and state shown and changed on a client's page. | Backend and API first; the screen is a follow-up slice. |

## Tests planned
RLS isolation of plans and subscriptions on a real PostgreSQL; only an active platform admin with a one-use signed
claim can set them; a plan assignment updates the entitlements atomically and the API then refuses the 3rd agent on a
2-agent plan; `canceled` suspends and ends running tasks, reactivation resumes; `past_due` suspends only after the
grace; downgrades refuse with data; audit rows carry old and new values.

## Not shown by offline work
Any real charge, webhook or invoice (S8-T02); a hosted run; a staff person using it in the Studio.
