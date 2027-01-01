# Nexoro — Approved Architecture Decisions

This file records decisions approved by the project director. Where it differs from
`ARCHITECTURE_PROPOSAL.md`, **this file wins**.

Approval date: 2026-11-09 (Phase 0 approved with amendments).

---

## D1 — Infrastructure
- Hosted **Supabase** provides PostgreSQL, Auth and Storage.
- Native PostgreSQL installation is **not required for Phase 0**.
- Hosted **Redis** is introduced only when the job queue is introduced. No Memurai.
- Celery is **not** assumed to work on Windows (the Celery FAQ states Windows is unsupported since 4.x).

## Worker execution
- The `JobQueue` abstraction is preserved; business logic never imports Celery directly.
- The production AI runtime runs on **Linux in the cloud** (Render).
- Local development stays lightweight: `FakeProvider` and fast local tests.
- Real Celery execution is tested in a Linux environment (CI or a Render staging worker).
- No Docker or WSL required on the development laptop.

## D2 — Frontend
- One Next.js application with `/studio` (Master Studio) and `/app` (Client Workspace) sections.

## D3 — Database and security
- FastAPI owns all business database access. Supabase Auth and Storage are separate services.
- Privileged credentials (Supabase service-role key, DB passwords, encryption keys) are **never** exposed to the frontend.
  Only variables prefixed `NEXT_PUBLIC_` reach the browser, and only public values may use that prefix.
- Tenant-scoped repositories + backend authorization + cross-tenant security tests.
- The RLS design must be reviewed carefully. Outcome: see **Security decisions S1–S6** below.
- The verification status of every security control, and the release gate for real customer data and
  integrations, are tracked in [`SECURITY_PLAN.md`](SECURITY_PLAN.md).

## D4 — AI provider
- Official `anthropic` SDK behind our own `LLMProvider` interface. `FakeProvider` for deterministic tests.

## D5 — LangGraph checkpointing
Approved with required tests: approval/resume, pause/resume, termination, duplicate job delivery,
worker recovery. Supabase connection-pool compatibility must be verified before choosing a connection mode.

## D6 — Client accounts
- Invite-only account creation from Master Studio.

## D7 — AI model selection
- Opus is **not** the default Boss model. Model IDs are configurable.
- Token and cost tracking with configurable spending limits.
- `FakeProvider` until real API calls are needed.

## D8 — Python
- Python **3.12**, pinned with uv (`backend/.python-version`).

---

## Phase 0 scope (approved)
In scope: Git, repository initialisation, approved monorepo structure, Next.js skeleton, FastAPI
skeleton with `/health`, environment configuration and `.env.example`, linting, formatting and basic
frontend/backend tests.

Explicitly out of scope: PostgreSQL, Redis, Docker, WSL, Playwright, LangGraph, real Anthropic API
calls, agent execution. Must stay compatible with the 8 GB RAM Windows 11 development machine and
install only dependencies Phase 0 needs.

---

## Phase 0 follow-ups (approved 2026-11-09)
- The repository was moved to `C:\Nexoro` (NVMe SSD). `D:\Nexoro` is kept unmodified as a backup.
- Git identity is repository-local: `Nexoro <nexoro83@gmail.com>`.
- Frontend type checking runs `next typegen && tsc --noEmit`, so it also works on a fresh checkout / CI
  (commit `c80dcaf`).

---

## Security decisions (director review 2026-11-09)

**Status labels.** **APPROVED** = agreed architecture. **APPROVED IN PRINCIPLE** / **CONDITIONAL** =
agreed direction with stated conditions. **VERIFY** = an assumption that must be proven against a real
Supabase project in Phase 1 before anything relies on it (see S6). **Nothing in this section is
implemented yet.**

### S1 — Tenant isolation layers (APPROVED)
1. FastAPI authorization is the primary control (authentication, active user, tenant membership, role
   permissions). RLS is defence in depth that catches application bugs.
2. Tenant-scoped repositories: tenant data cannot be queried without a tenant context.
3. PostgreSQL RLS on every tenant table, `ENABLE` + `FORCE`. The app connects as `nexoro_app`:
   `NOBYPASSRLS`, owns no tables. `postgres` / `service_role` credentials are used only for migrations and
   Supabase Auth admin calls, never for business queries.
4. Composite foreign keys `(…_id, tenant_id)` so relationships can never cross tenants.
5. Nexoro schemas (`nexoro`, `nexoro_sec`, `nexoro_admin`) are not exposed through Supabase's Data API.
   All privileges are revoked from `anon` and `authenticated`.
6. Platform-admin status comes only from `nexoro.users.is_platform_admin`. It never comes from JWT claims
   (Supabase `user_metadata` can be edited by the user) or from client input.
7. The `app.is_platform_admin` setting is **dropped**. No database setting acts as a blanket RLS bypass.
8. Session settings are transaction-local only (`set_config(…, true)`). A missing or empty context fails
   closed: zero rows readable, all writes rejected.

### S2 — Why a raw `app.tenant_id` setting is insufficient
PostgreSQL accepts any two-part setting name such as `app.tenant_id` as a placeholder, and an ordinary
session can set it. Anything able to run SQL as `nexoro_app` could therefore claim any tenant: an SQL
injection bug, a leaked database password, or a stray raw `SET` in our code. **VERIFY:** that
`nexoro_app` can set placeholder settings on Supabase, and whether `GRANT SET ON PARAMETER` restricts
placeholders (expected: it does not).

### S3 — Signed, transaction-bound tenant context (APPROVED IN PRINCIPLE)
Replaces the raw setting. Per database transaction:

1. The backend authenticates and authorizes the request first (S1.1).
2. The first statement of the transaction is `SELECT txid_current()`.
3. The backend builds the payload `{v, kid, kind, tenant_id, user_id, txid, exp}` and signs it with
   **HMAC-SHA256**, using the key identified by `kid`. `exp` is short: issue time + 30 s.
   `kind` is one of:
   - `tenant`: a member acting in their own tenant.
   - `admin_tenant`: a platform admin acting on one named tenant.
   - `platform_admin`: may call S4 admin functions only. It carries no tenant, so ordinary tenant
     policies return nothing.
   - `principal` (DS-1, S3a): identifies the authenticated user to the identity lookup only. It carries
     no tenant and no role, so tenant policies return nothing for it.
4. The backend runs `SELECT set_config('app.ctx', :token, true)` (transaction-local, bound parameter).
5. RLS policies compare `tenant_id = (SELECT nexoro_sec.current_tenant_id())`. The sub-select makes
   PostgreSQL evaluate the check once per statement rather than per row (**VERIFY** with `EXPLAIN`).
6. `nexoro_sec.current_tenant_id()` is a `SECURITY DEFINER` function owned by the non-login role
   `nexoro_sec_owner`, with `search_path = pg_catalog, pg_temp`. Inside PostgreSQL it:
   - returns NULL if no context is set (no rows readable, writes rejected);
   - **raises an authorization error** for a present but invalid or tampered context (APPROVED). The
     error uses SQLSTATE `42501` (`insufficient_privilege`) with a fixed, generic message. It never
     includes the token, key material, tenant or user identifiers, or which check failed. The backend
     maps it to a generic HTTP 403 and records an audit event without the token. Invalid cases:
     - malformed token, or unknown or revoked `kid`;
     - HMAC mismatch, compared via a double-HMAC so the comparison takes the same time whether or not the
       signature is valid;
     - **`txid` ≠ `txid_current()`**: the transaction-ID check happens inside PostgreSQL;
     - `exp` < `clock_timestamp()`;
     - user missing or inactive;
     - **membership re-check fails**: `tenant` requires an active `memberships` row for
       (user, tenant); `admin_tenant` and `platform_admin` require `users.is_platform_admin`;
   - otherwise returns `tenant_id`.
7. **Keys and rotation.** Keys live in `nexoro_sec.context_keys(kid, secret, status: active | retiring |
   revoked, created_at)`. Only `nexoro_sec_owner` can read the table; it has no grants. The backend holds
   the current `kid` and key in its environment, separate from the database password. Keys are loaded by
   a bootstrap script from the environment, never through migrations or git. Rotation:
   1. insert the new key as `active`;
   2. deploy the backend signing with the new `kid`;
   3. mark the old key `retiring` (still verified);
   4. mark the old key `revoked` after the grace period.
8. **Never log tokens or keys.**
   - SQLAlchemy engine with `hide_parameters=True` and no SQL echo outside local development.
   - A logging redaction filter for `app.ctx`.
   - Verifier error messages never include the token.
   - **VERIFY** Supabase Postgres logging (`log_statement`, error-statement logging and parameter
     logging) to confirm tokens are not recorded server-side.
9. **Transactions stay short.** The 30 s expiry is checked against `clock_timestamp()`, so long-running
   agent work must use many short transactions, never one long transaction.

**What S3 protects against.**
- A forged context: it cannot be created without the key.
- A replayed context: it is valid only inside the transaction whose ID it carries, and only for about
  30 s.
- A leaked `nexoro_app` password alone: it no longer exposes any tenant's data.
- A backend bug that signs the wrong tenant: the in-database membership re-check rejects it.

**Explicit limitation: SQL injection within the authorized tenant.** S3 limits *cross-tenant* SQL
injection; it does **not** stop arbitrary SQL from reaching data *within* the currently authorized
tenant.
- Injected SQL runs inside a transaction that already carries a valid context for the current tenant.
- It can therefore read or modify any rows that tenant's context and `nexoro_app`'s grants allow,
  including tables the endpoint never meant to touch.
- It cannot switch to another tenant: it cannot sign, and it cannot reuse a token in another transaction.
- Injection in a `platform_admin` request could call S4 functions within their narrow scope.
- Preventing injection itself still depends on parameterized queries and the ORM, no dynamic SQL from
  input, and least-privilege table and column grants.

**Costs.**
- One extra round trip per transaction for `txid_current()`.
- `txid_current()` assigns a transaction ID even to read-only transactions, which increases XID
  consumption. Autovacuum handles wraparound; monitor it (**VERIFY**).
- Per-statement HMAC verification and a membership lookup (**VERIFY** overhead).

**Not protected by S3 (trusted or out of scope).**
- Full backend compromise: the backend holds both the key and the database password.
- Leaked `service_role` or `postgres` credentials.
- Supabase operators.
- A malicious platform admin (audited, not prevented).
- Referential-integrity side channels: unique and foreign-key checks bypass RLS. Mitigations: per-tenant
  uniqueness `(tenant_id, …)`, random UUIDs, generic error messages.
- Cross-tenant resource exhaustion: handled by application limits.
- Data outside PostgreSQL (Storage, Redis, logs, LangGraph checkpoints, third-party APIs). Each needs its
  own controls.

### S3a — Principal lookup under RLS (DS-1; implemented; exercised on a local PostgreSQL 17.12, NOT verified on Supabase)
**Problem.** `nexoro_app` is `NOBYPASSRLS` and `users`, `memberships` and `tenants` are `FORCE ROW LEVEL
SECURITY`. Without a tenant context they return nothing, but the tenant context needs the user and the
tenant first (the same applies to the S3 membership re-check). Today this fails closed: every login would
be a 401. The lookup must run under a different, narrow identity, and must not become an oracle for
arbitrary user ids.

**Design (implemented in `backend/app/db/principal_sql.py`, migration `ds1_0001`).**
1. **Role and schema (bootstrap).** `nexoro_auth_definer` (`NOLOGIN`, `NOBYPASSRLS`, `NOINHERIT`, a
   member of nothing) owns schema `nexoro_auth` and holds `USAGE` on `nexoro` and `nexoro_sec` only.
   `postgres` may `SET ROLE` to it (`INHERIT FALSE`), like the other owner roles. `nexoro_app` gets
   `USAGE` on `nexoro_auth`.
2. **Signed principal context.** The backend signs `{kind: principal, user_id, txid, exp, kid}`
   (HMAC-SHA256, 30 s, bound to `txid_current()`, key in `nexoro_sec.context_keys`) and sets it with
   `set_config('app.ctx', <token>, true)` as a bound parameter. The user id signed is the verified token
   subject. `nexoro_sec.verified_principal()` (`SECURITY DEFINER`, owned by `nexoro_sec_owner`, the only
   reader of the keys) returns it, NULL when there is no context (zero rows downstream), and raises
   `42501` with a fixed message for anything invalid (bad format, wrong `kind`, unknown or revoked
   `kid`, bad HMAC, wrong `txid`, expired or more than 60 s ahead).
3. **Policies.** Read-only (`FOR SELECT TO nexoro_auth_definer`), conditioned on the VERIFIED principal:
   `users.id`, `memberships.user_id`, and `tenants.id IN (the principal's memberships)`. No policy exists
   for `nexoro_app`, which also holds no table privilege: it can reach identity data only through the
   functions.
4. **Functions** (`SECURITY DEFINER`, owner `nexoro_auth_definer`, `search_path = pg_catalog, pg_temp`,
   every object schema-qualified, fixed return columns): `nexoro_auth.get_active_user(user_id)`,
   `resolve_membership(user_id, tenant_id)`, `list_active_memberships(user_id)`. Each requires its
   `user_id` argument to equal the verified principal (`42501` otherwise) and returns only an active user,
   an active membership, in an active (non-suspended) tenant. `EXECUTE` is revoked from `PUBLIC`, `anon`,
   `authenticated` and `service_role`, and granted to `nexoro_app` only, in the same transaction as the
   creation (S4 checklist items 1 to 4).
5. **Python.** `PostgresUserDirectory` and `PostgresMembershipDirectory`
   (`backend/app/db/directories.py`) implement the frozen `UserDirectory` and `MembershipDirectory`
   unchanged. Any driver error, refused context or contradictory row is a generic 503, never an
   authorization decision.

**Why not the alternatives.** A login role with `BYPASSRLS` breaks S1.3. An unsigned `app.user_id` is the
S2 problem. `service_role` and `postgres` are barred by S1.3. Supabase's `authenticated` role is barred by
S1.5.

**Not changed.** The frozen Phase 2 contract files and their hashes. `admin_tenant` (DS-14), the S3 tenant
context itself (Stage 1.4) and all tenant-data policies. The bootstrap is amended (a fifth role and
schema) and is **not applied to either Supabase project**: it needs its approval fingerprint refreshed
before Stage 1.2c.

