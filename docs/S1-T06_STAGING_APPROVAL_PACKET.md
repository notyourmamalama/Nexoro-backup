# S1-T06 approval packet: apply the migration chain to the hosted staging database

> **STATUS 2026-12-06: EXECUTED by the owner on hosted staging (bootstrap, then the chain through `rw1_0001`); catalog check PASS. Evidence: `docs/evidence/S1-T06.md`. This packet is now a record, not a plan.**

Status: PREPARED, NOT RUN. Written 2026-12-06. Nothing here connected to any hosted database, read any credential value or ran a migration. The owner chose "prepare only" for this task.

## What S1-T06 needs
The whole chain (46 revisions, `ds1_0001` to `rw1_0001`) applied to the hosted test or staging database through the guarded runner, then the version row and constraints verified there (tracker criteria). A local result is not evidence about Supabase (`docs/DS1_SUPABASE_COMPATIBILITY.md`): rows 3, 4, 6, 8, 9, 14, 15 and 16 of that note are still UNKNOWN on a hosted project.

## Wait for (blockers)
1. **The chain is now final at `rw1_0001`.** S1-T15 is verified locally (2026-12-06); a later migration would change the target. Apply once, against the final chain (D1).
2. **The target.** `backend/.env.staging` names a project (reference, URL, admin URL; values not read for this packet). The owner must confirm which project it is and that it is not the dev or production project; the runner refuses a reference equal to those, and `--confirm-ref` must equal the configured reference.
3. **The amended bootstrap is NOT applied on staging (read-only preflight, 2026-12-06: no Nexoro role and no Nexoro schema exists).** The migration runner refuses until it is. The bootstrap (Stage 1.2c) therefore runs first, as its own approved step, and it sets the application role's password inside the server. `docs/SECURITY_PLAN.md` RR-2 (SCRAM verifier logging) is BLOCKED for that step: the 2026-12-06 staging settings inspection shows `auto_explain` logging bound values for calls over 10 s (ATTENTION), six libraries unassessed (`pg_cron`, `pg_net`, `pg_tle`, `pgsodium`, `plan_filter`, `plpgsql_check`) and an uninspectable Supavisor. No code enforces RR-2 (the bootstrap enforces only the T9 hook gate), so running it is the owner's explicit decision.
4. **Decisions for `docs/DECISIONS.md`.** The DDL-hook gate summary (event triggers `ensure_rls`, the `pgrst_*` triggers, `public.rls_auto_enable`) may report BLOCKED; that is the owner's decision, never recorded automatically. Also `createrole_self_grant`, pgcrypto's ACL in `extensions`, and role-level settings through the pooler (rows 3, 6, 14).
5. **Dev database is out of scope.** The dev database has `fl1_0001`, `dl1_0001` and other revisions applied by hand and holds data; this task does not touch it.

## Stage 0: bootstrap (must precede the steps below; not yet approved)
Nothing here has run. Each step needs the owner's explicit go-ahead.

0a. Render only, no connection (done 2026-12-06; 55 lines, ends in the password step with the verifier shown as `[REDACTED]`):
   `python -m app.db.bootstrap render --env staging`
   It creates five roles (`nexoro_owner`, `nexoro_sec_owner`, `nexoro_admin_definer`, `nexoro_auth_definer` NOLOGIN; `nexoro_app` LOGIN, connection limit 10), grants the four owner roles to `postgres` WITH INHERIT FALSE, SET TRUE, sets `nexoro_app` role settings, creates five schemas, tightens schema ACLs and default privileges per owner, then sets the `nexoro_app` password through a session-temporary function.
0b. RR-2 DECIDED 2026-12-06 (route 1, staging canary; `DECISIONS.md` "RR-2 staging canary result and decision"): the verifier fragments are absent from the Postgres and API logs exported by the owner, and the DDL control appears. Residual and accepted as open: pooler logs not exported, `auto_explain` over 10 s, six unassessed libraries, the canary is not the bootstrap's exact call. The bootstrap apply (0c) still needs the owner's separate go-ahead.
0c. Apply the bootstrap (one transaction, T9 hook gate inside it, any failure rolls back; needs `--confirm-ref`; `NEXORO_APP_DB_PASSWORD` must be set in `backend/.env.staging`): **DONE 2026-12-06 (44 statements, owner-run).**
   `python -m app.db.bootstrap apply --env staging --confirm-ref <ref>`
0d. Verify, read-only: `python -m app.db.bootstrap verify --env staging`, then re-run the preflight (it will now report the roles and schemas as present and empty). **`verify` DONE, all PASS; preflight re-run pending.**
0e. Record the result and the RR-2 decision in `docs/DECISIONS.md`. Only then continue with the steps below. There is no automatic teardown on staging (teardown is test-only).

## Steps, in order (each needs the owner's go-ahead; run by the owner or with them present)
Run from `backend`, with `$env:PYTHONPATH = "."`.

1. Render only, no connection, to review the exact statements:
   `python -m app.db.migrate render --env staging --from base --to rw1_0001`
2. Read-only preflight (one connection; `BEGIN READ ONLY`, rolled back; prints no host, reference or credential):
   `python -m app.db.staging_preflight`
   Expected: server major 16 or later, bootstrap present, schemas empty, hook-gate summary. Anything else stops here.
3. Owner records the hook-gate and the unknown-row decisions.
4. Apply (one transaction; any failure rolls everything back):
   `python -m app.db.migrate apply --env staging --confirm-ref <project reference> --from base --to rw1_0001`
5. Verify on staging, read-only: the version row is exactly `rw1_0001`; the catalog (forced RLS, exact grants, policies, function ACLs) equals the reviewed golden `backend/tests/golden/nexoro_catalog.json`; a signed tenant context reads through RLS and a viewer-signed context is refused a write (the S1-T15 behaviour); the application role can execute only what it should.
   **Tooling gap (2026-12-06):** no tool compares a HOSTED catalog with `tests/golden/nexoro_catalog.json` (57 relations, 464 constraints, 211 policies, 125 column grants, 58 table grants, 43 functions, 141 indexes, 10 schema grants, 2 triggers). The snapshot queries live in `tests/test_pg_catalog_golden.py` and run only against a local cluster; `staging_preflight` and `bootstrap verify` accept only their own fixed queries. A read-only staging catalog check must be written and reviewed BEFORE the chain apply, or the apply cannot be verified. The viewer-write refusal needs a login as `nexoro_app` (password untested) plus a signed tenant context, so it is a separate, later step.
6. Record the evidence (`docs/evidence/S1-T06.md`) and only then mark the task.

## Rollback
- A failed apply leaves nothing behind (single transaction).
- After a successful apply: `python -m app.db.migrate rollback --env staging --confirm-ref <reference> --from rw1_0001 --to base`. It refuses while data exists, so rollback is only an option on a fresh, empty staging database.
- If staging is later given data, forward fixes replace rollback.

## What does not count
A local run, the throwaway-cluster tests, the render step and the preflight are not "the chain applied to staging". The task stays IMPLEMENTED, UNVERIFIED until step 4 and 5 have run.

## Not covered
Hosted deployment of the API and worker (S8-T04), backups and restore (S8-T08), and application of `rw1_0001` to the dev database.
