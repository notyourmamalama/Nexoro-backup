# S8-T07 — Worker discovery and service identity: database design (DRAFT for owner approval, 2026-12-08)

**Status: D1-D4 approved 2026-12-08. Migration `dp1_0001` is written and tested offline on a throwaway PostgreSQL only; it is applied nowhere else.**
Changes while building: no `enabled` column and no tenant-status join (a suspended client stays listed; the dispatcher already rests it); the worker opts in with `NEXORO_DISPATCH_SOURCE=database` (setting it together with `NEXORO_DISPATCH_TARGETS` is refused) instead of "targets unset", so existing setups are unchanged; both create routes enrol the client, and `POST /admin/tenants/{id}/dispatch` retries a failed enrolment.
Follows `docs/S8-T07_ONBOARDING_DESIGN.md` (gap B, "staff-managed table", approved 2026-12-08).

## The problem, from the code
- The worker serves only the pairs in `NEXORO_DISPATCH_TARGETS` (`app/execution/dispatcher.py`). A client made in
  Studio is not served until staff edit that variable and restart the worker.
- Each pair is `(tenant, service user)`. The service user must be an ACTIVE user, not a platform admin, with an active
  membership of exactly role `member` in THAT tenant, and used for no other tenant. `create_tenant` (`ad1_0001`)
  inserts only the owner, so **a new client has no service user at all.** The dev stack inserts one by hand.

So two things are missing: a service user per client, and a list the worker can read.

## Proposed shape: no new database role
Everything follows the pattern of `ad1_0001` to `ad6_0001`: a signed claim with a `purpose` and a `nonce`, a
`SECURITY DEFINER` function in `nexoro_admin` owned by the existing `nexoro_admin_definer`, one `audit_logs` row in the
same transaction, `nexoro_app` may only execute. The role set does not change, which is what the hook approvals pin.

1. **Table `nexoro.dispatch_targets`** (`tenant_id` primary key, `service_user_id` unique, both referencing existing
   tables, `enabled`, `created_at`). Owned by `nexoro_owner`, forced RLS, no grant to `nexoro_app`. The admin definer
   role gets only the column privileges and policies it needs.
2. **`nexoro_admin.enroll_dispatch(tenant, service_user)`** (purpose `platform_enroll_dispatch`; staff only, like
   `create_tenant`): in one transaction, insert the user (id only), an active `member` membership in that tenant, and
   the `dispatch_targets` row, plus the audit row. Idempotent for the same pair, so a retry after a failure is safe.
   Needs one extra policy and grant: membership insert with role `member` (today only `owner` is allowed).
3. **`nexoro_admin.dispatch_targets()`** (purpose `dispatch_discovery`): returns `(tenant_id, service_user_id)` for
   rows that are `enabled` where the tenant is `active`. Called by the worker with a context signed by the
   DISPATCHER's key, naming the nil workspace, as `ad4_0001` (global stop) already does for a platform-wide act.
4. **Worker:** a `DatabaseTargetSource` next to `StaticTargetSource`. With `NEXORO_DISPATCH_TARGETS` unset the worker
   reads the database each pass; set, it keeps today's explicit list (tests, dev stack). The existing ambiguity checks
   (a tenant or a service user listed twice) still apply to whatever the source returns.
5. **API:** after `create_tenant` the invite route (and the plain create route) calls `enroll_dispatch` with a fresh
   random service user id. If enrolment fails, the client exists but is not served; the response says so and staff
   retry through a new `POST /admin/tenants/{id}/dispatch` (idempotent). No client is ever served by accident.

## Decisions I need from you
| # | Question | Recommendation | Why it matters |
|---|---|---|---|
| D1 | The service user is a `users` row with NO sign-in account (a random id, never in Supabase). | Yes. | It can never log in, so it cannot be phished or impersonated. The worker acts as it only through signed contexts. |
| D2 | Who may call discovery? The database cannot tell the dispatcher key from the API key (both are `active` keys with a `kid`). | Accept: any valid signed context with purpose `dispatch_discovery`. | It leaks only tenant and service-user ids. A process that holds a signing key can already sign any context by design (S3). The alternative, a key-role column in the sec-owner table, is a larger change to the most protected table. |
| D3 | Enrolment as its own function, not folded into `create_tenant`. | Yes, separate. | `create_tenant`'s signature is pinned by tests and an approval; a second function leaves it alone and makes retry simple. |
| D4 | One migration (`dp1_0001`) holding the table and both functions. | Yes. | One review, one downgrade. The downgrade refuses once audit rows exist, as `ad1_0001` does. |

## What this does NOT need (to check, not assume)
- **No new role and no new DDL tag:** every statement kind (`CREATE TABLE`, `CREATE POLICY`, `CREATE FUNCTION`, `GRANT`,
  `REVOKE`, `ALTER TABLE`) is one `ad1_0001` already uses. `tests/test_inspection_event_triggers.py` must still pass
  unchanged; if a tag differs, a hook approval would be needed and I will stop and say so.
- **Not run anywhere hosted.** Order: write and test on a throwaway PostgreSQL, then apply to the dev database (needs
  your approval, as D1/dev-DB migrations are already pending), then staging at S8-T04 under its existing guarded tools.

## Tests planned (throwaway PostgreSQL)
- `enroll_dispatch`: staff only; a non-staff, expired, replayed or wrong-argument context is refused; the `member`
  role is the only one it can create; a second service user for the same tenant, or one user for two tenants, is
  refused; a repeat call for the same pair succeeds without a second audit row.
- `dispatch_targets()`: refuses an unsigned or non-discovery context; omits suspended tenants and disabled rows;
  `nexoro_app` cannot read the table directly.
- A new client's service user passes the dispatcher's own identity check (active, `member`, right tenant).
- Catalog check, role graph and gate-structure tests updated for the new objects; downgrade refused with audit rows.
- Worker: the database source is used only when the variable is unset; a database outage rests, never serves a stale
  list.
- End to end on the dev stack: Studio creates a client from an email (Supabase stand-in), the worker picks the
  tenant up on its next pass with no restart, the owner's task completes.

## Not known yet
Whether the worker's poll interval is short enough (a new client waits at most one pass); how many tenants one pass
can serve before it needs paging (fine for the pilot, not measured).
