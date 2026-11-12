# Phase 1 — Environment Setup Checklist

Status: **Part A done. Stage 1.0 complete and approved by the director (2026-11-10)**; results are in
Part B. **Stage 1.1 implemented (2026-11-10), awaiting director review**; nothing connects to a
database yet.

**Before any later stage connects to a database:** download the Supabase root certificate for TLS
`verify-full` (Database Settings → SSL Configuration) and place it as described in
[`backend/certs/README.md`](../backend/certs/README.md). Without it the engine refuses to build.

Ground rules (director decisions — see `DECISIONS.md`):
- Two **completely separate** Supabase projects: `nexoro-dev` and `nexoro-test`, both in
  **South Asia (Mumbai), `ap-south-1`**. Different passwords and keys. No production data in either.
- The user creates the projects personally. Claude never creates them.
- **Never paste secrets into chat**, issues, commits or logs. Secrets go only into the local, git-ignored
  `backend/.env` (dev) and `backend/.env.test` (test).
- Phase 1 needs **only** database access plus the public project URL and publishable key. The secret
  API key (`sb_secret_…`), the legacy `service_role` key and the JWT secret are **not** needed. Do not
  copy them anywhere.

Steps below follow the Supabase docs as of 2026-11-09 (sources at the end). Where the docs do not
describe a screen (the "new project" form), the step says so. If the dashboard shows something
different, keep the defaults and note what you saw (no secrets) so it can be recorded.

---

## Part A — Done by the user

### A1. Before you start
- [ ] The Free plan grants **two free projects**, counted across every organization where you are an
      Owner or Administrator. Make sure two slots are free, or that the organization is on a paid plan.
- [ ] Free projects are **paused after 1 week of inactivity**. Resume a paused project from the
      dashboard before any Nexoro work.
- [ ] Have a password manager ready for the two database passwords.

### A2. Create `nexoro-dev` (repeat as A3 for `nexoro-test`)
The Supabase docs do not list the fields of the "new project" form. These are the fields Nexoro needs:

