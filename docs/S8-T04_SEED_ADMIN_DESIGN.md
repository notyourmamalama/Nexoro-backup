# S8-T04: seed the first platform administrator on STAGING (design)

Status: APPROVED (D1 to D5, 2026-12-25). Built and tested offline; NOT run on staging. Running `--apply` needs a separate approval.

Build notes: the owner cannot insert into `audit_logs` under FORCE RLS either, so the tool switches FORCE off on both
`users` and `audit_logs` inside the one transaction (D4 answered offline: the audit row is written, or nothing is).
The once-only and user-exists guards, and the final admin count, run while FORCE is off, because the owner sees no
rows under FORCE. The policy list is compared by name before and after. `tests/test_gate_structure.py` lists
`seed_admin.apply` as a fifth reviewed caller of the gated transaction runner.

## Problem
Staging has no tenant, so the authenticated smoke check, the viewer-write refusal check and the
tenant-data check cannot run. Every way to create a tenant needs an existing active platform admin
(`nexoro_admin.create_tenant` checks `users.is_platform_admin` and a signed admin claim). Nothing can
create that first admin:

- `nexoro.users` has RLS and FORCE RLS. Read from the staging catalog on 2026-12-25: the only INSERT policy
  (`ad1_users_insert`) is for `nexoro_admin_definer` and inserts `id` only; `rl1_users_update` has
  `WITH CHECK false`; the SQL-editor role `postgres` has SELECT only.
- The repo has no promotion path and no seed script, although `SECURITY_PLAN.md` ADM-C1 expects one
  ("changes only through a seed script or an existing platform admin, every change audited").

Supabase Auth user for the demo (synthetic, already created by the owner): `b009d523-c7de-4154-b13b-47eb90bfcb11`.

## Proposal: one small, audited, once-only tool
`python -m app.db.seed_admin --env staging --confirm-ref <ref> --user-id <uuid> [--apply]`

Creates exactly one `nexoro.users` row (`id`, `is_platform_admin = true`) plus one audit row.
The tenant is then created through the real admin API (`POST /tenants`) by that user's own token, so the
hosted signing path is exercised and nothing else is seeded by hand.

### How the single write is done (D2)
Same pattern the migrations already use (`migrate._as_owner`: `SET LOCAL ROLE nexoro_owner`), in one
transaction, through the existing `bootstrap._run_in_transaction` so the T9 hook gate runs first:

1. `SET LOCAL ROLE nexoro_owner`.
2. `ALTER TABLE nexoro.users NO FORCE ROW LEVEL SECURITY` (the owner is then exempt; RLS stays enabled).
3. `INSERT INTO nexoro.users (id, is_platform_admin) VALUES (:user, true)`.
4. `ALTER TABLE nexoro.users FORCE ROW LEVEL SECURITY`.
5. Insert the audit row (function `seed_first_platform_admin`, detail = user id, fresh nonce).
6. Post-conditions asserted inside the transaction, rollback on any failure: RLS enabled AND forced again;
   exactly one platform admin exists and it is `:user`; the policy list on `users` is unchanged.

`ALTER TABLE` takes an ACCESS EXCLUSIVE lock held to commit, so no other session can see the table
unforced. No policy, grant or function is created or changed. If step 2 or 3 lacks a privilege the whole
transaction fails and nothing is written.

### Guards (D3)
- Staging only; `--confirm-ref` must equal the project ref; no `test` or production path.
- Dry run by default: prints the statements and the pre-checks, writes nothing; `--apply` required.
- Refuses if ANY platform admin already exists (once only), if the user id is not a UUID, or if the user
  row already exists. It never promotes or demotes an existing user (no UPDATE path).
- Reads credentials only from `backend/.env.staging` like `migrate`; prints no secret.
- Pre-check is read-only and prints: recorded revision, RLS flags, admin count, user row present or not.

## Decisions
- **D1 Tool, not a migration.** A permanent SECURITY DEFINER "make admin" function would be standing
  attack surface; a one-shot tool leaves none. Rejected: a migration, loosening `postgres` grants,
  disabling RLS by hand in the SQL editor.
- **D2 Method** as above (owner role, FORCE toggled inside one transaction, assertions).
- **D3 Guards** as above.
- **D4 Audit.** The audit row is written in the same transaction if the owner role may insert into
  `audit_logs` (it is append-only; only the function owner may insert today). If it may not, the tool
  refuses to run rather than skipping the audit, and the fix is a separate design. Offline tests decide this
  before anything runs on staging.
- **D5 Process.** I build and test it offline (fake connection plus the existing real-Postgres test
  fixtures if available). Running `--apply` on staging, and creating the tenant, each need your explicit
  approval. The audit row and a DECISIONS.md line record who approved the seeding.

## Not proven
Whether `nexoro_owner` can toggle FORCE RLS and insert on staging (the apply is all-or-nothing, so a
failure writes nothing). Whether the owner may insert into `audit_logs` (checked offline in D4). That
the Auth user exists (the database has no foreign key; the tool cannot know).
