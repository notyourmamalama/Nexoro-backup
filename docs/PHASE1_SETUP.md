# Phase 1 — Environment Setup Checklist

Status: **prepared, waiting for the Supabase projects.** No database work starts until every item in
Part A is done and Part B (Stage 1.0) has passed and been reviewed by the director.

Ground rules:
- Two **completely separate** Supabase projects: `nexoro-dev` and `nexoro-test`. Different passwords and
  different keys. No production data in either.
- **Never paste secrets into chat**, issues or commits. Secrets go only into the local, git-ignored
  `backend/.env` (dev) and `backend/.env.test` (test) files.
- Phase 1 needs **only** database access. The Supabase `service_role` / secret API key and the JWT secret
  are **not** needed yet. Do not put them in any file.

Dashboard wording changes over time; if a label below differs, look for the equivalent setting.

---

## Part A — Done by the user (Supabase dashboard + local files)

### A1. Plan and organisation
- [ ] Check the current Supabase plan limits. The free plan allows a limited number of active projects,
      and inactive free projects are paused. A paused project must be resumed before work.
- [ ] Use an organisation that holds no unrelated production projects.

### A2. Create the two projects
- [ ] Create **`nexoro-dev`**.
- [ ] Create **`nexoro-test`**.
- [ ] Put both projects in the **same region**. Choose it to match where the backend will later run
      (Render); the director decides the region (see Part E).
- [ ] Let the dashboard **generate a strong database password** for each project. Store both in a
      password manager. The two passwords must differ.

### A3. Security settings (in **each** project)
- [ ] **Database → SSL:** enable "Enforce SSL on incoming connections".
- [ ] **Data API:** confirm the exposed schemas are only the defaults (`public`, `graphql_public`).
      **Do not** add any `nexoro*` schema. Nexoro never uses the Data API (decision D3).
- [ ] **Authentication → sign-ups:** turn **off** "Allow new users to sign up" (invite-only, decision D6).
- [ ] Do **not** create tables, roles, policies or extensions by hand. Migrations and bootstrap scripts
      will do it, so the setup is reproducible.

### A4. Values to collect (from each project; do not send them to chat)
| Value | Where to find it | Secret? | Used in Phase 1 for |
|---|---|---|---|
| Project ref | The project URL / settings | No | Safety checks (dev ≠ test) |
| Project URL `https://<ref>.supabase.co` | Project settings → API | No | V4 Data API probe |
| Publishable key (or legacy `anon` key) | Project settings → API keys | No (public by design) | V4 Data API probe only |
| **Session pooler** connection string | "Connect" button → Session pooler (port 5432) | **Yes** (contains the DB password) | Migrations and bootstrap |

Use the **session pooler**, not the direct connection. Supabase's direct connection is IPv6-only unless
the IPv4 add-on is bought. The transaction pooler (port 6543) is evaluated in Stage 1.0 / V5 before it
is ever used.

### A5. Generate local secrets (in your own terminal, not in chat)
Run this **four times**: two values per environment (an app database password and a tenant-context
signing key).

```bash
cd C:\Nexoro\backend
```
```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
```

### A6. Create the two env files
Create `backend/.env` (dev) and `backend/.env.test` (test) from the templates below. If the database
password contains special characters, **URL-encode** it inside the connection URL (`@` → `%40`,
`#` → `%23`, `/` → `%2F`, `:` → `%3A`).

`backend/.env` — **nexoro-dev only**
```dotenv
ENVIRONMENT=development
SUPABASE_PROJECT_REF=<dev project ref>
SUPABASE_URL=https://<dev project ref>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<dev publishable or anon key>
DATABASE_ADMIN_URL=postgresql://postgres.<dev project ref>:<url-encoded dev db password>@<dev session pooler host>:5432/postgres
NEXORO_APP_DB_PASSWORD=<generated value 1>
TENANT_CONTEXT_KEY_ID=dev-k1
TENANT_CONTEXT_KEY=<generated value 2>
```

`backend/.env.test` — **nexoro-test only**
```dotenv
ENVIRONMENT=test
SUPABASE_PROJECT_REF=<test project ref>
SUPABASE_URL=https://<test project ref>.supabase.co
SUPABASE_PUBLISHABLE_KEY=<test publishable or anon key>
DATABASE_ADMIN_URL=postgresql://postgres.<test project ref>:<url-encoded test db password>@<test session pooler host>:5432/postgres
NEXORO_APP_DB_PASSWORD=<generated value 3>
TENANT_CONTEXT_KEY_ID=test-k1
TENANT_CONTEXT_KEY=<generated value 4>
```

