# DS-1 and Supabase: compatibility findings (2026-11-13)

Scope: can DS-1 (`DECISIONS.md` S3a; migration `ds1_0001`; amended bootstrap) work on Supabase? This
note is built from **public documentation** and from **facts Phase 1 already recorded from read-only
inspections of the two projects** (`DECISIONS.md`, "Stage 1.2a/1.2b"). Nothing was read from either
project, no environment file or secret was opened, and no endpoint was called for this note.

**A local PostgreSQL result is not Supabase evidence.** The local run (17.12) proves PostgreSQL
semantics only. Every row below says where its evidence comes from.

Statuses: **PASS** (documented or recorded, and consistent with DS-1), **FAIL** (documented to break
DS-1 as configured), **UNKNOWN** (not documented, or not recorded), **N/A**.

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Server version is 16 or later (DS-1 uses `GRANT ... WITH INHERIT FALSE, SET TRUE`, new in PostgreSQL 16) | **PASS** | Recorded by the Stage 1.2b inspection: "Server PostgreSQL 17 (`170011`)" (DECISIONS). PostgreSQL 16 release notes: "Add GRANT to control permission to use SET ROLE" ([postgresql.org/docs/release/16](https://www.postgresql.org/docs/release/16)). Supabase's public docs do not state the version. |
| 2 | `postgres` may create roles | **PASS** | Recorded in Stage 1.0 (DECISIONS): `postgres` has `CREATEROLE` and `CREATEDB`, has `BYPASSRLS`, and is not a superuser. Supabase's roles page says only "The default Postgres role. This has admin privileges." ([supabase.com/docs/guides/database/postgres/roles](https://supabase.com/docs/guides/database/postgres/roles)), so the project record is the evidence. |
| 3 | The bootstrap's `GRANT <owner roles> TO postgres WITH INHERIT FALSE, SET TRUE` is allowed, and `postgres` still does not inherit the owner roles | **PASS on staging** | PostgreSQL 16 gives a `CREATEROLE` non-superuser `ADMIN OPTION` on roles it creates, "with SET FALSE, INHERIT FALSE" ([role-attributes](https://www.postgresql.org/docs/current/role-attributes.html)), which is what the explicit GRANT needs. But the setting `createrole_self_grant` can add automatic `INHERIT`/`SET` ([runtime-config-client](https://www.postgresql.org/docs/current/runtime-config-client.html)), and Supabase's value is not documented or recorded. If it includes `inherit`, the Phase 1 catalog check "postgres does not INHERIT" would fail. **Check (read-only):** `SHOW createrole_self_grant;`. **Staging update (2026-12-06):** a read-only settings inspection of the STAGING project showed `createrole_self_grant` is empty (source: default), so `postgres` gets no automatic `INHERIT` or `SET`. The bootstrap's own post-grant catalog check still applies. Not a TEST-project result. |
| 4 | Supabase's `supautils` extension does not restrict `CREATE ROLE nexoro_*`, `GRANT`, `SET ROLE` | **UNKNOWN** | Docs: "With our `Supautils` extension (installed automatically for all Supabase projects), the `postgres` user has the ability to create and manage event triggers." ([event-triggers](https://supabase.com/docs/guides/database/postgres/event-triggers)). Nothing documents what it restricts for roles. |
| 5 | pgcrypto is installed in schema `extensions` | **PASS** | Recorded in Stage 1.0 (V2): pgcrypto 1.3 in `extensions`, one HMAC-SHA256 on a dummy message matched a Python reference (limited to that test). Docs: "Most extensions are installed under the `extensions` schema, which is accessible to `public` by default." ([extensions](https://supabase.com/docs/guides/database/extensions)). The pgcrypto page itself returned 404. |
| 6 | `nexoro_sec_owner` can use `extensions.hmac` (needs USAGE on the schema and EXECUTE on the function) | **PASS on staging** | No ACL for `extensions` or its functions is documented. The migration grants both as `postgres`, but a GRANT by a role that holds the privilege **without** grant option only raises a warning ("no privileges were granted") and continues. The migration now checks the privilege it actually ends up with and fails the whole transaction with a clear message if it is missing (`verify the effective pgcrypto access`). **Check (read-only):** `has_schema_privilege`/`has_function_privilege` for `postgres` and `PUBLIC`, and the grant options. If it fails, the fallback (needs approval) is an HMAC built from the built-in `sha256()`. **Staging update (2026-12-06):** read in the staging SQL editor by the owner: `postgres` has `USAGE` on `extensions` and `EXECUTE` on `extensions.hmac(bytea,bytea,text)`; `PUBLIC` has `EXECUTE` but no `USAGE`; `hmac` ACL `{=X/postgres,postgres=X*/postgres,dashboard_user=X/postgres}` (grantable), schema ACL `{postgres=UC/postgres,anon=U,authenticated=U,service_role=U,dashboard_user=UC}`. Ownership is inferred from the ACL grantors, not queried. So `postgres` can grant `USAGE` on the schema to `nexoro_sec_owner`, which it needs; `EXECUTE` already comes through `PUBLIC`. The migration's own effective-access check remains. |
| 7 | RLS, `FORCE`, policies calling a `SECURITY DEFINER` function, column privileges, referential-integrity checks | **PASS** | PostgreSQL docs: policy expressions "are run ... with the privileges of the user running the query"; `FORCE` makes the owner subject to RLS; "Referential integrity checks ... always bypass row security" ([ddl-rowsecurity](https://www.postgresql.org/docs/current/ddl-rowsecurity.html), [createpolicy](https://www.postgresql.org/docs/current/sql-createpolicy.html)). Supabase's own examples use the same pattern: `security definer set search_path = ''`, `revoke execute ... from authenticated, anon, public` ([custom claims and RBAC](https://supabase.com/docs/guides/database/postgres/custom-claims-and-role-based-access-control-rbac)). The DS-1 functions follow the PostgreSQL guidance: fixed `search_path` with `pg_temp` last, revoke `PUBLIC`, grant in the same transaction ([createfunction](https://www.postgresql.org/docs/current/sql-createfunction.html)). Executed locally on 17.12: not Supabase. |
| 8 | The existing event trigger `ensure_rls` (calls `public.rls_auto_enable`) does not block or alter `CREATE TABLE` in `nexoro` and `nexoro_sec` | **N/A on staging** | Recorded: `ensure_rls` fires on `CREATE TABLE`, `CREATE TABLE AS`, `SELECT INTO`; function owner `postgres`, `SECURITY DEFINER`, `search_path = pg_catalog`; it references `pg_event_trigger_ddl_commands()` and `ROW LEVEL SECURITY`. **Its body, and which schemas it acts on, are not recorded.** The documented example only acts on `public`, uses `ENABLE` (not `FORCE`) and re-raises on failure ([event-triggers](https://supabase.com/docs/guides/database/postgres/event-triggers)); the docs do not say Supabase installs it. If the real body acts on every schema, it would run as `postgres`, which does not inherit `nexoro_owner` (`INHERIT FALSE`), so its `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` would fail and abort the `CREATE TABLE`: the migration would fail closed, not leak. **Check (read-only, already an approval gate R7):** the function's definition. **Staging update (2026-12-06):** the read-only staging preflight found neither `ensure_rls` nor `public.rls_auto_enable`, so the risk does not exist there. The policy now treats both as optional if absent (DECISIONS, 2026-12-06); if either appears it is checked in full. Still applies to any project that has them (the TEST project does). |
| 9 | The six `supabase_admin` event triggers (`pgrst_ddl_watch`, `pgrst_drop_watch`, `issue_*`) do not break the bootstrap or migration DDL | **PASS on staging (by review; not run)** | Recorded: `pgrst_ddl_watch` fires on all `ddl_command_end` tags (`GRANT`, `CREATE FUNCTION`, `CREATE SCHEMA`, `DROP OWNED`...), `pgrst_drop_watch` on `sql_drop`; their behavior for non-`postgres` executing roles is "unverified and gated by R7". The Supabase docs name none of them. DS-1 adds more of the same DDL kinds, so it inherits this gate and adds nothing new. **Staging update (2026-12-06):** the owner supplied the full text of the six staging hook functions. `pgrst_ddl_watch` and `pgrst_drop_watch` only issue `NOTIFY pgrst, 'reload schema'` (SECURITY INVOKER, `search_path` empty, no dynamic SQL); the four `issue_*` triggers fire on `CREATE EXTENSION` only, which the bootstrap and migration do not run. The staging preflight gate is clean against reviewed approvals. This is static review, not a run: behavior for the non-`postgres` executing roles is settled only by the apply. |
| 10 | Transaction-scoped context: `set_config('app.ctx', ..., true)` and the transaction id | **PASS (PostgreSQL semantics)** | `txid_current()` returns the top-level transaction id, also inside a subtransaction (the verifier's `EXCEPTION` block opens one) ([functions-info](https://www.postgresql.org/docs/current/functions-info.html)). Note: that page lists the `txid_*` functions as "still supported for backward compatibility, but may be removed from a future release"; the replacement is `pg_current_xact_id()`. Still available in 17 and 18; recommended change at the next S3 design revision, not made now. |
| 11 | Session pooler (port 5432), the approved Phase 1 mode | **PASS (documentation)** | Supabase: "Direct connections and session mode support all four" session-state features; Supavisor FAQ: "It supports prepared statements in session mode." ([connection-management](https://supabase.com/docs/guides/database/connection-management), [Supavisor FAQ](https://supabase.github.io/supavisor/faq/)). Not tested against the project (V5). |
| 12 | Transaction pooler (port 6543) | **FAIL as configured** | Supabase: the shared pooler "doesn't support prepared statements in transaction mode"; Supavisor: transaction mode "assigns a connection to a client for the duration of a single transaction" ([connecting-to-postgres](https://supabase.com/docs/guides/database/connecting-to-postgres), [pool modes](https://supabase.github.io/supavisor/configuration/pool_modes/)). psycopg 3 prepares a statement server-side after 5 runs by default, and the engine does not disable that. A transaction-local `set_config` and a single explicit transaction fit the pinning model, but that is inference. **`build_directories` refuses port 6543.** Allowing it needs `prepare_threshold=None` plus a live test. |
| 13 | A custom role connects through the pooler as `<role>.<project-ref>` | **PASS (documentation)** | "the username is `[ROLE].[PROJECT-REF]`" (connecting-to-postgres); matches `build_app_url` (`nexoro_app.<ref>`). |
| 14 | Role-level settings (`ALTER ROLE ... SET search_path / timeouts`) take effect through the pooler | **UNKNOWN** | Not stated in any page read. DS-1's SQL is fully schema-qualified and does not depend on `search_path`; the Phase 1 timeouts do depend on it (a Phase 1 item, V5). |
| 15 | Migration compatibility: one transaction as `postgres` with `SET LOCAL ROLE` per owner | **UNKNOWN on Supabase** | Works on local 17.12 (including the temporary `nexoro_owner` grant for `CREATE POLICY`, revoked in the same transaction). On Supabase it depends on rows 3, 4, 6, 8, 9. Online migrations stay disabled. |
| 16 | Rollback compatibility | **UNKNOWN on Supabase** | Works locally, refuses while data exists. `DROP` fires `sql_drop` event triggers (row 9). |
| 17 | New schema `nexoro_auth` is not reachable through the Data API | **N/A / by design** | The Data API is disabled and unreachable (E1); the bootstrap revokes `anon`, `authenticated`, `service_role` on the schema, as for every Nexoro schema. A stronger probe against a real table is still outstanding (V4). |

## Local model results (PostgreSQL 17.12, loopback, then deleted): NOT Supabase evidence

`backend/tests/test_principal_live.py` ran 40 tests, all passing. The scenarios that model the UNKNOWN rows:

- Row 6, three models of who may use pgcrypto: (a) `postgres` holds it WITH grant option: upgrade works;
  (b) open to PUBLIC, `postgres` without grant option: the GRANT only warns, access comes through PUBLIC,
  the effective-privilege check passes; (c) `postgres` holds it WITHOUT grant option and nobody else: the
  check raises `DS-1 prerequisite: nexoro_sec_owner cannot use pgcrypto hmac` and nothing is left behind.
- Row 8, three models of `rls_auto_enable`: the documented form (public only, `ENABLE`): the upgrade works
  and the trigger is live (a `public` table gets RLS); a form acting on every schema: the **upgrade fails
  closed** inside the trigger (`postgres` has no USAGE on `nexoro_sec` and does not inherit
  `nexoro_owner`) with nothing left behind. The real function body decides which of these applies.
- Row 9, a model of `pgrst_ddl_watch` and `pgrst_drop_watch` (`search_path = ''`): upgrade and rollback run.
- The wiring end to end: `load_context_key` -> `build_directories` -> `create_app(directories=...)` ->
  HTTP, with 200, 401, 403 and 404 as designed, on the real functions.

These show how the migration behaves **under the model**. They do not show how Supabase behaves.

## What was NOT done

No Supabase project, environment file or live endpoint was touched, so no row above is "verified on
Supabase"; rows 2, 5, 1 rest on Phase 1's earlier read-only records. The four read-only checks that
would settle the UNKNOWN rows are: `SHOW createrole_self_grant` (3), the ACL of `extensions` and
`extensions.hmac` (6), the definition of `public.rls_auto_enable` (8), and the existing R7 review of
the six other triggers (9). They are SELECT-only and belong to the Stage 1.2b inspection procedure,
which needs its own authorization.

Sources: Supabase [extensions](https://supabase.com/docs/guides/database/extensions),
[roles](https://supabase.com/docs/guides/database/postgres/roles),
[event triggers](https://supabase.com/docs/guides/database/postgres/event-triggers),
[connecting to Postgres](https://supabase.com/docs/guides/database/connecting-to-postgres),
[connection management](https://supabase.com/docs/guides/database/connection-management),
[Supavisor pool modes](https://supabase.github.io/supavisor/configuration/pool_modes/),
[Supavisor FAQ](https://supabase.github.io/supavisor/faq/); PostgreSQL
[CREATE FUNCTION](https://www.postgresql.org/docs/current/sql-createfunction.html),
[row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html),
[CREATE POLICY](https://www.postgresql.org/docs/current/sql-createpolicy.html),
[role attributes](https://www.postgresql.org/docs/current/role-attributes.html),
[client settings](https://www.postgresql.org/docs/current/runtime-config-client.html),
[system information functions](https://www.postgresql.org/docs/current/functions-info.html),
[release 16](https://www.postgresql.org/docs/release/16).