1. Open <https://supabase.com/dashboard> and sign in.
2. Choose **New project** (direct link: <https://supabase.com/dashboard/new/_>).
3. **Organization:** pick the organization that will own Nexoro.
4. **Project name:** `nexoro-dev`
5. **Database password:** use the generate option. Copy it **only** into your password manager.
6. **Region:** **South Asia (Mumbai)** (`ap-south-1`). The docs list this region. Assume it **cannot be
   changed** after creation; the docs do not say it can.
7. **Data API:** if the form offers an "Enable Data API" option, turn it **off** (decision **E1**,
   approved).
8. Any other options (plan, Postgres version or type, security options): keep the defaults and note
   what was shown.
9. Create the project and wait until the dashboard shows it as ready.

### A3. Create `nexoro-test`
- [ ] Repeat **A2** with project name **`nexoro-test`**, the **same region** (South Asia, Mumbai), and a
      **different, newly generated** database password.

### A4. Security settings — do these in **each** project
In every link below, replace `<ref>` with the project's reference: the part after `/project/` in the
dashboard URL.

1. **Enforce SSL**
   - Open Database Settings: `https://supabase.com/dashboard/project/<ref>/database/settings`
   - In **SSL Configuration**, turn on **"Enforce SSL on incoming connections"**.
   - This triggers a short database reboot, which is harmless on a new, empty project.
2. **Disable the Data API** (decision **E1**, approved):
   - Open `https://supabase.com/dashboard/project/<ref>/integrations/data_api/overview`
   - Turn **"Enable Data API"** off. If it was already turned off in the creation form, just confirm it
     is off.
   - With it off, none of the auto-generated REST endpoints respond, regardless of grants or RLS.
3. **Sign-ups off** (invite-only, decision D6):
   - Open `https://supabase.com/dashboard/project/<ref>/auth/providers`
   - Turn off **"Allow new users to sign up"** and save.
4. **Leave everything else alone.** Do not create tables, roles, policies, extensions or functions,
   and do not run SQL in the SQL editor. Bootstrap scripts and migrations will do this, so it is
   reproducible.

### A5. Collect the values for each project (keep them out of chat)
| Value | Where | Secret? | Used for |
|---|---|---|---|
| Project ref | Dashboard URL `…/project/<ref>` | No | Dev ≠ test safety checks |
| Project URL | `https://<ref>.supabase.co` | No | Data API probe (V4) |
| Publishable key `sb_publishable_…` | **Settings → API Keys** (`…/project/<ref>/settings/api-keys`) | No (public by design) | Data API probe (V4) only |
| **Session pooler** connection string | **Connect** button at the top of the project page → **Session pooler** | **Yes** (contains the password) | Migrations and bootstrap |

Notes on the connection string:
- Choose **Session pooler** (port **5432**). It is IPv4 on every plan. The direct connection is IPv6
  on the Free plan, and the transaction pooler (6543) is evaluated later (V5) before any use.
- Copy the **host exactly from the Connect dialog**. It has the form
  `aws-<index>-<region>.pooler.supabase.com`, and the docs say it cannot be worked out from the region.
  Two projects in the same region normally show the **same** pooler host; that is expected.
- The username in the string is `postgres.<ref>`. Replace `[YOUR-PASSWORD]` with the database password,
  **percent-encoding** reserved characters (`@`→`%40`, `#`→`%23`, `/`→`%2F`, `:`→`%3A`, `&`→`%26`,
  `?`→`%3F`, space→`%20`).
- **Lesson from Stage 1.0:** a raw `@` inside the password makes the database driver split the string at
  the wrong place. The finished string must contain **exactly one** `@`, the one before the host. Use a
  generated password, and a **different** one for each project.
- Use the new **publishable** key, not the legacy `anon` key. Supabase is deprecating the legacy keys
  by the end of 2026.

### A6. Generate local secrets (in your own terminal, never in chat)
You need **four** values: for each environment, one app-database password and one tenant-context
signing key. Run the second command four times:

```bash
cd C:\Nexoro\backend
```
```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### A7. Create the two env files
Create `C:\Nexoro\backend\.env` (dev) and `C:\Nexoro\backend\.env.test` (test) in a text editor.

`backend/.env` — **nexoro-dev only**
```dotenv
ENVIRONMENT=development
SUPABASE_PROJECT_REF=<dev ref>
SUPABASE_URL=https://<dev ref>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<dev sb_publishable_ key>
DATABASE_ADMIN_URL=<dev Session pooler string, password percent-encoded>
NEXORO_APP_DB_PASSWORD=<generated value 1>
TENANT_CONTEXT_KEY_ID=dev-k1
TENANT_CONTEXT_KEY=<generated value 2>
```

`backend/.env.test` — **nexoro-test only**
```dotenv
ENVIRONMENT=test
SUPABASE_PROJECT_REF=<test ref>
SUPABASE_URL=https://<test ref>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<test sb_publishable_ key>
DATABASE_ADMIN_URL=<test Session pooler string, password percent-encoded>
NEXORO_APP_DB_PASSWORD=<generated value 3>
TENANT_CONTEXT_KEY_ID=test-k1
TENANT_CONTEXT_KEY=<generated value 4>
```

Notes:
- `DATABASE_ADMIN_URL` connects as the Supabase `postgres` role. It is used **only** by migrations
  and the bootstrap script, never by the running API.
- The API's own connection is built in Stage 1.2, after the `nexoro_app` role exists. For custom roles
  the shared pooler expects the username `nexoro_app.<ref>` (documented by Supabase; verified in V5).
- The four generated values must all be different, and the dev and test files must not share any
  value except the variable names.

### A8. Confirm the files are git-ignored
Expected output: two matching ignore rules, one per file.

```bash
git -C C:\Nexoro check-ignore -v backend/.env backend/.env.test
```

### A9. Tell me it's ready
Say only that both projects and both files are ready, plus any defaults you noted in A2 step 8. Do not
send any values.

---

## Part B — Stage 1.0: environment verification (by Claude, read-only)

Starts only after A9. The first action is installing **`psycopg`** (approved for Stage 1.0; continued use in Stages 1.1–1.2 approved 2026-11-12, see `DECISIONS.md`).
Nothing is created or changed in either database.

| Check | How | Pass condition |
|---|---|---|
| B1 Files | Both env files exist and are git-ignored. Only variable **names** are printed. | All required variables set in both |
| B2 Separation | Compare refs, usernames, passwords and keys across files (comparison results only, no values); check connection-string encoding offline | Every pair differs **except the pooler host**, which is expected to be identical for projects on the same regional pooler (see note below); `ENVIRONMENT` is `development` / `test`; each username is `postgres.<own ref>`; exactly one structural `@`; whole password percent-encoded |
| B3 Connectivity | TLS connection to each project via the session pooler as `postgres` | `SELECT version()` succeeds; `ssl` reported in use |
| B4 V2 pgcrypto | `pg_available_extensions`, `pg_extension` | `pgcrypto` available (schema recorded) |
| B5 V4 Data API | Requests with the publishable key to `/rest/v1/` (including a `nexoro` profile) and `/graphql/v1` | Both rejected: Data API disabled (E1) |
| B6 V7 Logging | `SHOW` logging settings, where Supabase permits | Recorded; risk assessed |
| B7 V9 Clock | Database `clock_timestamp()` vs local UTC | Skew far below the 30 s expiry |
| B8 Clean projects | List non-system schemas and roles | No unexpected objects |
| B9 Latency | Time simple round trips from the laptop to each project | Recorded (baseline for the region decision) |

**B2 correction (2026-11-10).** The original pass condition wrongly required different pooler hosts.
Projects that share a regional pooler have **identical** pooler hostnames. Project separation is
verified by **distinct project refs** and **distinct `postgres.<project_ref>` usernames** (plus distinct
passwords), not by the hostname.

V1, V3, V5, V6 and V8 need roles or objects. They run in Stages 1.2–1.4, **on `nexoro-test` first**,
and on `nexoro-dev` only after they pass.

Stage 1.0 ends with a report and **stops** for director review.

### Stage 1.0 results (completed 2026-11-10, approved by the director)

**Scope and safety**
- All checks were **read-only**. Every SQL statement ran in a `READ ONLY` transaction
  (`transaction_read_only = on` confirmed during the run), and no `txid_current()` was called.
- **No database writes, schema changes, role creation, migrations or project-setting changes occurred**
  in either project.
- An offline pre-flight (B1, B2 and connection-string encoding) gated every network connection.
- No secret values were printed. Two independent audits of the run logs found no secret values or
  fragments.

**Run history**
1. **First run:** B2 and B3 failed. Both projects had the **same** database password, and it contained an
   unencoded `@`.
   - The database driver's error message printed a **6-character password fragment** in the tool
     output, and the failed hostname lookup may have sent it to the DNS resolver.
   - Response: the log was scrubbed, redaction was hardened to cover credential fragments, and **both
     passwords were rotated**.
2. **Second run:** the offline pre-flight stopped before any connection. An `@` was still unencoded.
3. **Third run:** all pass conditions met.

**Results (both `nexoro-dev` and `nexoro-test`)**
| Check | Result |
|---|---|
| B1 Files | PASS: both files git-ignored and untracked; 8/8 variables; no placeholders |
| B2 Separation | PASS: refs, usernames, database passwords, keys and generated secrets all distinct; exactly one structural `@`; passwords fully percent-encoded; both in `ap-south-1`, session pooler, port 5432. Pooler host identical (expected) |
| B3 Connectivity | PASS: **PostgreSQL 17.11**; **TLS in use** (protocol version not reported by the client library) |
| B4 pgcrypto (V2) | PASS: pgcrypto 1.3 installed in schema `extensions`; `hmac(…, 'sha256')` on a dummy message **matched** the Python reference |
| B5 Data API (V4) | All probes rejected (`/rest/v1/` → 401, `/graphql/v1` → 503). Dashboard later confirmed "Enable Data API" OFF and `nexoro` not exposed in both projects (2026-11-10). **V4 is still NOT VERIFIED** (table probe pending); see `DECISIONS.md` S6 |
| B6 Logging (V7) | Recorded; **V7 PARTIALLY ASSESSED**; see `DECISIONS.md` S6 |
| B7 Clock (V9) | PASS: maximum skew **37 ms** (dev) and **33 ms** (test) against a 30 s expiry |
| B8 Clean projects | PASS: no `nexoro*` schemas or roles; no tables in `public`. Present by default: 9 Supabase schemas, 15 Supabase roles, and one Supabase-provided function `public.rls_auto_enable` (to be examined read-only in Stage 1.2) |
| B9 Latency | Recorded below |

**Latency, measured from the development laptop.** These figures are **not** Render Singapore
measurements and do not answer the production-region question (E2).

| Measurement | dev | test |
|---|---|---|
| Query round trip `select 1` (median / p95) | 60 / 77 ms | 62 / 86 ms |
| Full transaction BEGIN + query + COMMIT (median) | 194 ms | 207 ms |
| TCP connect to pooler (median) | 78 ms | 177 ms |
| New connection including TLS and authentication (median) | 449 ms | 616 ms |
| Estimated signed-context (S3) overhead per transaction (about 4 round trips) | ~241 ms | ~248 ms |
| HTTPS request to the project API (median) | 1003 ms | 1244 ms |

**Outstanding from Stage 1.0**
- ~~Manual dashboard confirmation that "Enable Data API" is off, in both projects (V4).~~ **Done
  2026-11-10:** OFF in `nexoro-dev` and `nexoro-test`; `nexoro` absent from exposed schemas in both.
  V4 stays NOT VERIFIED until the table probe (Stage 1.3 or later).
- Read-only examination of `public.rls_auto_enable` before any migration (Stage 1.2).
  `python -m app.db.inspection event-triggers --env test` (finding M-3) is implemented offline,
  pending review and **not run live**; its summary stays BLOCKED until approvals are committed
  (`DECISIONS.md`, SECURITY_PLAN SEC-C12).
- The two mandatory Stage 1.2 requirements recorded in `DECISIONS.md` (SCRAM verifier; bound
  parameters for tenant-context tokens).

---

## Part C — Test-isolation safety guard (built in Stage 1.1)
- Database tests load **only** `backend/.env.test`, never `backend/.env`.
- Tests refuse to run unless `ENVIRONMENT=test` **and** the project ref in the database URL matches
  `SUPABASE_PROJECT_REF` in `.env.test` **and** differs from the ref in `backend/.env`.
- Destructive fixtures (reset, truncate) exist only in the test harness and re-check the guard before
  they act.
- Tests that need no database (the current suite) keep running without any env files.
- **Implemented in Stage 1.1:** `app/db/guard.py` (`require_test_database`), the `db` pytest marker
  (skipped unless `--run-db`; with `--run-db` the session stops if the guard refuses), and
  `NEXORO_DISABLE_DOTENV=1` for the whole test session so the API settings never read `backend/.env`.

---

## Part D — Phase 1 stages (each ends with a report and waits for review)

| Stage | Scope | New dependencies | Gate before the next stage |
|---|---|---|---|
| 1.0 | Environment verification (Part B) — **complete, approved 2026-11-10** | `psycopg` (installed: `psycopg[binary]` 3.3.8) | Director confirms environments — **done** |
| 1.1 | Engine, session and settings; safety guard (Part C) — **complete, committed `13b9a3b`** (CA certificate `3529a97`) | `sqlalchemy` 2.1.8, `alembic` 1.20.1 (+ `mako` 1.4.3, `markupsafe` 3.0.4) | Guard tests pass; existing checks green |
| 1.2 | Bootstrap tooling (schemas `nexoro`, `nexoro_migrations`, `nexoro_sec`, `nexoro_admin`; roles `nexoro_owner`, `nexoro_sec_owner`, `nexoro_admin_definer`, `nexoro_app`; grants, revokes, default privileges) and the read-only inspection tool. **Offline work complete**: checkpoint `22c60e6` approved as offline implementation; review corrections committed in `44c9afd`; the M-3 event-trigger inspection and its corrective batches (R4–R7, M1–M3, H1, L1–L4, A1 N1–N3) implemented and verified offline as checkpoint A1 (full offline regression 1182 passed / 8 live skipped; Stage 1.2b mutations: 88/88 A1-affected mutations caught on the current tree, the remaining 65 carried as historical evidence from the pre-A1 151/151 run; strict static checks). **A2 live read-only verification passed** (2026-11-12, `nexoro-test`: G1 8/8, G1a role model agrees, G1b facts collected; see `DECISIONS.md`); L-3 Phase 2 (SCRAM-SHA-256 enforced on every authenticated connection) implemented offline, uncommitted, pending review; remaining live gates (L-3 Phase 2 live re-check DBT-T5 to DBT-T7, D4/R7, SEC-T8b canary) not authorized; **bootstrap not applied** | — | V1, V3 verified; app connects as `nexoro_app` (V5); **MIG-T1**: `nexoro_app` has no access to migration state; live checks of the read-only helper (**DBT-T7**) and TLS `verify-full` (**DBT-T5**); channel-binding and SCRAM-only capability results (**DBT-T6**, V10, L-3); SCRAM verifier logging canary (**SEC-T8b**, currently **BLOCKED**) before the bootstrap is applied; `public.rls_auto_enable` examined read-only (M-3 `inspection event-triggers`: implemented and verified offline, not run live; stays BLOCKED until reviewed approvals, the Supabase facts record for every DDL-executing role, a pinned bootstrap search_path (M2) and the T9 re-check exist) |
| 1.3 | Core tables (`tenants`, `users`, `memberships`, `resource_limits`, `audit_logs`) with composite keys; Alembic round-trip | — | Migrations up/down/up clean |
| 1.4 | Signed tenant context (S3), RLS policies, context-key bootstrap | — | S5 context tests, T9, T9b, T10 pass; V6, V8 measured |
| 1.5 | Cross-tenant admin functions (S4 checklist) | — | S4 catalog and behaviour tests pass |
| 1.6 | Domain tables (`teams`, `agents`, `team_members`, `tools`, `agent_tool_grants`); append-only audit | — | T6, T13 pass |
| 1.7 | Full gate run on `nexoro-test`, then migrations applied to `nexoro-dev` | — | All gates green; V1–V9 status table complete |

---

## Part E — Decisions

Resolved:
- Region: South Asia (Mumbai) `ap-south-1` for both projects.
- Render: Singapore is provisional and needs latency testing.
- Dependencies: approved per stage.
- **E1 — Data API: disabled in both projects (APPROVED).** Supabase Auth and Storage stay in the
  architecture. Their compatibility with a disabled Data API is **not yet verified**. Tests AS1–AS9 in
  `DECISIONS.md` verify it when Auth and Storage are implemented. If either needs the Data API, work
  stops and the dependency is reported before any architecture change.

Open:
1. **E2 — Production database region** (later, before deployment). See "Regions and latency" in
   `DECISIONS.md`.

---

Sources (Supabase docs, read 2026-11-09):
- [Regions](https://supabase.com/docs/guides/platform/regions)
- [Connecting to Postgres](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [SSL enforcement](https://supabase.com/docs/guides/platform/ssl-enforcement)
- [Securing your API](https://supabase.com/docs/guides/api/securing-your-api)
- [API keys](https://supabase.com/docs/guides/api/api-keys)
- [Auth general configuration](https://supabase.com/docs/guides/auth/general-configuration)
- [Billing on Supabase](https://supabase.com/docs/guides/platform/billing-on-supabase)
- [Pricing](https://supabase.com/pricing)