Notes:
- `DATABASE_ADMIN_URL` uses the Supabase `postgres` role. It is used **only** for migrations and the
  bootstrap script, never by the running API.
- The API's own `nexoro_app` connection is built in Stage 1.2, after the role exists. Expected pooler
  username format: `nexoro_app.<project ref>` (**to verify**, V5).
- Then check that both files are ignored by git (expected output: two matching ignore rules):

```bash
git -C C:\Nexoro check-ignore -v backend/.env backend/.env.test
```

### A7. Tell me when Part A is done
Only say that it's ready. Do not send any values.

---

## Part B — Stage 1.0: environment verification (done by me, read-only)

Requires director approval to add the Phase 1 database driver (`psycopg`). Nothing is created in either
database during Stage 1.0.

| Check | How | Pass condition |
|---|---|---|
| B1 Files | Both env files exist and are git-ignored. Only variable **names** are printed, never values. | All required variables set in both |
| B2 Separation | Compare refs, hosts, passwords and keys between the two files (comparisons only, nothing printed) | Every pair differs; `ENVIRONMENT` is `development` / `test` |
| B3 Connectivity | TLS connection to each project through the session pooler as `postgres` | Both connect; `SELECT version()` succeeds; SSL in use |
| B4 V2 pgcrypto | `pg_available_extensions` / `pg_extension` | `pgcrypto` available (schema recorded) |
| B5 V4 Data API | Anonymous REST request with the publishable key, asking for a `nexoro` profile | Rejected (schema not exposed) |
| B6 V7 Logging | `SHOW` logging settings, where Supabase permits | Recorded; risk assessed |
| B7 V9 Clock | Compare database `clock_timestamp()` with local UTC | Skew well under the 30 s expiry |
| B8 Existing objects | List non-system schemas and roles | Fresh projects: no unexpected objects |

V1, V3, V5, V6 and V8 need roles or objects. They are tested in Stages 1.2–1.4, **on `nexoro-test`
first** and on `nexoro-dev` only after they pass.

Stage 1.0 ends with a report. The director confirms the environments before Stage 1.1.

---

## Part C — Test-isolation safety guard (built in Stage 1.1)
- Database tests load **only** `backend/.env.test`, never `backend/.env`.
- Tests refuse to run unless `ENVIRONMENT=test` **and** the project ref inside the database URL matches
  `SUPABASE_PROJECT_REF` in `.env.test` **and** differs from the ref in `backend/.env`.
- Destructive fixtures (reset, truncate) exist only in the test harness and re-check the guard before
  they act.
- Tests that need no database (the current Phase 0 suite) keep running without any env files.

---

## Part D — Phase 1 stages (each ends with a report and waits for review)

| Stage | Scope | Gate before the next stage |
|---|---|---|
| 1.0 | Environment verification (Part B) | Director confirms environments |
| 1.1 | Add `sqlalchemy`, `psycopg`, `alembic`; engine, session and settings; safety guard (Part C) | Guard tests pass; existing checks green |
| 1.2 | Bootstrap: schemas `nexoro`, `nexoro_sec`, `nexoro_admin`; roles `nexoro_app`, `nexoro_sec_owner`, `nexoro_admin_definer`; grants and revokes | V1, V3 verified; app connects as `nexoro_app` (V5) |
| 1.3 | Core tables (`tenants`, `users`, `memberships`, `resource_limits`, `audit_logs`) with composite keys; Alembic round-trip | Migrations up/down/up clean |
| 1.4 | Signed tenant context (S3) + RLS policies + context-key bootstrap | S5 context tests, T9, T9b, T10 pass; V6, V8 measured |
| 1.5 | Cross-tenant admin functions (S4 checklist) | S4 catalog and behaviour tests pass |
| 1.6 | Domain tables (`teams`, `agents`, `team_members`, `tools`, `agent_tool_grants`); append-only audit | T6, T13 pass |
| 1.7 | Full Phase 1 gate run on `nexoro-test`, then migrations applied to `nexoro-dev` | All gates green; V1–V9 status table complete |

---

## Part E — Decisions needed from the director
1. **Region** for both projects. It should match the planned Render region.
2. **Data API:** keep the default exposed schemas (Nexoro schemas never exposed, proven by B5), or
   disable the Data API entirely if the dashboard allows it. Recommendation: keep the default for now
   and rely on B5. Revisit before any production deployment.
3. Approval to install `psycopg` for Stage 1.0, and `sqlalchemy` + `alembic` in Stage 1.1.