**Evidence (2026-11-13).** The amended bootstrap, the migration, its rollback and 34 tests
(`backend/tests/test_principal_live.py`) were executed against a throwaway PostgreSQL 17.12 on
127.0.0.1, with a role modelled on Supabase's `postgres` and pgcrypto in a schema `extensions`. The live
run found and fixed one defect (rollback order). Six deliberate breakages of the controls (argument
binding, `txid`, revoked keys, `kind`, expiry, an open policy) each made the live tests fail. This proves
the SQL behaves as designed on PostgreSQL. It does NOT prove it on Supabase: see V11, V14 and the pooler
part of V15.

**Supabase compatibility, 2026-11-13** (documentation and Phase 1's own recorded facts; nothing was read
from a project): assessed row by row in `docs/DS1_SUPABASE_COMPATIBILITY.md`. PASS: server version 17,
`postgres` can create roles, pgcrypto in `extensions`, RLS and `SECURITY DEFINER` semantics, session
pooler, custom role through the pooler. **FAIL as configured: the transaction pooler (6543)**, because
psycopg prepares statements server-side (`build_directories` refuses that port). **UNKNOWN:**
`createrole_self_grant`, supautils restrictions, the ACL of `extensions.hmac` (the migration now verifies
the effective privilege and fails closed), the body of `public.rls_auto_enable` and the six
`supabase_admin` event triggers (R7), role-level settings through the pooler. The approval request for the
bootstrap change is `docs/DS1_BOOTSTRAP_APPROVAL.md`. `txid_current()` is deprecated upstream (still
supported in 17 and 18); moving to `pg_current_xact_id()` is recommended at the next S3 revision.

**Application wiring.** `create_app(directories=...)` is the only way real directories reach the app; the
default installs none (every request is refused), production accepts only the PostgreSQL-backed ones, and
`load_context_key` reads the signing key only from a mapping its caller passes. **Left disabled, by
decision:** there is no approved production source for the `nexoro_app` credentials (the only loader reads
the dev or test env file behind the Part C guard) and no key-loading script for `nexoro_sec.context_keys`.

**Residual risks and limits.**
- Anyone who can run SQL as `nexoro_app` AND holds a valid signed context can look up that one user.
  Without the key they can look up nobody.
- A backend bug that signs the wrong user id is not caught by the database (the same limit S3 states
  for tenants).
- `nexoro_sec.verified_principal()` shares the 30 s, same-transaction replay window of S3.
- Rollback refuses while any identity table or signing key holds data; it never uses `CASCADE`.
- `GRANT USAGE ON SCHEMA extensions` and `EXECUTE ON extensions.hmac` to `nexoro_sec_owner` touch a
  Supabase-managed schema; whether `postgres` may grant them is untested (V11).

### S3b - Tenant context in SQL (Stage 1.4; amends S3; director-approved 2026-11-16; offline only, NOT applied anywhere)
**Decision.** S3 left open which role performs the in-database membership re-check, because the identity
tables are forced-RLS and only `nexoro_auth_definer` can read them (S3a). Option B is approved: the roles stay
separate and neither gains the other's access.
1. `nexoro_sec.verified_tenant_claims()` (owner `nexoro_sec_owner`, the only reader of the keys): verifies a
   `tenant` context (HMAC, `txid`, 30 s expiry, strict base64url, as S3a) and returns `(user_id, tenant_id)`.
   No context, or a `principal` context, is zero rows; any other invalid context raises `42501`. EXECUTE:
   `nexoro_auth_definer` only.
2. `nexoro_auth.confirm_tenant_member(user, tenant)` (owner `nexoro_auth_definer`): true only for an active
   user, an active tenant and an active membership. Three new `SELECT` policies for `nexoro_auth_definer`
   expose only the rows of the VERIFIED claims, so a wrong argument is just `false`. EXECUTE: `nexoro_sec_owner`
   only (which therefore gets USAGE on schema `nexoro_auth`, and nothing else).
3. `nexoro_sec.current_tenant_id()` (owner `nexoro_sec_owner`): NULL with no context, `42501` when the
   re-check fails, otherwise the tenant. EXECUTE: `nexoro_app` (it appears in tenant-table policies).
4. **One change to DS-1:** `nexoro_sec.verified_principal()` now returns NULL for a `tenant` context instead
   of raising. Both verifiers are evaluated by the policies of one role, so each must treat the other kind as
   "not mine"; NULL means zero rows and grants nothing. The rest of it is byte for byte DS-1; rollback restores
   the DS-1 text. Any other unknown kind still raises.
5. **Not broadened:** `nexoro_sec_owner` gets no table privilege and no policy on identity tables;
   `nexoro_auth_definer` gets no access to `context_keys`; `nexoro_app` gets no access to either. The key-table
   boundary assertion is repeated at the end of the migration.
6. **First tenant table, `nexoro.agents` (migration `ag1_0001`):** `ENABLE` + `FORCE` RLS; policies for
   `nexoro_app` only, `tenant_id = (SELECT nexoro_sec.current_tenant_id())` (SELECT using; INSERT with check;
   UPDATE using and with check); grants exactly SELECT, INSERT on six named columns and UPDATE on five, no
   DELETE, nothing for PUBLIC, `anon`, `authenticated` or `service_role`; asserted inside the migration.
7. **Python:** `app.db.tenant_context.TenantContextSigner` signs the context for the verified user and tenant
   per transaction; `PostgresAgentRepository` runs `txid_current()`, `set_config('app.ctx', token, true)`, then
   one statement, as `nexoro_app`, and answers any database failure with the generic 503.
8. **Unchanged and still open:** `admin_tenant` (DS-14), the frozen Phase 2 permission registry (agent writes
   are gated by role in the service until a contract amendment adds permissions), V6 and V8 (cost,
   Stage 1.4 verification), and the Supabase facts of S3a. **Nothing here has run on any database**: the
   offline tests check the SQL's structure and the signer against a reference verifier; the first real
   evidence is the live run on nexoro-test.
### S4 — Restricted cross-tenant admin functions (CONDITIONAL — binding checklist APPROVED)
**Binding implementation condition:** every cross-tenant admin function implements this checklist and
passes its tests before it is used. Implementation and verification belong to Phase 1.
1. **Schema.** Functions live in `nexoro_admin`, which is not exposed by the Data API. `REVOKE ALL` on
   the schema from `PUBLIC`, `anon` and `authenticated`. `USAGE` is granted to `nexoro_app` only.
2. **Dedicated owner.** Functions are owned by the non-login role `nexoro_admin_definer`: not a
   superuser, no `BYPASSRLS`, `SELECT` only on the columns it needs. It reads through RLS policies
   `TO nexoro_admin_definer` that require a valid `platform_admin` context (S3).
3. **Fixed search path.** `SECURITY DEFINER SET search_path = pg_catalog, pg_temp` (`pg_temp` last), and
   every object name is schema-qualified.
4. **Restricted EXECUTE.** Create the function, `REVOKE EXECUTE … FROM PUBLIC` (PostgreSQL grants it to
   `PUBLIC` by default), and `GRANT EXECUTE … TO nexoro_app`, all **in one transaction**. Also
   `ALTER DEFAULT PRIVILEGES` to revoke `PUBLIC` execution on future functions in the schema.
5. **Explicit authorization.** The first step of every function verifies a valid `platform_admin`
   context, including `users.is_platform_admin`. Otherwise it raises `insufficient_privilege`.
6. **Narrow surface.**
   - No dynamic SQL; any unavoidable case uses `format()` with `%I`/`%L` on allow-listed names.
   - Fixed `RETURNS TABLE` columns, capped `LIMIT`s and validated inputs.
   - Never returns credentials or secrets.
7. **Audit logging.**
   - Each call inserts exactly one `nexoro.audit_logs` row in the same transaction: admin user ID from
     the verified context, function name, parameter summary and row count. If auditing fails, the call
     fails.
   - Functions are `VOLATILE`.
   - `audit_logs` is append-only: no `UPDATE` or `DELETE` for any application role.
8. **Views.** Any view over tenant tables uses `security_invoker = true`.
9. **Tests.**
   - A catalog test for every `SECURITY DEFINER` function: expected owner, `search_path` set, and no
     `EXECUTE` for `PUBLIC`, `anon` or `authenticated`.
   - Behaviour tests:
     - no context → rejected;
     - a `tenant` context → rejected;
     - a forged or expired context → rejected;
     - a valid `platform_admin` context → returns the result and writes exactly one audit row.

### S5 — Required security test gates (APPROVED)
- RLS isolation tests from the pre-Phase-1 review (T6, T9, T9b, T10, T13).
- Additional S3 tests:
  - forged HMAC → rejected;
  - valid token reused in a later transaction (`txid` mismatch) → rejected;
  - expired token → rejected;
  - revoked `kid` → rejected;
  - `retiring` `kid` → accepted;
  - valid token for a tenant where the membership was since removed → rejected;
  - raw `SET app.ctx` without a signature → rejected;
  - no context → zero rows.
- S4 tests as listed above.

### S6 — Requires real Supabase verification (Phase 1 gates; per-item status below)
| # | Assumption to verify | Why it matters | Status (2026-11-10) |
|---|---|---|---|
| V1 | `nexoro_app` can set placeholder settings; `GRANT SET ON PARAMETER` does not restrict them | Confirms the S2 threat model | Not tested (Stage 1.2) |
| V2 | `pgcrypto` is available (expected in the `extensions` schema) and `hmac(…, 'sha256')` works | S3 verification depends on it | **VERIFIED** in Stage 1.0 on both projects, **limited to the test performed**: pgcrypto 1.3 is installed in `extensions`, and one HMAC-SHA256 computation on a dummy message matched a Python reference value. The S3 verifier function itself is not built or tested |
| V3 | The Supabase `postgres` role can create non-login roles, transfer ownership, and create `SECURITY DEFINER` functions owned by them | S3 / S4 ownership model | Not tested (Stage 1.2). Observed: `postgres` has `CREATEROLE` |
| V4 | `nexoro*` schemas are not reachable through the Data API with the anon key | S1.5 | **NOT VERIFIED.** Dashboard evidence recorded 2026-11-10 ("Enable Data API" OFF; `nexoro` not exposed, in both projects); the stronger probe against a real Nexoro table is still pending. See the note below |
| V5 | In the chosen pooler mode, `txid_current()` and `set_config(…, true)` behave per transaction, and prepared statements work (D5) | S3 binding and connection mode | Not tested (Stages 1.2–1.4) |
| V6 | The policy function runs once per statement (InitPlan), with acceptable overhead | S3 performance | Not tested (Stage 1.4) |
| V7 | Supabase Postgres logging does not record `app.ctx` values | S3 never-log rule | **PARTIALLY ASSESSED.** See the note below |
| V8 | Extra XID consumption from `txid_current()` is acceptable | S3 cost | Not tested (Stage 1.4) |
| V9 | Clock skew between backend and database is small enough for a 30 s expiry | S3 expiry | **VERIFIED for the development laptop** (maximum 37 ms on dev, 33 ms on test). Must be re-checked from the deployment host |
| V11 | `postgres` may `GRANT USAGE ON SCHEMA extensions` and `GRANT EXECUTE ON FUNCTION extensions.hmac(bytea, bytea, text)` to `nexoro_sec_owner` | S3a verifier needs pgcrypto | **Not verified on Supabase.** Worked on local PostgreSQL 17.12 only because the harness gave `postgres` those rights WITH GRANT OPTION (the assumption). The migration fails closed if not |
| V12 | `nexoro_sec.verified_principal()` behaves as specified: valid; no context; bad format, `kind`, `kid`, HMAC, `txid`; expired; too far ahead; `42501` with a fixed message | S3a core control | **PASSED on local PostgreSQL 17.12** (live tests; mutation-checked). Not run on Supabase |
| V13 | The three policies `TO nexoro_auth_definer` return only the verified principal's rows, without policy recursion, with `FORCE RLS` on the owner and an `InitPlan` | S3a RLS | **PASSED on local PostgreSQL 17.12** (rows, no recursion on the three-table join, owner sees nothing). `InitPlan` cost and `EXPLAIN` not measured. Not run on Supabase |
| V14 | The migration runs as `postgres` with `SET LOCAL ROLE` per owner; the temporary `nexoro_owner` grant is accepted for `CREATE POLICY` and fully revoked; no event trigger (`rls_auto_enable`, `ensure_rls`) interferes | S3a migration | **Partly passed** on local PostgreSQL 17.12: role switching, the temporary grant and its revocation, rollback and re-apply all work. **Event triggers are not tested** (the local server has none). Not run on Supabase |
| V15 | Catalog: `nexoro_app` holds `EXECUTE` on exactly the three functions and no table privilege; `PUBLIC`, `anon`, `authenticated`, `service_role` hold nothing; function owner, `SECURITY DEFINER` and `search_path` as designed; round trips and latency through the pooler | S3a grants | **Grants and catalog PASSED on local PostgreSQL 17.12**, including the Phase 1 catalog checks on the bootstrapped server. **Pooler behavior and latency not tested.** Not run on Supabase |

