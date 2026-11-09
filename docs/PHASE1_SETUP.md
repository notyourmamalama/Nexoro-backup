# Phase 1 — Environment Setup Checklist

Status: **waiting for the user to create the Supabase projects.** No database work starts until every
item in Part A is done and Part B (Stage 1.0) has passed and been reviewed by the director.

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
7. **Data API:** if the form offers an "Enable Data API" option, set it according to decision **E1**
   (Part E).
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
2. **Data API**, according to decision **E1**:
   - **If disabling (recommended):** open
     `https://supabase.com/dashboard/project/<ref>/integrations/data_api/overview` and turn
     **"Enable Data API"** off. Then none of the auto-generated REST endpoints respond.
   - **If keeping it:** open
     `https://supabase.com/dashboard/project/<ref>/integrations/data_api/settings`, turn
     **"Automatically expose new tables"** off, and do not add any `nexoro*` schema.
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
- The username in the string is `postgres.<ref>`. Replace `[YOUR-PASSWORD]` with the database password,
  **percent-encoding** reserved characters (`@`→`%40`, `#`→`%23`, `/`→`%2F`, `:`→`%3A`, `&`→`%26`,
  `?`→`%3F`, space→`%20`).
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

Starts only after A9. The first action is installing **`psycopg`** (approved for Stage 1.0 only).
Nothing is created or changed in either database.

| Check | How | Pass condition |
|---|---|---|
| B1 Files | Both env files exist and are git-ignored. Only variable **names** are printed. | All required variables set in both |
| B2 Separation | Compare refs, hosts, passwords and keys across files (comparison results only, no values) | Every pair differs; `ENVIRONMENT` is `development` / `test`; each URL's username matches its own ref |
| B3 Connectivity | TLS connection to each project via the session pooler as `postgres` | `SELECT version()` succeeds; `ssl` reported in use |
| B4 V2 pgcrypto | `pg_available_extensions`, `pg_extension` | `pgcrypto` available (schema recorded) |
| B5 V4 Data API | REST request with the publishable key for a `nexoro` profile | Rejected (Data API disabled, or schema not exposed) |
| B6 V7 Logging | `SHOW` logging settings, where Supabase permits | Recorded; risk assessed |
| B7 V9 Clock | Database `clock_timestamp()` vs local UTC | Skew far below the 30 s expiry |
| B8 Clean projects | List non-system schemas and roles | No unexpected objects |
| B9 Latency | Time simple round trips from the laptop to each project | Recorded (baseline for the region decision) |

V1, V3, V5, V6 and V8 need roles or objects. They run in Stages 1.2–1.4, **on `nexoro-test` first**,
and on `nexoro-dev` only after they pass.

Stage 1.0 ends with a report and **stops** for director review.

---

## Part C — Test-isolation safety guard (built in Stage 1.1)
- Database tests load **only** `backend/.env.test`, never `backend/.env`.
- Tests refuse to run unless `ENVIRONMENT=test` **and** the project ref in the database URL matches
  `SUPABASE_PROJECT_REF` in `.env.test` **and** differs from the ref in `backend/.env`.
- Destructive fixtures (reset, truncate) exist only in the test harness and re-check the guard before
  they act.
- Tests that need no database (the current suite) keep running without any env files.

---

## Part D — Phase 1 stages (each ends with a report and waits for review)

| Stage | Scope | New dependencies | Gate before the next stage |
|---|---|---|---|
| 1.0 | Environment verification (Part B) | `psycopg` | Director confirms environments |
| 1.1 | Engine, session and settings; safety guard (Part C) | `sqlalchemy`, `alembic` | Guard tests pass; existing checks green |
| 1.2 | Bootstrap: schemas `nexoro`, `nexoro_sec`, `nexoro_admin`; roles `nexoro_app`, `nexoro_sec_owner`, `nexoro_admin_definer`; grants and revokes | — | V1, V3 verified; app connects as `nexoro_app` (V5) |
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

Open:
1. **E1 — Data API.** **Recommendation: disable it entirely in both projects.** This updates my earlier
   recommendation. Nexoro never uses the Data API, and with it off "none of the auto-generated REST
   endpoints respond, regardless of grants or RLS". Supabase Auth and Storage are separate services. That
   they keep working with the Data API off is expected but **not yet verified**; it is checked when
   Auth arrives in Phase 2. The Data API can be re-enabled later. The alternative is to keep it on with "Automatically expose new tables"
   off. Decide **before** creating the projects, because the creation form may ask.
2. **E2 — Production database region** (later, before deployment). See "Regions and latency" in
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