**V4 note.** In Stage 1.0, `/rest/v1/` returned **HTTP 401** ("Secret API key required"), with and without
a `nexoro` profile header, and `/graphql/v1` returned **HTTP 503** (PostgREST `PGRST002`, "Could not query
the database for the schema cache"). Every probe was rejected, but these responses **do not independently
prove that the Data API is disabled**: the gateway and PostgREST still answered.

**Manual dashboard confirmation (2026-11-10, reported by the director).** In the Supabase dashboard
(Integrations → Data API):

| Project | "Enable Data API" | `nexoro` in exposed schemas |
|---|---|---|
| `nexoro-dev` | **OFF** | **No** |
| `nexoro-test` | **OFF** | **No** |

This is configuration evidence, not a functional test. V4 therefore **remains NOT VERIFIED**.
**Outstanding:** a stronger probe against a real `nexoro` table once tables exist (Stage 1.3 or later).
A request using the publishable key must be rejected.

The approved architecture (E1: Data API disabled) is unchanged.

**V7 note.** Observed on both projects: `log_statement = ddl`, `log_min_error_statement = error`,
`log_min_duration_statement = -1`, `log_min_messages = warning`, `log_parameter_max_length = -1`,
`log_parameter_max_length_on_error = 0`, `log_error_verbosity = default`. What this means:
- **DDL statements are logged in full**, so a plaintext password in a `CREATE ROLE`/`ALTER ROLE`
  statement would be written to the logs (hence requirement R1 below).
- Statements that raise errors are logged as text, but bound parameter values are not logged on error.
  A token passed as a server-side bound parameter therefore does not appear (hence requirement R2).

Only these PostgreSQL settings were assessed. **Supabase platform logs, the pooler's logs and the log
explorer were not verified** and cannot be checked from SQL.

Until V1–V9 are verified, S3 and S4 are approved designs, not proven controls.

---

## Phase 1 gating decisions (director, 2026-11-09)
1. Phase 1 may begin only after **both** Supabase projects exist and are confirmed to be configured
   correctly: `nexoro-dev` and `nexoro-test`. The setup checklist is
   [`PHASE1_SETUP.md`](PHASE1_SETUP.md).
2. Development and test environments stay completely separate: different projects, credentials and
   keys. No production data in either.
3. The signed tenant context (S3) remains approved in principle, **not proven secure**, until V1–V9 are
   verified against the real Supabase environments.
4. Work happens in `C:\Nexoro`. `D:\Nexoro` remains an untouched backup.
5. Phase 1 is implemented in small stages. After each stage, report changed files, commands, test
   results, security implications and remaining blockers.
6. No public deployment, no pushing to GitHub, and no real client integrations without separate
   approval.

## Regions and latency (director, 2026-11-09)
**APPROVED**
- `nexoro-dev` and `nexoro-test` both use Supabase **South Asia (Mumbai), `ap-south-1`**.
- Render does not offer Mumbai. Render and Supabase must not be assumed to be colocated.
- **Singapore** is the *provisional* Render region for the eventual backend deployment, subject to
  latency testing. Nothing is deployed yet.

**Latency consideration (recorded for the deployment decision)**
- The backend-to-database link is the chattiest link in the system. Each database transaction under the
  signed tenant context (S3) costs about 3–4 network round trips: `txid_current()`, `set_config`, the
  query itself, and `COMMIT`. Some can be pipelined; the `txid_current()` round trip cannot, because
  the backend must know the transaction ID before it can sign.
- With the backend in Singapore and the database in Mumbai, every round trip crosses regions. Expected
  cost: tens of milliseconds per round trip, so roughly 3–4× that per transaction and more per request
  with several transactions. **To be measured; not yet measured.**
- `nexoro-dev` and `nexoro-test` are development resources. Mumbai keeps them close to the development
  laptop, which makes local development and the network-bound test suite faster. Their region does
  **not** fix the production database region.
- **DECIDED 2026-12-26 (option 1, see "Production region" at the end):** the production database region. The options were:
  1. Colocate it with the backend (for example Supabase Singapore + Render Singapore). This is the
     lowest-latency option.
  2. Keep it in Mumbai if there is a data-residency requirement, and either accept cross-region latency
     or host the backend in Mumbai with another provider.

  **Measured so far (Stage 1.0, 2026-11-10), from the development laptop only:** about **60 ms** per
  query round trip to Mumbai, about 200 ms per BEGIN + query + COMMIT, and an estimated ~245 ms of S3
  overhead per transaction. These are **not** Render Singapore figures. The Singapore-to-Mumbai latency
  is still unmeasured.

  Measure first. Mitigations if regions differ:
  - a persistent in-process connection pool, so TLS handshakes are not repeated per request;
  - psycopg pipelining (for example `set_config` together with the first query);
  - few transactions per request.

## E1 — Supabase Data API disabled (APPROVED, director, 2026-11-09)
The Data API is **disabled** in both `nexoro-dev` and `nexoro-test`. Reasons:
- FastAPI is Nexoro's only business-data access layer.
- Backend services connect directly to PostgreSQL.
- The frontend must not reach business tables through Supabase REST or GraphQL.
- It removes API surface Nexoro does not need.

This makes decision D3 and security decision S1.5 stronger: Nexoro schemas are unreachable through
Supabase REST or GraphQL regardless of grants or RLS. Stage 1.0 check B5 verifies that both endpoints
reject requests. *(Clarification, 2026-11-10: both endpoints rejected the requests in Stage 1.0, but
that does not prove the Data API is disabled. V4 remains **NOT VERIFIED**; see S6. This decision is
unchanged.)*

**Supabase Auth and Storage remain in the architecture.** Their compatibility with a disabled Data API
is **expected but not verified**. It must be verified when each is implemented (Phase 2 for Auth;
Storage when file handling is built), with these tests:

| # | Verification test (run against `nexoro-test`) | Pass condition |
|---|---|---|
| AS1 | Invite a user through the Auth admin API, called from the backend only | Invite created; user appears in `auth.users` |
| AS2 | Invited user signs in | Session and access token issued |
| AS3 | FastAPI verifies the access token against the project's signing keys | Valid token accepted; tampered, expired or foreign tokens rejected |
| AS4 | Public sign-up attempt with sign-ups disabled | Rejected |
| AS5 | Token refresh and sign-out | Refresh works; signed-out session refresh fails |
| AS6 | Create a **private** bucket and upload through a backend-issued signed upload URL | Upload succeeds at the backend-chosen path `tenants/{tenant_id}/…` |
| AS7 | Download through a short-lived backend-issued signed URL | Succeeds before expiry; fails after |
| AS8 | Anonymous / publishable-key access to the bucket and objects | Denied |
| AS9 | Supabase REST and GraphQL endpoints during AS1–AS8 | Still disabled; nothing in Auth or Storage needed them |

**Stop rule:** if Auth or Storage turns out to require the Data API, stop and report the dependency
(what fails, error evidence, options) to the director **before** changing any architecture or project
setting.

## Security plan review of `fdbfffd` (director, 2026-11-09)
Details and test IDs are in [`SECURITY_PLAN.md`](SECURITY_PLAN.md). **Approval is for design and
implementation only. Nothing here is implemented, tested or verified, and none of it may be described
as verified until supported by passing tests.**

**Approved for implementation, subject to their security tests**
1. Approval-to-payload binding (AGT-C2; tests AGT-T4–T6).
2. Egress allow-lists (PI-C5, API-C9, the domain part of BRW-C3; tests PI-T3, BRW-T1–T2, API-T8).
3. Idempotency keys (AGT-C6, API-C8; tests AGT-T10, API-T10).
4. Safe rendering of agent output (PI-C6; test PI-T4).
5. OAuth `state` binding and PKCE (SEC-C6; test SEC-T5).

**Prompt-injection residual risk: not accepted as unrestricted.** Prompt injection cannot be completely
eliminated, but unrestricted access to tenant data is **not** an acceptable residual risk. These
boundaries are mandatory (PIB-1–7):
1. Least-privilege, task-scoped agent permissions.
2. Data minimization and restricted reads.
3. Separate read and write permissions.
4. No agent access to database credentials, OAuth tokens or platform secrets.
5. Human approval for sensitive external actions.
6. Auditing and suspicious-action monitoring.
7. Immediate execution termination capability.

The remaining risk is recorded explicitly as **RR-1** and must be reviewed by the director before
release (RG1 if agents process real customer data, and RG2).

**Mandatory security work (M1–M6), not yet designed**
1. Incident-response runbook.
2. Backup/restore strategy with RPO/RTO and key escrow.
3. Upload malware scanning.
4. Platform-admin MFA.
5. Automated CI secret scanning.
6. Browser-isolation design, before Phase 7.

This approval alone does not start any implementation or change any application code.

## Stage 1.0 outcome and new mandatory requirements (director, 2026-11-10)
Stage 1.0 (read-only environment verification, B1–B9) is **complete and approved** for both
`nexoro-dev` and `nexoro-test`. Results are in [`PHASE1_SETUP.md`](PHASE1_SETUP.md) Part B. No database
writes or schema changes occurred.

**Mandatory implementation requirements for Stage 1.2 and later** (designed, not yet implemented)
- **R1 — No plaintext database passwords in SQL.** Role passwords (for example `nexoro_app`) are set
  only with a **client-computed SCRAM-SHA-256 password verifier** (`PASSWORD 'SCRAM-SHA-256$…'`), never
  with the plaintext password, because DDL statements are logged (V7). Control **SEC-C10**; test
  **SEC-T8**, which is required for release gate **RG1**.
  *Stage 1.2 note (2026-11-11):* implemented without any `PASSWORD '…'` literal in SQL text: the
  verifier is a server-side bound parameter to a session-temporary setter. SEC-T8 is split into
  SEC-T8a (offline, passing) and SEC-T8b (live, **BLOCKED**). See "Stage 1.2a/1.2b" below.
- **R2 — Tenant-context tokens only as server-side bound parameters.** The S3 token is always sent as a
  server-side bound parameter (for example `set_config('app.ctx', $1, true)`). It is never interpolated
  or embedded in SQL text, and client-side binding is never used for it. Control **CTX-C10**; test
  **CTX-T13**, which is required for release gate **RG1**.

**Recorded observations**
- **B2 correction:** projects on the same regional pooler share an identical pooler hostname.
  Separation is verified by distinct project refs and distinct `postgres.<project_ref>` usernames (and
  distinct passwords), not by different hostnames.
- **The Supabase `postgres` role has `BYPASSRLS`** (not a superuser; has `CREATEROLE` and `CREATEDB`).
  It **must never be used for application traffic**; this restates S1.3. Application traffic uses
  `nexoro_app` (`NOBYPASSRLS`).
- **`public.rls_auto_enable`**: a Supabase-provided function present in both projects. It must be
  **examined read-only in Stage 1.2, before any migration**, to confirm how it interacts with Nexoro's
  schemas and RLS setup.
- **Incident:** in the first Stage 1.0 run, a 6-character fragment of a database password appeared in
  tool output (unencoded `@`). Both database passwords were rotated and redaction was hardened before
  the successful run.

**Still outstanding:** V4's stronger probe against a real `nexoro` table (the dashboard confirmation was
completed 2026-11-10; V4 remains NOT VERIFIED), V7 platform-log verification, V1, V3, V5, V6 and V8.

## Migration-state isolation (director, 2026-11-10; Stage 1.2 design item)
**APPROVED requirement:** the application role (`nexoro_app`) must have **no** access to migration
state (Alembic's version table): no `SELECT`, `INSERT`, `UPDATE`, `DELETE` or `TRUNCATE`, and no
ability to create or alter it.

- **Recommended design, decided in Stage 1.2:** put the version table in a dedicated migration-only
  schema (for example `nexoro_migrations`), owned by the migration role, with `USAGE` revoked from
  `PUBLIC`, `anon`, `authenticated` and `nexoro_app`. The alternative is to keep it in `nexoro` with an
  explicit exclusion from every grant and default privilege.
- Stage 1.1 records only a provisional `VERSION_TABLE_SCHEMA = "nexoro"` in `alembic/env.py`. **No
  schema is created and no grant is changed in Stage 1.1.**
- **Test requirement (MIG-T1, Stage 1.2 gate):** a catalog test asserts that
  `has_table_privilege('nexoro_app', <version table>, priv)` is false for every privilege, that
  `nexoro_app` has no `USAGE` on the migration schema if one is used, and that default privileges
  grant `nexoro_app` nothing there.
- **Stage 1.2 decision (2026-11-11, review finding I-6):** the dedicated schema `nexoro_migrations`
  (owned by `nexoro_owner`) is used. `alembic/env.py` sets `VERSION_TABLE_SCHEMA = SCHEMA_MIGRATIONS`;
  online migrations remain disabled. The bootstrap's catalog checks cover MIG-T1 at schema level
  (no `USAGE` or `CREATE` for `nexoro_app`); the table-level part needs the version table (Stage 1.3).

## Stage 1.1 security review outcome (director, 2026-11-10)
All findings from the independent review were fixed within Stage 1.1, with regression tests. Every fix
was confirmed by re-introducing the original flaw in a throwaway copy and checking that a test fails:
- **H1:** env files are read literally (`interpolate=False`); shell variables cannot alter values.
- **M1:** URL parser errors (`ArgumentError`, `ValueError`) become `DatabaseConfigError`; port must be
  1–65535.
- **M2:** `db` tests are detected by marker only.
- **Also fixed:**
  - URL validation rejects `%00`, control characters and invalid UTF-8;
  - shared-pooler hosts only (direct-database hosts removed);
  - TLS hardened: `ssl_min_protocol_version=TLSv1.2`, `gssencmode=disable`;
  - libpq environment variables that could alter TLS or routing are refused at build time and again
    before every connection;
  - the CA file must parse as a CA certificate with Python's `ssl` module;
  - the guard reads only the dev ref;
  - Alembic reuses the shared engine factory and resolves imports from `%(here)s`;
  - the database-settings fixture requires the `db` marker and `--run-db`.
- **Deferred to Stage 1.2:** M3, migration-state isolation (above), and live verification of the
  read-only helper and of TLS `verify-full` against the shared pooler.
- **libpq environment:** the 15 refused variables (16 since L-3 Phase 2 added `PGREQUIREAUTH`), the
  reason for each, and which ones Nexoro already enforces explicitly are documented in
  [`SECURITY_PLAN.md`](SECURITY_PLAN.md) §4.13.
- **New Stage 1.2 verification item V10 — channel binding:** `PGCHANNELBINDING` is not refused and
  `channel_binding` is not set, because it does not affect certificate or hostname verification and
  Supabase shared-pooler support is unknown (no change to connection behaviour without a demonstrated
  need). Stage 1.2 tests whether `channel_binding=require` works through the pooler. If it does, set it
  and refuse `PGCHANNELBINDING`; if not, record the result.
  *Stage 1.2 note (2026-11-11):* the capability check is implemented offline (`inspection tls`); the
  live result is pending, so the engines are unchanged. See "Stage 1.2a/1.2b" below.
  *L-3 Phase 2 (director, 2026-11-12):* V10 is recorded as **unsupported on the current
  client-to-pooler path**, based on the A2 evidence (`nexoro-test`, `postgres` user). `channel_binding`
  stays unset (libpq default `prefer`) and the engines do not refuse `PGCHANNELBINDING`. Residual risk
  RR-4 (`SECURITY_PLAN.md` §5).

## Stage 1.2a/1.2b: offline bootstrap tooling and read-only inspection (director, 2026-11-10/11)
**Status.** The offline checkpoint `22c60e6` is **approved as an offline implementation only**. The
independent review concluded APPROVE WITH CONDITIONS; **Stage 1.2 is not approved**. Review
corrections are implemented offline and **uncommitted, pending review**. Nothing has been run against
either Supabase project, and the bootstrap has **not** been applied.

**Bootstrap design (Stage 1.2a; `backend/app/db/bootstrap*.py`, `names.py`, `catalog.py`)**
- **Roles:**
  - owner roles `nexoro_owner`, `nexoro_sec_owner`, `nexoro_admin_definer`: `NOLOGIN`, `NOBYPASSRLS`,
    `NOINHERIT`, no other elevated attribute;
  - login role `nexoro_app`: `NOBYPASSRLS`, `NOINHERIT`, member of no role, an explicit
    `CONNECTION LIMIT` (`NEXORO_APP_CONNECTION_LIMIT`, mandatory, 1–100), `search_path = ''`, and
    bounded statement, idle-in-transaction and lock timeouts;
  - `postgres` is granted the owner roles `WITH INHERIT FALSE, SET TRUE`.
- **Schemas and owners:** `nexoro` and `nexoro_migrations` → `nexoro_owner`; `nexoro_sec` →
  `nexoro_sec_owner`; `nexoro_admin` → `nexoro_admin_definer`. All access is revoked from `PUBLIC`,
  `anon`, `authenticated` and `service_role`. `nexoro_app` gets `USAGE` on `nexoro`, `nexoro_sec` and
  `nexoro_admin` only, and nothing on `nexoro_migrations`.
- **Default privileges (D6):** revoked globally per owner role (`EXECUTE` on functions and `USAGE` on
  types from `PUBLIC`), set while acting as that owner (`SET LOCAL ROLE`). Built-in `PUBLIC` defaults
  cannot be removed per schema. Defaults of `postgres` and Supabase roles are never modified.
- **Execution:** one transaction after pre-checks (current user `postgres`; no existing Nexoro roles
  or schemas; Supabase API roles present). `--confirm-ref` must match; `dev` additionally needs
  `--allow-dev`. Teardown is test-only and refuses if any Nexoro role owns or holds privileges
  outside the four empty schemas, or has unexpected memberships.
- **R1 implementation:** the verifier is computed client-side (RFC 7677 test vector) and sent only as
  a bound parameter to `pg_temp.nexoro_set_app_password`. That function:
  - checks the exact verifier format;
  - runs `ALTER ROLE … PASSWORD` internally;
  - masks every error, including `query_canceled`;
  - is dropped in the same transaction.

  SQL text never contains the password or the verifier. The internal statement still contains the
  verifier inside the server, so **verifier logging stays BLOCKED** (SECURITY_PLAN RR-2) until a
  separately authorized canary provides evidence.
- **Application password (L-2):** generated with `secrets.token_urlsafe(32)`. The structural rules
  (at least 40 characters, at least 16 distinct, no character over 25 %) reject obviously weak values
  but **do not measure entropy**.

**Read-only inspection (Stage 1.2b; `python -m app.db.inspection
{settings,roles,dependencies,tls,event-triggers,all} --env test`)**
- **Target:** `--env` accepts only `test`; settings come only from the Part C guard. There is no
  library parameter selecting another target.
- **Read-only execution:**
  - raw psycopg with `read_only=True`, so every transaction starts `BEGIN READ ONLY`, and
    `transaction_read_only = on` is confirmed first;
  - only the fixed, identity-checked query constants run, each a `SELECT` calling allow-listed
    `pg_catalog` functions;
  - the checker rejects quoting, comments, dollar quoting, `U&`, backslashes and `E'…'` strings, and
    runs at import time;
  - every session is rolled back and closed.
- **Output:** setting values are printed only for allow-listed names; driver errors are reduced to a
  classification or SQLSTATE.
- **SCRAM logging assessment:** reported as **BLOCKED** in every run. Any unrecognized extension or
  preloaded library, or hidden preload settings, makes it UNKNOWN.
- **TLS (DBT-T5):** a control connection, plus wrong-hostname and wrong-CA probes
  (`certs/unrelated-test-ca.pem`, identical to the test fixture). The negative probes are
  password-free by enforcement (`require_auth=none`, a nonexistent `passfile`, and `PGPASSWORD`,
  `PGPASSFILE`, `PGREQUIREAUTH` and `PGCHANNELBINDING` refused).
- **Capability checks:** channel binding (V10) and SCRAM-only authentication (L-3 Phase 1) are
  **recorded, never enforced**. Live result (A2, 2026-11-12, `nexoro-test`, client-to-pooler
  only): channel binding **not supported** (libpq refused before sending any authentication proof);
  SCRAM-only authentication **supported**. Nothing is enforced; L-3 Phase 2 remains a separate
  decision.
  *Update (L-3 Phase 2, 2026-11-12):* SCRAM-SHA-256 is now **enforced** on every authenticated
  connection (see "L-3 Phase 2" below); channel binding is still only recorded.
- **Removed (M5):** a live `CREATE TEMP TABLE` write attempt. No write attempt replaces it; the live
  read-only check is DBT-T7, which only reads `transaction_read_only`.

**Event triggers and `public.rls_auto_enable` (finding M-3, event-trigger investigation; offline,
uncommitted, pending review; SECURITY_PLAN SEC-C12 / SEC-T10 / RR-3)**
- **Command:** `python -m app.db.inspection event-triggers --env test` (also part of `all`). Same
  read-only session and query rules as the other inspections; nine new fixed queries and thirteen
  new allow-listed pure `pg_catalog` functions. `ARRAY(…)` and `COALESCE(…)` are SQL grammar, not
  functions, and are the only unqualified calls added.
- **Version-aware (correction 1):** event types and the bootstrap/teardown command tags are recorded
  per PostgreSQL major version (`ddl_hook_policy.py`; reviewed: 17, which adds `login`). A missing,
  unparseable or unreviewed `server_version_num` makes the whole section UNKNOWN.
- **Firing scope:** schema, object grant/revoke, default-privilege and function DDL, and `DROP OWNED`
  in the teardown, fire event triggers; role commands, `SET`, `RESET` and `SELECT` do not. A test
  maps every rendered bootstrap and teardown statement to these tags, so the policy cannot drift
  from the SQL.
- **SECURITY DEFINER search_path (correction 2):** a set value is not enough. Rejected: no
  `search_path`, `$user`, a specific `pg_temp_N`, `pg_temp` not explicit and last (the temporary
  schema is otherwise searched first for relations), and any other schema except `pg_catalog`
  that does not exist, is owned by another role, or grants CREATE to anyone else (PUBLIC
  included). Unparseable values and unread schema privileges are UNKNOWN.
- **Fingerprint limits (correction 3):** SHA-256 of `pg_get_functiondef` (signature, language,
  attributes, `SET` clauses and body; stronger than `prosrc` alone), meaningful only for `plpgsql`
  and `sql`. It does **not** cover transitive dependencies or prove runtime behaviour. For
  `rls_auto_enable` the report lists what `pg_depend` records (structural only) and, by keyword
  scan of the definition, unrecorded references such as `pg_event_trigger_ddl_commands()`. Every
  run prints these limits; a matching fingerprint is reported as text equality only.
- **Catalog completeness (correction 4):** refused queries, NULL required fields, unresolvable
  owners (`unknown (OID=…)`), unexpected types or values, duplicate rows, overloads and empty tag
  filters are UNKNOWN or ATTENTION, never OK.
- **Approvals (correction 5):** `APPROVED_EVENT_TRIGGERS` is empty; `APPROVED_RLS_AUTO_ENABLE` and
  `SUPABASE_EVENT_TRIGGER_FACTS` are unset. Approvals are added only by a reviewed commit that
  follows the hook approval procedure below; they are never generated from live data or fixtures.
  Until then the `ddl-hooks` summary is **BLOCKED**.
- **Role authority (M1, M2, R1-R6):** approvals bind the function owner and the event-trigger owner
  as roles, not names: the **six security attributes** each holds directly (SUPERUSER, CREATEROLE,
  CREATEDB, REPLICATION, BYPASSRLS, LOGIN; never inherited, so a SECURITY DEFINER body has exactly
  the owner's own), the separate membership-related **INHERIT** attribute, the roles it inherits
  privileges from, the roles it can only `SET ROLE` to, and the complete set of **controllers**
  (superusers and every role with an inherit, SET or ADMIN path into it, CREATEROLE noted). A
  function approval also binds identity, kind, return type, language, SECURITY DEFINER, the exact
  EXECUTE ACL with grant options, whether the ACL is the default, and (for SECURITY DEFINER) every
  effective executor. A matching hash alone never gives OK.
- **Untrusted roles (D2), from `app/db/names.py`:** the Supabase API roles (`anon`,
  `authenticated`, `service_role`; missing is UNKNOWN) and the Nexoro roles (`nexoro_app` and the
  three owners; absent before bootstrap is INFO). Unconditional ATTENTION, whatever any approval
  says: an untrusted role that holds SUPERUSER directly; that can SET ROLE to a hook owner, hold
  its privileges (directly or after SET ROLE) or administer membership in it; that has any path
  to any superuser (H1); or that can execute a SECURITY DEFINER hook (directly, through PUBLIC, by
  inheritance, by `SET ROLE` to a grantee, or after `SET ROLE` to a role that can; D1).
  `postgres` is excluded from the unconditional rule; its paths are bound in the controller sets.
- **Escalation to superusers (H1):** every path from an untrusted role to a superuser is ATTENTION
  and says what it gives: `SET ROLE` obtains SUPERUSER; inheritance (including SET-then-inherit)
  gives the superuser role's granted object privileges and ownership rights, never the SUPERUSER
  attribute; ADMIN usable through inheritance is membership administration; ADMIN held only
  through plain membership is reported conservatively. A SET path to a superuser also counts as
  control of every hook owner. CREATEROLE with usable ADMIN is labelled "takeover".
- **Administered roles (M1):** `administered_roles` is the membership a role can grant without
  `SET ROLE` (ADMIN held by it or by roles it inherits from; the SECURITY DEFINER context);
  `session_administered_roles` is the same after any `SET ROLE` it may perform, and is every role
  when it can `SET ROLE` to a superuser (`session_admin_via_superuser`). Inheriting from a
  superuser never confers this. Grant-derived sets must be within the server's
  `MEMBER WITH ADMIN OPTION` answers; the superuser case must be justified by a verified SET
  answer and `rolsuper`. Both are bound for function owners and trigger owners.
- **Role snapshot (R5, R6):** catalog rows (`pg_roles`, `pg_auth_members` with its PostgreSQL 16+
  options, the database owner) are modelled in Python and must agree exactly with the server's
  `pg_has_role` (MEMBER, USAGE, SET, MEMBER WITH ADMIN OPTION) answers for **every ordered pair
  of distinct roles** (the full matrix, so mixed paths through intermediate roles are verified)
  and with `has_function_privilege` for every role's EXECUTE. A superuser source has all four
  capabilities over every other role (verified against REL_17_STABLE `acl.c` by the director).
  MEMBER is never taken as proof of SET, INHERIT or ADMIN. Any disagreement, incomplete graph,
  missing or unresolvable role, NULL, duplicate or ambiguous row is UNKNOWN and is never resolved
  by weakening the check. Results are canonical (sorted) and independent of row order. Role
  semantics are reviewed for PostgreSQL 17 only; other versions skip these queries and are
  UNKNOWN.
- **Invoker hooks (M2):** a function-level `SET search_path` applies while the function runs
  (invoker or definer) and is checked with the definer rule, the bootstrap role being the trusted
  owner. Without one, an invoker hook would resolve names through the bootstrap session's
  search_path, which is ATTENTION until the bootstrap pins it (`BOOTSTRAP_PINNED_SEARCH_PATH`,
  None; a test ties it to the rendered SQL). Recommended fix (option B, not implemented, needs
  approval with T9): `SET LOCAL search_path = pg_catalog, pg_temp` before the first DDL statement
  of the bootstrap and teardown transactions.
  *Update 2026-11-21:* option B is **implemented offline** on the project owner's instruction in chat (no signed 
  approval record exists for it): `render_bootstrap` and `render_teardown` emit `SET LOCAL search_path = pg_catalog, pg_temp` 
  once, after the transaction's own timeouts and before the first DDL statement, and `BOOTSTRAP_PINNED_SEARCH_PATH` carries the 
  same value. Verified offline and on a disposable local PostgreSQL 17.11 only. **It has not been applied to `nexoro-test`, 
  `nexoro-dev` or any other database**; the 2026-11-16 TEST bootstrap ran the earlier SQL. Applying it needs its own authorization.
  *Update 2026-11-22:* the project owner extended the same pin, by instruction in chat (again no signed approval record), to the **migration apply and rollback** transactions: `apply_statements` and `rollback_statements` (`app.db.migrate`) now start with `SET LOCAL search_path = pg_catalog, pg_temp`, the same constant and SQL, because those runners pass the same T9 gate. Transaction-local (checked on a reused local PostgreSQL 17.11 connection); not applied to any live database.
- **Trigger function identity (L2):** the trigger's function (by OID) must equal the by-name
  lookup in owner, SECURITY DEFINER, language and definition hash, with no arguments and return
  type `event_trigger`; any difference is UNKNOWN.
- **Session isolation:** inspection sessions are now `BEGIN ISOLATION LEVEL REPEATABLE READ READ
  ONLY`, confirmed on the server (`transaction_isolation`) before any inspection query. This gives
  every catalog SELECT one snapshot; it does **not** make the server's role-checking functions see
  the same state (they read the system caches), so a concurrent role change appears as a model
  disagreement (UNKNOWN), never as agreement.
- **Supabase facts gate (R7):** until a reviewed `SUPABASE_EVENT_TRIGGER_FACTS` record exists, an
  UNKNOWN finding keeps the summary BLOCKED and firing-scope lines are labelled "PostgreSQL core
  semantics; Supabase unverified". Read-only inspection can show trigger owners and their role
  authority; it cannot show who may transfer, disable or drop triggers under supautils, whether
  triggers fire, or which role the function runs as. Those need the deployed supautils version's
  documentation/source or a separately authorized write canary. The bootstrap and teardown execute
  DDL as `postgres` and, after `SET LOCAL ROLE`, as each Nexoro owner role
  (`DDL_EXECUTING_ROLES`, tied to the rendered SQL by a test), so the facts record must state
  firing and execution role for every one of them (`fires_for`, `function_execution_roles`);
  a record that does not cover exactly these roles leaves the gate unset (A1, N3).
- **Evaluator inputs (A1, N2):** `evaluate_event_triggers` and `evaluate_rls_auto_enable` take
  approvals and facts only as a `ValidatedPolicy` (default: nothing configured) and never read the
  raw policy constants; only `app.db.approval_records` does, and a test enforces this.
- **Not implemented here:** the T9 pre-apply re-check (the same checks inside the bootstrap
  transaction, immediately before the first DDL). It needs its own approval.

**A2 live read-only verification (2026-11-12, `nexoro-test`, commit `07ea29b`): observed facts**
- **Scope and safety:** one run of the 8 live tests (`--run-db`) and one `inspection all` run.
  PostgreSQL confirmed `transaction_read_only = on` and `transaction_isolation = repeatable read`;
  every session was rolled back. No repository file or database object was modified. Outputs:
  `a2_g1_pytest.txt` and `a2_cli_all.txt` in the session scratchpad (not in the repository).
- **G1:** 8/8 live tests passed (DBT-T5, DBT-T6 capability results, DBT-T7 twice, inspection
  checks, the M-3 live test and the output leak check). Server PostgreSQL 17 (`170011`).
- **G1a:** the server's role functions agree with the catalog model: 30 roles, 24 grants, 870
  role pairs. No untrusted role holds SUPERUSER, can reach a superuser, or controls a hook owner;
  the Nexoro roles are absent (before the bootstrap).
- **G1b:** 7 event triggers, no `login` trigger; tags are stored in upper case; every trigger
  function matches its by-name lookup; no incomplete metadata (psycopg column types accepted).
  - `ensure_rls` (ddl_command_end; `CREATE TABLE`, `CREATE TABLE AS`, `SELECT INTO`) calls
    `public.rls_auto_enable`. Its trigger owner is `postgres`, which is **not** a superuser.
  - `public.rls_auto_enable`: owner `postgres`, plpgsql, returns `event_trigger`, no arguments,
    SECURITY DEFINER, 1223 bytes, SHA-256
    `b21d88816c445d14cef5032c3cd4abaebc1db2001fcb3435022ab6b496182ca4`; the body references
    `pg_event_trigger_ddl_commands()` and ROW LEVEL SECURITY. ATTENTION: its `search_path` is
    `pg_catalog` only (`pg_temp` not last) and EXECUTE is held by PUBLIC, anon, authenticated and
    service_role (D1). Not approved.
  - Six triggers owned by `supabase_admin` (a superuser): `issue_graphql_placeholder`,
    `issue_pg_cron_access`, `issue_pg_graphql_access`, `issue_pg_net_access` (extension DDL),
    `pgrst_ddl_watch` and `pgrst_drop_watch` (all tags). Their invoker functions set
    `search_path = ''`: ATTENTION (`pg_temp` not last). Not approved.
  - **Overlap with the bootstrap/teardown DDL (PostgreSQL core semantics only):**
    `pgrst_ddl_watch` (ddl_command_end, all tags) would fire for ALTER DEFAULT PRIVILEGES,
    CREATE FUNCTION, CREATE SCHEMA, DROP FUNCTION, DROP OWNED, GRANT and REVOKE;
    `pgrst_drop_watch` (sql_drop, all tags) for DROP FUNCTION and DROP OWNED. Their
    Supabase-specific behaviour (supautils, firing for each DDL-executing role, execution role)
    is **unverified** and gated by R7. The bootstrap and teardown have **not** been run against
    them.
- **SCRAM verifier logging:** still BLOCKED. `auto_explain` logs bound values for calls slower
  than 10 s; pg_cron, pg_net, pg_tle, pgsodium, plan_filter and plpgsql_check are unassessed;
  Supavisor is not inspectable.
- **Summary:** DDL-hooks BLOCKED (10 attention, 16 unknown). Nothing was approved: M-3 approvals,
  R7, L-3 Phase 2, M2 option B, T9 and SEC-T8b remain open.

**L-3 Phase 2: SCRAM-SHA-256 enforced (director, 2026-11-12, A3 Option A; implemented offline (L-3 Phase 2, 2026-11-12; uncommitted, pending review))**
- **Decisions:** (1) `require_auth=scram-sha-256` set explicitly in the connection arguments of every
  authenticated connection; (2) `channel_binding` left unset (libpq default `prefer`); (3) V10
  recorded as unsupported on the current client-to-pooler path (A2 evidence); (4) `PGREQUIREAUTH`
  added to the engines' refused variables as defence in depth (16 variables), consistently with the
  inspection tool; (5) the negative TLS probes keep their explicit `require_auth=none`; (6) a formal
  residual-risk record, RR-4 (`SECURITY_PLAN.md` §5).
- **Single enforcement point:** `engine._ENFORCED_CONNECT_ARGS`, merged by `engine.connect_args()`.
  Every authenticated connection is built from it: the pooled admin engine and the migration engine
  (`create_admin_engine`: Alembic, bootstrap apply, teardown and verify), the app engine
  (`create_app_engine`), the inspection session (`inspection.connection_kwargs`) and the
  authenticated TLS probes (control, channel binding, SCRAM-only; `tls_probe.probe_connect_kwargs`).
  No other engine or `psycopg.connect` call exists in `app/`, `alembic/` or `tools/`.
- **Re-checks:** the engines' pre-connect guard refuses a missing or altered `require_auth` before the
  driver is reached; the inspection TLS check requires `scram-sha-256` on every authenticated
  connection and accepts `none` only where the caller declares a negative probe, whose
  password-free check (M1) is unchanged.
- **Precedence:** the explicit argument takes precedence over `PGREQUIREAUTH` (proved offline against
  the installed libpq 18 with a loopback fake server); the variable is also refused.
- **Fail-closed behaviour:** libpq aborts before sending a password or proof if the server requests
  cleartext or MD5, or completes without authentication. If a future pooler stops offering
  SCRAM-SHA-256, every Nexoro connection fails; there is no fallback. A libpq older than 16 rejects
  the option, which also fails closed (the bundled libpq is 18.0.4).
- **What the evidence covers:** A2 observed SCRAM-SHA-256 support for the `postgres` user on
  `nexoro-test`, client-to-pooler only, before enforcement. **Unverified:** `nexoro_app` (role not yet
  created), `nexoro-dev`, future pooler configurations and the pooler-to-database hop.
- **Not done:** the live re-check under enforcement (DBT-T5 to DBT-T7). It needs separate
  authorization; until then L-3 Phase 2 is verified offline only.
  *Update 2026-11-21 (evidence recovery):* the statement above was true on 2026-11-12 and is superseded in
  part. The owner ran the three-login re-check on `nexoro-test` as `postgres` on 2026-11-15 (see "L-3 live
  results"). Its console output was recovered from the Claude session transcript and is preserved in
  `docs/evidence/` (`MANIFEST.md`): **owner-run and recovered, not independently verified**. Still not done:
  `nexoro_app` (the role exists in the 2026-11-16 capture but no live login as it is recorded),
  `nexoro-dev`, the pooler-to-database hop.
- **Evidence (offline only; no database contacted).** The final tree is uncommitted on top of
  `88ebeef`. Product code: `engine.py` (`require_auth` pin, `PGREQUIREAUTH` refused, guard),
  `inspection.py` (authentication check with the declared negative-probe exception), `tls_probe.py`
  (docstring only). Paths covered: pooled admin, migration, app, inspection session, authenticated
  TLS probes.
  - *Freshly verified on the final tree (2026-11-12):* full offline regression (network blocked,
    `NEXORO_REQUIRE_TLS_TESTS=1`): **1220 passed, 0 failed, 8 skipped** (the 8 live tests, which need
    `--run-db`). Stage counts 13 / 42 / **161**; the nine L-3 Phase 2 mutations (1.2b #153–#161) are
    active and apply. **#153** (`require_auth` removed from the enforced arguments) and **#161**
    (negative-probe exception removed; judged by the passing-probes test) were **CAUGHT** on
    assertions, with both baselines passing.
  - *Previously reported, after the final test corrections:* focused suites 291 passed (engine, app
    engine, TLS probe, inspection, runtime authentication, mutation runner); mutation-runner tests 34
    passed after the #161 selection change; ruff, ruff format, `mypy --strict` and
    `git diff --check` clean.
  - *Previously reported, before the corrections:* a targeted run of the 64 mutations touching a
    changed file (all stages): baselines 13/13 passed, 61/64 caught, including #154–#160. The three
    exceptions led to the corrections: #153 and #161 (then INVALID) now caught as above; #62 retired.
    **This 64-mutation set has not been rerun as a whole since.**
  - **Retired, not counted as caught:** 1.2b #62, "L-3 SCRAM-only check does not set require_auth".
    Every authenticated probe now inherits the pin, so the mutant is equivalent; it is superseded by
    #153. The reason is recorded in `tools/mutation/stage_1_2b.py`.
  - **Still open:** the live DBT-T5–T7 re-check under enforcement; RR-4 (no channel binding).
    *Update 2026-11-21:* the live re-check was run for `postgres` on `nexoro-test` on 2026-11-15
    (owner-run, console output recovered; see "L-3 live results"). Open: `nexoro_app`, `nexoro-dev`, RR-4.

**Hook approval procedure (M3).** No step may be skipped; D4 (human SQL-editor reads) is not yet
authorized, so no approval can be made today.
1. Obtain each definition outside Nexoro's tooling: in the Supabase SQL editor, inside
   `BEGIN READ ONLY; … ROLLBACK;`, read `pg_get_functiondef(…)` and
   `encode(sha256(convert_to(pg_get_functiondef(…), 'UTF8')), 'hex')`, plus the raw `pg_proc`,
   `pg_event_trigger`, `pg_roles` and `pg_auth_members` rows for every bound property.
2. Review the definition text in full (what it does, which objects it calls, whether it touches
   Nexoro schemas).
3. Save the exact text and hash it locally with `backend/tools/approval/fingerprint.py` (exact
   bytes; carriage returns and invalid UTF-8 are refused; byte length and final newline shown).
4. Compare the local hash, the SQL-editor hash and the inspection report: all three must match.
5. Verify every other bound property separately from the raw catalog rows: function owner and its
   six security attributes, INHERIT, inherited, SET-reachable and administered roles (with and
   without SET ROLE), controllers, EXECUTE ACL and grant options, default-ACL flag, effective
   executors, trigger owner and its authority, event, enabled state, tags, and the Supabase facts
   (R7).
6. Only then add the approval to `ddl_hook_policy.py` together with a record below, in a reviewed
   commit approved by someone other than the reviewer.

**Enforcement (M3, L1).** The inspection itself validates every record before an approval or the
facts record counts (`app/db/approval_records.validated_policy`, called by
`inspect_event_triggers`), so nothing depends on running a test. The file read is
`<repository>/docs/DECISIONS.md`, derived from the module's location (never the working directory
or the environment); it must resolve inside the repository and has no fallback. A missing,
unreadable, outside-the-repository or non-UTF-8 file drops every approval; an invalid, incomplete,
self-approved or mismatched record drops that approval (a trigger also when its function's record
is invalid) or leaves the facts gate unset; duplicate anchors drop everything. The
`approval-records` section is required by the summary. Records are exact `key: value` lines (CRLF
is accepted as a line ending; values are compared exactly, never as substrings); unknown, duplicate
and free-form lines are refused, so a copied fingerprint alone can never pass. The code cannot
prove the reviewer's independence: that remains procedural (SECURITY_PLAN RR-3).

Record format (one per approval; entries for a trigger and its function may share one record; the
template below is not a record). Every bound value is rendered by `app.db.approval_records`
(`function_values`, `trigger_values`, `facts_values`) and must be repeated exactly:

```text
#### Hook approval: <anchor>
reviewed-by: <name>
approved-by: <a different name>
reviewed-on: <YYYY-MM-DD>
evidence-source: <how and where the definition and catalog rows were read>
evidence-review: <summary of behaviour and called objects>
properties-verified: <which bound properties were checked against raw catalog rows>
hash-comparison: match
function: <schema>.<name>(<identity arguments>)
function-definition-sha256: <hex>
function-owner: <role>
function-owner-administered: <roles, none, or all>
function-owner-controllers: <role(flags), ...>
<... every other key listed by app.db.approval_records ...>
```

For each DDL-executing role, `function-execution-roles` records the effective execution role of invoker-security trigger functions when that role fires DDL (normally the firing role under PostgreSQL invoker semantics); definer-security trigger functions are evidenced individually through their corresponding hook approval records' `function-security-definer` and `function-owner` fields.

**Finding dispositions (T9).** Every ATTENTION finding blocks by default. A record may accept ONE
finding of ONE already-approved hook function, never more: `disposition: ACCEPTED_RISK` (the value
`BLOCK` is valid and accepts nothing), `disposition-trigger`, `disposition-function`
(`<schema>.<name>`), `disposition-function-sha256` (must equal the approved function's hash),
`disposition-finding-type` (only `invoker search_path` is eligible), `disposition-finding-detail`
(the exact observed finding text), `disposition-rationale` (one line, at least 20 characters), plus
the usual reviewer, a different approver, date and `hash-comparison: match`, in its own record
(`#### Hook approval: <anchor>`). The record counts only if the trigger approval is valid and the
inspection run by the T9 gate on the apply connection reports exactly that finding text with the
trigger and function approvals OK. A changed hash or finding text, a missing or duplicate record,
or a record that matches no current finding blocks. `public.rls_auto_enable` findings can never be
accepted this way. No wildcard exists. Dispositions are listed in
`app.db.ddl_hook_policy.APPROVED_FINDING_DISPOSITIONS`, which is empty.

**Hook approval records:** none. No event trigger, hook function or Supabase facts record has
been approved.

**Review findings and dispositions**
- **First Stage 1.2b review:** H1 (live leak test), M1 (negative-probe passwords), M2 (query
  allow-list), M3 (wrong CA), M4 (unknown extensions), M5 (`CREATE TEMP TABLE`), L1 (mutation
  validity) and L2 (BLOCKED status line) were fixed offline and included in `22c60e6`.
- **Independent review of `22c60e6`:** all corrected offline and pending review:
  - M-1: channel-binding capability check;
  - M-2: DBT-T7 live test written, not run;
  - M-3: this documentation;
  - L-1: escape-string checker bypass closed;
  - L-2: password policy;
  - L-3 Phase 1: SCRAM-only capability check;
  - L-4: unrelated CA moved out of `tests/`;
  - L-5: committed targeted mutation runner (`backend/tools/mutation/`; tool comparison in its
    README);
  - L-6: IP-address, username, host and URL patterns in the live leak check;
  - I-6: version table in `nexoro_migrations`.

  The informational items (I-1–I-5, I-7) are recorded; no change is needed now.
- **Evidence (offline):** 678 tests passed with 7 live tests skipped; mutation suites 1.1 13/13,
  1.2a 42/42, 1.2b 71/71 caught (JUnit-based verdicts: CAUGHT only for assertion failures).

**Conditions before Stage 1.2 can be approved**
1. Review and commit of the offline corrections.
2. A separately authorized live run against `nexoro-test` of the 8 live tests (DBT-T5, DBT-T6
   capability results, DBT-T7, inspection checks, output leak check), with the results recorded.
   **Done (A2, 2026-11-12):** 8/8 passed; results under "A2 live read-only verification".
3. The L-3 Phase 2 decision (pin `require_auth` and/or `channel_binding` in the engines) based on
   those results, with separate approval.
   **Decided (director, 2026-11-12): A3 Option A**, implemented offline (L-3 Phase 2, 2026-11-12; uncommitted, pending review); see "L-3 Phase 2" above. The live
   re-check under enforcement is **not done**.
   *Update 2026-11-21:* done for `postgres` on `nexoro-test` on 2026-11-15 (owner-run; recovered console
   output, not independently verified; see "L-3 live results"). Not done for `nexoro_app` or `nexoro-dev`.
   *Update 2026-11-22 (director decision, in chat):* the `nexoro_app` live L-3 re-check on `nexoro-test` is
   **not run and is formally accepted as a documented uncertainty** for Stage 1.2 closure. Basis: every
   authenticated engine, including the app engine, takes its enforced connection arguments from one point
   (`engine._ENFORCED_CONNECT_ARGS`), covered offline; the live re-check ran for `postgres` on `nexoro-test`
   (2026-11-15; owner-run, recovered, not independently verified); and no record shows the DS-1 migration and a
   signing key on `nexoro-test`, the prerequisites of the only existing `nexoro_app` login check
   (`python -m app.db.smoke_principal --env test`). Residual risk: pooler behaviour specific to the `nexoro_app`
   role is unverified. DEV L-3 stays deferred until DEV is bootstrapped. Gmail/AgentMail and the Scenario 3 live
   exercise are outside Stage 1.2 closure. The independent human review of the six `pg_temp` dispositions and of
   the `rls_auto_enable` remediation remains outstanding. This note is not an approval record.
4. The SCRAM verifier logging canary (SEC-T8b, RR-2), separately authorized. Until it passes, the
   bootstrap is not applied (Stage 1.2c).
5. Still outstanding from Stage 1.0: `public.rls_auto_enable` examined read-only before any
   migration. `inspection event-triggers` now covers it offline (pending review, not run live).
   Bootstrap apply additionally needs: reviewed approvals (hook approval procedure) for every
   event trigger, its function and `rls_auto_enable`, the Supabase facts record (R7), no ATTENTION
   results, and an approved T9 pre-apply re-check.
   Stage 1.3 additionally needs `rls_auto_enable`'s effect on `CREATE TABLE` in Nexoro schemas
   understood and tested.

**Stage 1.2 closure status (2026-11-22).** All five written conditions above are satisfied on the evidence
below. The director's sign-off is recorded below.
1. Offline corrections reviewed and committed: `2b37bae`, `2679d11`, `dffa95b`, `a00f733`.
2. Live run of the 8 tests on `nexoro-test`: done (A2, 2026-11-12).
3. L-3 Phase 2: decided (A3 Option A); live re-check done for `postgres` on `nexoro-test` (2026-11-15; owner-run,
   recovered, not independently verified). `nexoro_app` and `nexoro-dev` are accepted uncertainties (above).
4. SEC-T8b canary: done (2026-11-15; owner-run; the T9 gate pass is owner-reported).
5. `rls_auto_enable` examined; the hook approvals, the six accepted-risk dispositions, the R7 facts record and the
   T9 gate are in place. Its effect on `CREATE TABLE` in Nexoro schemas (the Stage 1.3 sentence above) is carried to
   Stage 1.3: by its source it skips every schema except `public`; it has not been tested on a real server.

**Accepted uncertainties (documented, not resolved):** `nexoro_app` L-3 and DEV L-3; RR-4 (no channel binding); the
pooler-to-database hop; the deployed supautils version; the raw 2026-11-13 supautils `SHOW` output; direct observation
of event-trigger firing and function execution roles for the five DDL roles; ownership-transfer behaviour; DEV
evidence; the project identity and capture time of `temp_privilege_4` (owner-reported).

**Review status.** The hook approvals, the six `pg_temp` accepted-risk dispositions and the `rls_auto_enable`
remediation record are AI-assisted reviews approved by the project owner. **No independent human review has
occurred.** It is not a written Stage 1.2 acceptance requirement, and the records still say "no independent human
review is claimed".

**Outside closure:** Gmail/AgentMail, the Scenario 3 live exercise and the DEV bootstrap. The M2 SQL (bootstrap,
teardown, migration apply and rollback) has not been applied to any live database.

Stage 1.2 closed on the written acceptance conditions (director, 2026-11-22).

## Dependency staging (director, 2026-11-09)
- `psycopg`: approved for **Stage 1.0 only** (read-only environment checks). Installed in Stage 1.0 as
  `psycopg[binary]` 3.3.8 (the `binary` extra bundles libpq, which Windows lacks), together with its
  dependencies `psycopg-binary` 3.3.8 and `tzdata` 2026.6.
- **Clarification (director, 2026-11-12):** continued use of the existing `psycopg[binary]` 3.3.8
  dependency is approved for Stage 1.0 (previously approved), Stage 1.1 and Stage 1.2, including
  Stage 1.2b. This does not authorize upgrades, additional dependencies, database operations or
  Stage 1.3.
- `SQLAlchemy` and `Alembic`: approved when **Stage 1.1** begins.
- No later-stage dependency is installed early.

## Setup boundaries (director, 2026-11-09)
- The user creates both Supabase projects personally; Claude does not create them.
- Dev and test environments are kept completely separate.
- Database passwords, connection strings, signing keys and other secrets are never requested or printed
  in chat or logs.
- Stage 1.0 is read-only and starts only after both projects and both local env files are ready.
- No stage starts automatically. Each stage ends with a report and waits for review.

### Hook approval records (2026-11-16, regenerated after the TEST bootstrap; AI-assisted review, human approver; no independent human review is claimed)

#### Hook approval: ensure-rls
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Body read in full by AI-assisted analysis (Claude): SECURITY DEFINER loop over pg_event_trigger_ddl_commands that enables row level security on new public tables, search_path pg_catalog then pg_temp, EXECUTE revoked from PUBLIC; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
trigger: ensure_rls
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE TABLE, CREATE TABLE AS, SELECT INTO
trigger-owner: postgres
trigger-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
trigger-owner-set-reachable: nexoro_admin_definer, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner
trigger-owner-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)
function: public.rls_auto_enable()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: true
function-definition-sha256: 5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2
function-acl-default: false
function-execute-acl: postgres
function-effective-executors: postgres, supabase_admin
function-owner: postgres
function-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
function-owner-set-reachable: nexoro_admin_definer, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner
function-owner-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-admin-via-superuser: none
function-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)

#### Hook approval: issue-graphql-placeholder
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Body read in full by AI-assisted analysis (Claude): recreates the not-enabled graphql_public.graphql stub when pg_graphql is dropped; no dynamic SQL, no Nexoro schemas; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
trigger: issue_graphql_placeholder
trigger-event: sql_drop
trigger-enabled: O
trigger-tags: DROP EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.set_graphql_placeholder()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: issue-pg-cron-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Body read in full by AI-assisted analysis (Claude): fixed grants on schema cron to postgres when pg_cron is created; no dynamic SQL, no Nexoro schemas; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
trigger: issue_pg_cron_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_cron_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c
function-acl-default: false
function-execute-acl: PUBLIC, dashboard_user, supabase_admin(grantable)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: issue-pg-graphql-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Body read in full by AI-assisted analysis (Claude): recreates graphql_public.graphql and grants on the graphql schemas when pg_graphql is created; no dynamic SQL, no Nexoro schemas; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
trigger: issue_pg_graphql_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_graphql_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: issue-pg-net-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Body read in full by AI-assisted analysis (Claude): creates supabase_functions_admin if missing and grants on schema net when pg_net is created; no dynamic SQL, no Nexoro schemas; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
trigger: issue_pg_net_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_net_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184
function-acl-default: false
function-execute-acl: PUBLIC, dashboard_user, supabase_admin(grantable)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: pgrst-ddl-watch
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-06
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the STAGING project (definitions-sql output, 2026-12-06); the full function text was pasted, saved and its SHA-256 recomputed offline: it matched the supplied hash. Supersedes the 2026-11-16 TEST-project capture, whose definition differs (the live staging function is newer)
evidence-review: Body read in full and diffed against the previous approved text by AI-assisted analysis (Claude): still only issues NOTIFY pgrst; the change finds the schema of triggers and rules and also skips auth, realtime, _realtime and storage objects; no dynamic SQL, no Nexoro schemas, search_path still empty; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state matched the approval in the 2026-12-06 read-only staging preflight; only the definition hash differed; the new text was then reviewed by diff against the 2026-11-16 text
hash-comparison: match
trigger: pgrst_ddl_watch
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.pgrst_ddl_watch()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 66c99caf2c3af1e5160a809bbd7dc47ae9fb7e583d782168a67402965864c0c2
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: pgrst-drop-watch
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-06
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the STAGING project (definitions-sql output, 2026-12-06); the full function text was pasted, saved and its SHA-256 recomputed offline: it matched the supplied hash. Supersedes the 2026-11-16 TEST-project capture, whose definition differs (the live staging function is newer)
evidence-review: Body read in full and diffed against the previous approved text by AI-assisted analysis (Claude): still only issues NOTIFY pgrst; the change finds the schema of triggers and rules and also skips auth, realtime, _realtime and storage objects; no dynamic SQL, no Nexoro schemas, search_path still empty; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state matched the approval in the 2026-12-06 read-only staging preflight; only the definition hash differed; the new text was then reviewed by diff against the 2026-11-16 text
hash-comparison: match
trigger: pgrst_drop_watch
trigger-event: sql_drop
trigger-enabled: O
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.pgrst_drop_watch()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 853337f0cff2faf3f88c785e0a8a1910b60f9967ed5f9f1f6df4ea0c18a37385
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: disposition-issue-graphql-placeholder-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: issue_graphql_placeholder
disposition-function: extensions.set_graphql_placeholder
disposition-function-sha256: b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: disposition-issue-pg-cron-access-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: issue_pg_cron_access
disposition-function: extensions.grant_pg_cron_access
disposition-function-sha256: eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: disposition-issue-pg-graphql-access-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: issue_pg_graphql_access
disposition-function: extensions.grant_pg_graphql_access
disposition-function-sha256: 9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: disposition-issue-pg-net-access-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: issue_pg_net_access
disposition-function: extensions.grant_pg_net_access
disposition-function-sha256: e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: disposition-pgrst-ddl-watch-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-06
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the STAGING project (definitions-sql output, 2026-12-06); the full function text was pasted, saved and its SHA-256 recomputed offline: it matched the supplied hash. Supersedes the 2026-11-16 TEST-project capture, whose definition differs (the live staging function is newer)
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state matched the approval in the 2026-12-06 read-only staging preflight; only the definition hash differed; the new text was then reviewed by diff against the 2026-11-16 text
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: pgrst_ddl_watch
disposition-function: extensions.pgrst_ddl_watch
disposition-function-sha256: 66c99caf2c3af1e5160a809bbd7dc47ae9fb7e583d782168a67402965864c0c2
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: disposition-pgrst-drop-watch-invoker-search-path
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-06
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the STAGING project (definitions-sql output, 2026-12-06); the full function text was pasted, saved and its SHA-256 recomputed offline: it matched the supplied hash. Supersedes the 2026-11-16 TEST-project capture, whose definition differs (the live staging function is newer)
evidence-review: Finding classified from the full function body and its invoker execution context by AI-assisted analysis (Claude); no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state matched the approval in the 2026-12-06 read-only staging preflight; only the definition hash differed; the new text was then reviewed by diff against the 2026-11-16 text
hash-comparison: match
disposition: ACCEPTED_RISK
disposition-trigger: pgrst_drop_watch
disposition-function: extensions.pgrst_drop_watch
disposition-function-sha256: 853337f0cff2faf3f88c785e0a8a1910b60f9967ed5f9f1f6df4ea0c18a37385
disposition-finding-type: invoker search_path
disposition-finding-detail: function SET clause: search_path=(empty): pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types
disposition-rationale: The function is SECURITY INVOKER and runs as the role issuing the DDL; a pg_temp schema belongs to one session, so the unqualified type names in the body can only be hijacked by that same session, which gains no privilege it lacks; the body has no dynamic SQL; analysis is AI-assisted, no independent human review is claimed

#### Hook approval: supabase-facts
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-11-16
evidence-source: Owner-run read-only capture in the Supabase SQL editor on the TEST project (stage_a_3.json, stage_b_3.json, definitions_3.json, taken after the TEST bootstrap); replayed offline and the definition hash matched across the stage A, stage B and definitions captures
evidence-review: Facts come from documented supautils behavior (Rule A). The four Nexoro roles now exist and stage A 3 shows them unprivileged (no superuser, createrole, createdb, replication or bypassrls; postgres holds SET and ADMIN over them); event-trigger firing and function execution for those roles are still documented behavior, not observed; no independent human review is claimed
properties-verified: Owner, security attributes, search_path, EXECUTE grants, event, tags and enabled state were compared by the T9 evaluator against that capture; no live re-check and no DEV evidence
supautils-version: not exposed by the database (supautils.version raises 42704); behaviour taken from supautils v4.0.0 source src/utils.c, deployed version unverified
event-trigger-owners: postgres, supabase_admin
ownership-transfer-by: postgres
fires-for: nexoro_admin_definer=true, nexoro_auth_definer=true, nexoro_owner=true, nexoro_sec_owner=true, postgres=true
function-execution-roles: nexoro_admin_definer->nexoro_admin_definer, nexoro_auth_definer->nexoro_auth_definer, nexoro_owner->nexoro_owner, nexoro_sec_owner->nexoro_sec_owner, postgres->postgres

#### Hook approval: staging-issue-graphql-placeholder
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: reinstalls the graphql_public.graphql stub when graphql_public is dropped (DROP EXTENSION); touches no Nexoro schema; search_path pinned to pg_catalog, pg_temp
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: issue_graphql_placeholder
trigger-event: sql_drop
trigger-enabled: O
trigger-tags: DROP EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.set_graphql_placeholder()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: ad05e527e817c5e5db7c7de4729ce5a9d3c013a398549930f1038b9af597e44c
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-issue-pg-cron-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: grants and default privileges in schema cron only when pg_cron was just created (CREATE EXTENSION); no Nexoro migration creates an extension; search_path pinned
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: issue_pg_cron_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_cron_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: e4f7cfad7360c3a9233027d8048280aff3878d8ef10bc0c023916677d948acc0
function-acl-default: false
function-execute-acl: PUBLIC, dashboard_user, supabase_admin(grantable)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-issue-pg-graphql-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: recreates the graphql_public.graphql wrapper and grants only when pg_graphql was just created (CREATE EXTENSION); touches no Nexoro schema; search_path pinned
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: issue_pg_graphql_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_graphql_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 6919041a93119532e0b3e1af95d36bdf969ab3847e921c938916f83af9f3d6ac
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-issue-pg-net-access
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: pg_net setup incl. creating supabase_functions_admin only when pg_net was just created (CREATE EXTENSION); noted: it creates a login role if pg_net is ever enabled; search_path pinned
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: issue_pg_net_access
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.grant_pg_net_access()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 5fabbc974bd72f16ccdc5a57c5237554774222c6d85d3a25895e1b0390f24b54
function-acl-default: false
function-execute-acl: PUBLIC, dashboard_user, supabase_admin(grantable)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-pgrst-ddl-watch
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: only NOTIFY pgrst reload schema for schema-changing commands, skipping pg_temp, auth, realtime, _realtime and storage; writes to no schema; fires on our migration DDL; search_path pinned
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: pgrst_ddl_watch
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.pgrst_ddl_watch()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: c582bd3b5394047eef834a850794f3156f81f0852cc10d93c16c6701f64f43a8
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-pgrst-drop-watch
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: Supabase SQL editor on the staging project, SELECT-only exports generated by app.db.hook_evidence (stage A, stage B, definitions) read 2026-12-25 and saved under docs/evidence/staging-hooks; the project is declared, not machine-verified
evidence-review: only NOTIFY pgrst reload schema for drops, same schema exclusions; writes to no schema; search_path pinned
properties-verified: four-way hash match (supplied, recomputed, stage A, stage B) plus local fingerprint.py hash and byte size; owner, SECURITY INVOKER, SET search_path, ACL, event, tags and owner role authority checked from the raw catalog rows
hash-comparison: match
trigger: pgrst_drop_watch
trigger-event: sql_drop
trigger-enabled: O
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: none
function: extensions.pgrst_drop_watch()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: c9092abacaa82c133e880a482323a6a9ee6cc0f06245ef46fe3f045098e34aa6
function-acl-default: false
function-execute-acl: PUBLIC, postgres(grantable), supabase_admin
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none
function-owner-controllers: none

#### Hook approval: staging-ensure-rls
reviewed-by: Claude Sonnet 5.5 (AI-assisted technical review)
approved-by: Atul (human project owner)
reviewed-on: 2026-12-25
evidence-source: test project record ensure-rls (2026-11-16) carried and re-anchored for staging; the hook was not observed on staging 2026-12-25
evidence-review: ensure_rls and public.rls_auto_enable are absent on staging; this entry only says that if either is ever present it must match the reviewed text
properties-verified: absence from the stage A trigger list (six triggers) and zero stage B rows for public.rls_auto_enable; the carried properties are those of the test record
hash-comparison: match
trigger: ensure_rls
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE TABLE, CREATE TABLE AS, SELECT INTO
trigger-owner: postgres
trigger-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
trigger-owner-set-reachable: nexoro_admin_definer, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner
trigger-owner-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)
function: public.rls_auto_enable()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: true
function-definition-sha256: 5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2
function-acl-default: false
function-execute-acl: postgres
function-effective-executors: postgres, supabase_admin
function-owner: postgres
function-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
function-owner-set-reachable: nexoro_admin_definer, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner
function-owner-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-administered: anon, authenticated, authenticator, nexoro_admin_definer, nexoro_app, nexoro_auth_definer, nexoro_owner, nexoro_sec_owner, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-admin-via-superuser: none
function-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)

### L-3 live results (TEST, 2026-11-15; run once each by the owner under the three-login R-LT exception)
- `tls-capability`: 1 login. Pooler resolved (2 addresses). Channel binding: not supported (libpq refused before sending any authentication proof; the probe cost no login; this is RR-4). SCRAM-only authentication: yes (`require_auth=scram-sha-256`, TLS, read-only transaction confirmed). Result: no items need review. SCRAM verifier logging stays BLOCKED until the canary (SEC-T8b).
- DBT-T7 migration engine (`test_live_migration_engine_read_only_helper`): 1 login, 1 passed.
- DBT-T7 pooled engine (`test_live_pooled_engine_read_only_helper_after_pre_ping`): 1 login, 1 passed (fresh and pre-pinged checks).
- The exception of exactly three authenticated logins is now **fully used**. Any further login needs a new authorization. Source: the owner's pasted console output; not independently re-observed. *Recovered 2026-11-21:* the verbatim console text (message timestamp 2026-11-15T06:27:49Z, from the Claude session transcript) is preserved in `docs/evidence/l3-canary-test-2026-11-15/console-output-recovered.txt` and matches the three results above (`tls-capability`; `1 passed in 2.67s`; `1 passed in 2.46s`). It is owner-run and recovered, **not independently verified**; the transcript is not a tamper-evident record. Scope: the `postgres` user on `nexoro-test` only.


### SEC-T8b canary result (TEST, 2026-11-15; third authorized postgres login, run once by the owner)
- Runs (corrected 2026-11-21 from the recovered console output, `docs/evidence/l3-canary-test-2026-11-15/console-output-recovered.txt`): invocation 1 failed at step 7, "set the throwaway role's password inside the server" (sqlstate P0001; no nested detail was printed). Invocation 2 failed at the same step (P0001, nested step=control, sqlstate 42501). The earlier entry said both runs failed on the nested 42501; only invocation 2 shows it. Owner-reported reason for the change between runs (not in the recovered text): a nested `ALTER ROLE ... SET <custom setting>` was refused for `postgres`, and the control was replaced by an `ALTER ROLE ... PASSWORD` of the verifier's shape. Invocation 3 succeeded: one transaction, rolled back. **Owner-reported, not seen in the recovered output:** that all three used the live T9 gate and that it passed. The recovered console text contains no T9 line, so the gate result was **not independently observed**.
- Postgres logs (owner's Supabase dashboard screenshot, recovered and preserved as `docs/evidence/l3-canary-test-2026-11-15/canary-logs-screenshot.png`): one log page, dashboard time 12:39 to 12:50 on 15 Nov, in which the throwaway `CREATE ROLE nxcanary_...` statement appears at 12:47:58 (the line is cut off at the right edge of the screenshot); no other statement of the canary is visible in that page. The screenshot shows no search for the marker strings, so it **does not by itself establish that the verifier salt, key prefix or `SCRAM-SHA-256$` are absent**; their absence is **not independently verified**.
- Reading (interpretation, not an observation): the channel appears to record top-level DDL only, and nested and parameterized statements were not visible there, so the verifier's absence from this page is expected from the channel's coverage, not proof that no channel could record it. Not checked from the screenshot: pgaudit, `pg_stat_statements` contents, API/pooler logs. Source: the owner's screenshot; not independently re-observed.
- Unrelated noise seen in the same logs: PostgREST error 3F000 `schema "pg_pgrst_no_exposed_schemas" does not exist` every 32 s (Supabase API, not Nexoro).

### R7 evidence reconciliation (2026-11-21; recovery of the 2026-11-16 TEST captures)
Nothing in this section changes a hook approval, a disposition, the facts record, a policy or an authorization. The approved `#### Hook approval:` records above are left exactly as approved; this section corrects how their evidence is described, and a re-approval would be needed to change the approved text itself.

- **Artifacts, now preserved** under `docs/evidence/r7-test-2026-11-16/` with full SHA-256 values in `docs/evidence/MANIFEST.md`: `stage_a_3`, `stage_b_3` and `definitions_3` (normalized `.json`, raw SQL-editor export `.raw.json`, and the `.sql` the administrator ran). Copies are byte-identical to the originals, which were untracked in the integration worktree and are unchanged. Each raw export equals its normalized file after unwrapping its single result cell, and each `.sql` equals the text `python -m app.db.hook_evidence` regenerates. *Recovered*, not independently verified: the contents are what the owner produced.
- **Replay (offline, 2026-11-21):** `python -m app.db.hook_evidence import` on the preserved copies exits 0 with no unresolved items (7 records, role-model digest `aed236ad3ca60f6e`); `definitions` reports that all seven hashes agree. All 31 fields shared with each of the seven approval records match, with no differences. This shows the approved records agree with the captures, not that the captures are independently verified.
- **How the captures were taken (correction).** The approval records call them "owner-run read-only captures". The accurate description is: **SELECT-only queries, generated by `app.db.hook_evidence`, run in a read-write session**. The capture's own session row reports `transaction_read_only = off` and `read committed`, not the `BEGIN READ ONLY` transaction of the hook approval procedure. The "read-only" wording in the approved records is kept as approved and is superseded by this sentence for the session mode.
- **Role memberships (correction).** The facts record says `postgres` "holds SET and ADMIN" over the four Nexoro owner roles. The 2026-11-16 capture shows this as **two separate edges per role, both with `inherit_option` false**: an ADMIN edge (admin_option true, set_option false) granted by `supabase_admin`, and a SET edge (set_option true, admin_option false) granted by `postgres`. `nexoro_app` has only the ADMIN edge. Neither edge grants INHERIT.
- **Evidence classes.** *Independently verified:* none. *Recovered (artifact exists, produced by the owner):* the three TEST captures and the 2026-11-15 console output and screenshot, all under `docs/evidence/`. *Owner-reported (no raw artifact):* the 2026-11-13 supautils `SHOW` values (only the owner's typed values survive in a session message); that the live T9 gate passed in the three canary invocations.
- **Still unresolved, not verified by anything above:** the deployed supautils version; direct observation of event-trigger firing and function execution roles for all five DDL roles; ownership-transfer behaviour (`ownership-transfer-by` is documentation- and source-based); independent human review (the records were reviewed by an AI-assisted reviewer and approved by the owner); DEV evidence; the raw 2026-11-13 supautils `SHOW` output.
- **Superseded drafts:** `docs/R7_FACTS_RECORD_DRAFT.md` and `docs/DS1_TEST_AUTHORIZATION_PACKAGE_DRAFT.md` are marked as superseded by the approved records and kept for history.


### DS-14 resolved: staff act on clients through audited S4 admin functions (2026-12-06)
Decision (user: "Use S4 admin functions"). Staff do not get a new context kind or any standing in a client's
workspace. Each staff action is one `SECURITY DEFINER` function in `nexoro_admin`, owned by `nexoro_admin_definer`.
The database re-checks the signed context, a one-use purpose claim naming exactly the action, and that the signed user
is an active platform admin, then writes an audit row. First function: `nexoro_admin.create_tenant` (`ad1_0001`,
S5-T02). The context's tenant is the NEW tenant, which has no members, so staff gain nothing in any workspace.
Not applied to the development database. Later staff actions (suspend, limits) add functions the same way.

### Hook approvals may be optional if absent (2026-12-06)
`ApprovedTrigger.optional_if_absent` (set only for `ensure_rls`) makes a hook that Supabase does not ship on a
project report INFO instead of ATTENTION ("approved as optional; not present"), and the same for
`public.rls_auto_enable` when every approved trigger using it is optional. When the hook IS present it is checked
exactly like any other approval (every field and the definition hash). Found on the STAGING project, which has neither
`ensure_rls` nor `public.rls_auto_enable`. Reviewed by Claude Sonnet 5.5 (AI-assisted technical review); approved by
Atul (human project owner).

### RR-2 staging canary result and decision (2026-12-06; one run by the owner)
- **Run:** `python -m app.db.canary --env staging` ran once in one rolled-back transaction on the STAGING project (a throwaway role `nxcanary_7f2cfc1774317fa0` with a random SCRAM verifier sent as a bound parameter and set inside the server by a `DO` block). The canary tool was extended to accept `--env staging` for this (same guards, `--confirm-ref`, T9 hook gate). The project reference was supplied by the owner and is not recorded here.
- **Evidence (owner-exported Supabase Postgres log, 100 rows, 14:09:02Z to 14:58:45Z; and API/edge log, 8 rows):** the DDL control `CREATE ROLE nxcanary_7f2cfc1774317fa0 ...` appears once (14:53:19Z), so the search sees this channel. The bound-parameter control, the nested `ALTER ROLE` control, the verifier salt, the verifier key prefix and `SCRAM-SHA-256` are absent from both exports (searched by the assistant in the saved files). The Postgres log shows top-level DDL only, consistent with `log_statement=ddl`. A `bootstrap verify` run at 14:56:26Z logged `role "nexoro_app" does not exist`: the bootstrap was not applied.
- **Not covered (residual):** Supavisor/pooler logs were not exported; `auto_explain` logs bound values for calls over 10 s (a slow call is not exercised; the password statement is not expected to take that long); `pg_cron`, `pg_net`, `pg_tle`, `pgsodium`, `plan_filter` and `plpgsql_check` remain unassessed; the canary does not call `pg_temp.nexoro_set_app_password` itself; one run, one project.
- **Decision (owner, 2026-12-06):** the staging evidence supports proceeding to the Stage 1.2c bootstrap with the residual items above accepted as open. This does not clear the verifier-exposure risk in general and does not apply to the pooler. Reviewed by Claude Sonnet 5.5 (AI-assisted technical review); approved by Atul (human project owner).

### Stage 1.2c: amended bootstrap applied to STAGING (2026-12-06; run by the owner)
- **Run:** `python -m app.db.bootstrap apply --env staging --confirm-ref <ref>` (the owner's own run; the reference is not recorded here): "Bootstrap applied to nexoro-staging: 44 statements in one transaction". Before it: the staging preflight was clean (no Nexoro role or schema; hook gate matched reviewed approvals; `ensure_rls` and `public.rls_auto_enable` optional and absent), and the RR-2 decision above was recorded.
- **Verify (read-only, `python -m app.db.bootstrap verify --env staging`, owner-pasted output):** every check printed PASS and none FAIL: the five roles (four NOLOGIN owner roles, `nexoro_app` LOGIN, NOINHERIT, no elevated attributes, connection limit as approved, no memberships); only `postgres` is a member of each owner role and it can SET ROLE without inheriting; the five schemas have the designed owners and ACLs; `nexoro_app` has USAGE on `nexoro`, `nexoro_sec`, `nexoro_admin`, `nexoro_auth` and nothing on `nexoro_migrations` (MIG-T1); default privileges grant nobody but the owner; `nexoro_app` role settings (empty `search_path`, statement 15 s, idle-in-transaction 30 s, lock 5 s).
- **Not yet done:** the post-apply preflight re-run, the migration chain (`ds1_0001` to `rw1_0001`), and its verification. There is no staging teardown. A successful `verify` does not show that the `nexoro_app` password works (no login test was run). Reviewed by Claude Sonnet 5.5 (AI-assisted technical review); owner-run and owner-approved (Atul, human project owner).

### Principal key loader may run at a later chain revision (2026-12-06)
`app.db.context_keys` (`load`, `retire`, `revoke`) required the recorded migration revision to be exactly `ds1_0001`, so a new environment had to load the key between two migration runs. Staging was migrated in one run to `rw1_0001` (S1-T06), so `load --env staging` refused ("the recorded revision is not exactly ds1_0001"); nothing was written. **Decision (owner):** accept exactly one recorded revision that is `ds1_0001` or a later revision in `migrate.REVISIONS`. Basis: only `principal_sql.py` (`ds1_0001`) defines `nexoro_sec.context_keys`; no later migration touches it, and the INSERT would fail and roll back if the table shape were wrong. Unchanged: one transaction, the T9 hook gate, the table lock, the live-key limit, the shared-secret refusal and `--confirm-ref`. Unknown, missing or multiple revisions are still refused. Tests: `tests/test_context_keys.py` (74 passed with the staging suite). Reviewed by Claude Sonnet 5.5 (AI-assisted technical review); approved by Atul (human project owner).

### S8-T04 hosting choices (owner, 2026-12-07)
- **Approved, all five as recommended:** (1) public reachability for STAGING only, synthetic data, no real customer data; (2) Render `starter` for the API, worker and frontend (about $7 a month each on Render's public pricing; the Singapore price and the worker's fit in 512 MB are unconfirmed); (3) region Singapore, with the Singapore-to-Mumbai latency measured during the hosted run (if too slow, move the database, not the API); (4) the frontend on Render as `nexoro-staging-web`; (5) no model provider for the first run: the read-only `check` smoke run only.
- **Not authorised by this:** applying the blueprint, entering any secret, or any billable model call (one `task` run needs its own explicit approval). Production deployment still needs separate approval (2026-11-09 rule). Reviewed by Claude Sonnet 5.5 (AI-assisted); approved by Atul (human project owner).

### 2026-12-25 — Render compute plans for staging (S8-T04)
- **Owner decision (Atul):** the API (`nexoro-staging-api`) and the frontend (`nexoro-staging-web`) use Render's `free` plan; the worker stays `starter` (about $7 a month). This replaces point (2) of the 2026-12-07 approval for those two services only; the other four points stand. Chosen over three `starter` (about $21 a month) to save cost while staging is used by the owner alone.
- **Consequences:** a free web service sleeps after about 15 minutes idle, so the first request after idle is slow and a smoke run or latency measurement must wake it first; measured latency is not representative of an always-on service. Switch the API to `starter` before any demonstration or customer use. Render's free-tier hours, limits and whether a free service may use a Docker image are from memory and unverified: check the Render dashboard before applying.
- **Not authorised by this:** applying the blueprint, entering any secret, or a billable model call. Reviewed by Claude Sonnet 5.5 (AI-assisted).

### 2026-12-26 — Production region: database and servers together in Singapore
- **Owner decision (Atul):** production's Supabase project and its Render services are created in the SAME region, **Singapore** (Supabase `ap-southeast-1`). Staging stays as it is (servers in Singapore, database in Sydney).
- **Why:** on staging one small task without AI takes 36 to 39 s. Replayed locally it makes about 520 database round trips, one after another: 37.3 s with a simulated 92 ms per trip, 2.0 s with 2 ms (`docs/evidence/S8-T08.md`, Part 4). Render lists no Sydney or Mumbai region.
- **Cannot be corrected later:** neither Supabase nor Render can change the region of an existing project or service (their region pages, read 2026-12-26). Check both regions BEFORE creating production.
- **Consequences:** staging timings are not representative of production. The same-region time is a local simulation, not a hosted measurement: measure it on production before the first client.
- **Check first:** whether any client requires its data to stay in another country. That would reopen this decision.
- **Not authorised by this:** creating any production project or service.

### 2026-12-26 — Keeping the credential encryption key safe (SEC-C9, BAK-C5)
- **Owner decisions (Atul), from `docs/S8-T08_KEY_SAFEKEEPING_DESIGN.md`:** (D1) the copy of `NEXORO_CREDENTIAL_KEY` is kept in the owner's password manager, plus one sealed paper copy for production, stored elsewhere; never in Supabase or beside a backup. (D2) Build the key check tool now and run the drill on staging. (D3) Build a tool that re-locks stored credentials with a new key before the first real client.
- **Open:** (D4) the second person who can reach the production key. The staging drill (BAK-T3) passed on 2026-12-26; production needs its own key, copy and drill. RG2 stays closed.

### 2026-12-26 — Second sign-in step for platform admins (M4, AUTH-C9, ADM-C7)
- **Owner decisions (Atul), from `docs/S8-T06_ADMIN_MFA_DESIGN.md`:** (D1) authenticator app codes through Supabase; no text messages. (D2) A platform admin account needs the code for everything it does, client workspaces included; only `GET /api/v1/me` answers without it. (D3) Clients stay as they are; it may be offered to client owners later.
- **Rule:** the API refuses with 403 `mfa_required` unless the verified token is `aal2`. Who is an admin still comes only from the database (AUTH-C3). There is no off switch.
- **Order:** the API rule goes live only together with the code screen.

### 2026-12-27 — Automatic backups (S8-T10, BAK-C1)
- **Owner decisions (Atul), from `docs/S8-T10_BACKUP_OPTIONS.md`:** (D1) our own scheduled copy now on staging; Supabase Pro is added for production when the first real client starts. (D2) Every 6 hours, kept 30 days. (D3) The job runs on Render; copies go to Backblaze B2. (D4) After the staging test the job is removed until the first client.
- **Rule:** the copy is locked before it leaves the job; no server holds the private key. Clients never hold a backup: one copy contains every client's data.
- **Changed by the owner, 2026-12-29:** copies go to Amazon S3 instead of Backblaze B2, whose sign-up kept failing. The 30-day lock and the add-only key stay. New dependency `botocore`, installed only in the backup image, for signing and retries.
- **Not authorised by this:** the storage account, the `backup_reader` login on staging, the paid Render job. Each needs its own approval.

### 2026-12-30 — A person reviews the agent's screen before it clicks or types (S4-T17)
- **Owner decisions (Atul), from `docs/S4-T17_APPROVER_SCREEN_DESIGN.md`:** (D1) the API asks the worker for the waiting screen; on staging the worker becomes a Render private service when this is switched on there. (D2) Only the web page is on the screen, and the browser still only reads: sending a form stays blocked. (D3) The screen must match exactly. (D4) One worker, 15 minutes to answer, and this approval of the design (SECURITY_PLAN §4.8.1, M6) for this flow only.
- **Rule:** without `NEXORO_SCREEN_VIEW_KEY` and the worker's address, no click or text can be approved or run. The picture is never stored; it travels encrypted.
- **Added while preparing the live run, 2026-12-30:** the worker performs exactly the approved action; the model is not asked to repeat it.
- **Not authorised by this:** the image build at E2B, a higher machine limit, a live run with a vision model, the change on Render. Each needs its own approval.

### 2026-12-30 — People of the workspace may watch an agent's screen (S7-T03)
- **Owner decisions (Atul), from `docs/S7-T03_LIVE_SCREEN_DESIGN.md`:** (D1) a new picture about every 3 seconds over the S4-T17 connection, no video. (D2) Owners and members only. (D3) Nothing is recorded. (D4) While an approval waits, the panel links to it instead of showing the screen. The panel's layout follows the owner's drawing.
- **Rule:** a look for a person never counts as the agent's own look, and never comes before the agent's action.
- **Not authorised by this:** a live run, a higher machine limit, the switch on staging. Each needs its own approval.

### 2026-12-31 — People may pause an agent, and an owner may use its computer (S7-T06, S7-T07, S7-T09)
- **Owner decisions (Atul), from `docs/S7-T06_TAKEOVER_DESIGN.md`:** (D1) a click on the picture, and a new picture comes back. (D2) Owners and members pause and continue; only owners use the computer, one at a time. (D3) The same limits as the agent; no separate approval for an owner's own action. (D4) After 15 minutes without a hand-back the task stops and the machine is deleted; the agent never goes on by itself. (D5) Who paused, took, acted and gave back is recorded; never the typed text, never a picture.
- **Rule:** no record, no action. After a pause the agent must look again before it may ask for a click.
- **Not authorised by this:** the new desktop image at E2B, a higher machine limit, a live run, the migration `tk1_0001` on staging. Each needs its own approval.

### 2027-01-01 — An agent sees its screen after each action and may act more than once (S7-T04)
- **Owner decisions (Atul), from `docs/S7-T04_OBSERVATION_DESIGN.md`:** (D1) after each click or text the model gets the new picture without asking. (D2) Several actions in one step, each with its own approval, while the same conversation goes on; replaces "one action per step" of S4-T17. (D3) If no picture can be taken, the action still counts as done. (D4) One live run with a real model that clicks and types.
- **Rule:** an agent that no longer knows what it did in a step may not act in it again. The screen is compared right before every action.
- **Narrower than D2:** 9 actions in a whole task, because each approval uses one of a task's 10 starts (a database limit).
- **Not authorised by this:** a higher machine limit, the live run, staging. Each needs its own approval.

### 2027-01-01 — Stop, a 25-minute limit and an emergency stop that binds people (S7-T08)
- **Owner decisions (Atul), from `docs/S7-T08_EXECUTION_CONTROLS_DESIGN.md`:** (D1) owners and members may stop a task for good; the page asks once. (D2) The machine is gone within about 10 seconds, whatever the worker is doing. (D3) One machine lives 25 minutes at most, waiting included; then the task ends and is not repeated. (D4) A staff stop binds a person who has taken over, at once. (D5) Live proof with three short machines and no AI.
- **Rule:** a database outage deletes no machine; only proof of a stop, or the time limit, does.
- **Not authorised by this:** a higher machine limit, the live run, staging. Each needs its own approval.

### 2027-01-01 — Stored pictures and action records of an agent's computer (S7-T05)
- **Owner decisions (Atul), from `docs/S7-T05_EVIDENCE_OPTIONS.md`:** (D1) key moments only: behind each approval question, after each click or text, and the newest; at most 20 per task; none while a person is in control; private text in a picture is not hidden. (D2) Deleted after 14 days; the written record stays. (D3) Owners and members of the workspace may look; an owner may delete early, which is recorded. (D4) Plain lines, never the typed text, no address after `?`. (D5) In the database, 1 MB per picture, 200 MB per client, never in backups. (D6) A server switch, off by default; a failed save never stops the agent. (D7) Live proof with one short machine and no AI.
- **Rule:** the database itself hides a picture after 14 days, also when the clean-up has not run.
- **Not authorised by this:** the migration `ev2_0001` on staging, switching it on anywhere, a higher machine limit, the live run. Each needs its own approval.

### 2027-01-01 — The end of a grace period acts by itself (S8-T01)
- **Owner decisions (Atul), from `docs/S8-T01_COMPLETION_DESIGN.md`:** (D1) the worker checks overdue clients on its normal visits. (D2) A suspension made by hand stays when the client pays. (D3) Studio shows the present plan, state, limits and end of grace, and the plan list; each read is in the audit log. (D4) Owners only see the overdue line with the date; no e-mail. (D5) When the grace ends the whole workspace is closed and nothing is deleted. (D6) Proven locally first.
- **Rule:** the timer acts once per overdue period; `nexoro_admin.end_grace()` needs no staff claim because it can act only on the client of the signed context, and only after its grace has ended by the database's clock.
- **Not authorised by this:** the migration `pl2_0001` on staging.

### 2027-01-01 — Nexoro is sold by contract; payment stays outside the software
- **Owner decision (Atul):** clients pay under a contract, outside Nexoro. Removed: past due, grace days, the worker closing a client by itself, the owner's overdue line, and the manual payments that were being built. S8-T02 (payment provider) is not needed. Kept: plans as the limits a contract allows, a contract state set by hand (active or ended), suspension by hand, the audit log, and usage and token budgets.
- **Replaces:** D1, D4 and D5 of "The end of a grace period acts by itself (S8-T01)" of the same day. D2 and D3 stay.
- **Rule:** nothing in Nexoro closes a client because of money or a date; a person does.
- **Staging:** the unused `past_due` state and `enforce_grace` of `pl1_0001` stay in the database. `pl2_0001` still needs its own approval.

### 2027-01-01 — Direction after the first client: screens, one job, voice
- **Owner decisions (Atul), from `docs/VISION_ROADMAP.md`:** (V1) Nexoro's own staff may see a client's live screen only when the client allows it, for a limited time, and recorded. (V2) The first job done in depth is the Inbox Worker: it sorts customer emails, drafts replies and sends them after approval. Marketing, the first choice earlier that day, comes later, after shared parts (repeating work, spreadsheets, calendar, customer list). (V4) Away from the screen an agent asks for approval by a phone notification first; calls come later and for small actions only.
- **Today:** only a client's owner and members can see a live screen; no staff access, notification or outgoing call is built.
- **Open:** (V3) the first countries for calls, needed before the voice stage. The present phone plan covers only the US and Canada.
- **Not authorised by this:** building any stage, a provider account, a call, or staff access to a screen. The first client (stage A) comes first.
