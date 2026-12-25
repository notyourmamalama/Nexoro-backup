# S8-T06 independent security review: package for the reviewer

Prepared 2026-12-25 at commit `f25c7e1` (branch `prototype/investor-preview`). Written by Claude (the AI that built much of
this code), so the reviewer must NOT rely on it as proof: it is a map to the evidence, not the evidence.

## 1. What is being asked
An independent human review of the security posture of the Nexoro prototype as hosted on **staging with synthetic data only**
(release gate RG0). The plan names this review as the last open item of S8-T06. It does not open RG1 (real customer data) or
RG2 (real client integrations); those need the open items in section 7 and the director's written sign-off.

**Independence.** The reviewer should be someone who did not write, approve or operate this code: not Claude, and not the
owner who approved the hook records and decisions.

## 2. Scope
In: the FastAPI backend, the Next.js web app, the Render staging services (`nexoro-staging-api`, `nexoro-staging-web`,
`nexoro-staging-worker`), the Supabase staging project (Auth and Postgres through the pooler), tenant isolation (signed
context and row-level security), platform-admin separation, secrets handling, the CI scans, the invite flow, and the closure
list in `docs/evidence/S8-T06.md`.

Out: production (none exists), real customer data, real client integrations, the E2B browser sandbox behaviour (Stage 7 is
mostly not started), billing, monitoring and alerting (S8-T02, S8-T05).

## 3. System in one paragraph
A client's owner signs in with Supabase Auth. The web app calls the API with the bearer token. The API verifies it and
resolves the user's role in `nexoro.users`/memberships, then runs every database call with a signed tenant context so
PostgreSQL row-level security (RLS, forced) limits rows to one tenant. Platform staff use Master Studio; staff writes go
through `nexoro_admin.*` definer functions that need a signed claim and an active platform admin, and write an audit row. A
worker (separate process) polls the database for tasks, calls the model (NVIDIA NIM) with a per-tenant allow-list, and
writes results. Migrations and the first-admin seed run as the owner role and pass a DDL-hook gate (T9).

## 4. Read in this order
1. `docs/SECURITY_PLAN.md`: controls (section 4), residual risks (section 5), mandatory work (6), gates (7), gate log.
2. `docs/evidence/S8-T06.md`: what was checked, results, owner decisions and the accepted uncertainties with expiries.
3. `docs/DECISIONS.md`: owner decisions and the hook approval records (`Hook approval: nexoro-test-*` and `staging-*`).
4. `docs/evidence/S8-T04.md` (deployment, isolation check), `docs/evidence/S8-T07.md` (onboarding), `docs/S8-T04_DEPLOYMENT_GUIDE.md`.
5. `render.yaml` and `backend/tests/test_deploy_artifacts.py` (what each service gets; secrets are `sync: false`).
6. Code: `backend/app/db/` (bootstrap, `hook_gate.py`, `seed_admin.py`, signed context), `backend/app/api/`, `backend/app/admin/`,
   `backend/app/tasks/`, `backend/app/llm/`, `frontend/src/lib/auth/`.

## 5. Claims to try to break (each is checkable read-only)
| # | Claim | Evidence | How to check |
|---|---|---|---|
| 1 | No secret in git history or the working tree | `backend/tests/test_secret_hygiene.py`; history scan 2026-12-07 | Run the test; run your own scanner (for example gitleaks) over all refs |
| 2 | No server secret in the hosted web bundle | `docs/evidence/S8-T06.md` (2026-12-25) | Download the JavaScript chunks from `nexoro-staging-web` pages and search them; only `sb_publishable_…`, the API and Supabase addresses should appear |
| 3 | Data API cannot reach Nexoro data | V4 section of the S8-T06 evidence | SQL in section 6 below (needs a read-only staging login) |
| 4 | Tenant isolation holds at the API and the database | `docs/evidence/S8-T04.md` (`tenant-data`), test suites `test_tenant*`, RLS tests | Review the RLS policies; try cross-tenant reads with two accounts on staging |
| 5 | Only a platform admin can create a client or write the admin tables | `nexoro_admin.create_tenant` signed-claim check | Review the definer function; try the Studio route as a non-admin |
| 6 | The service-role key exists only on the API service | `render.yaml`, `backend/app/admin/invites.py` | Inspect each Render service's environment names (not values) |
| 7 | Database connections require SCRAM and verified TLS | `docs/SECURITY_PLAN.md` 4.13, commit `a5a53fb` | Review `app/db/settings.py` and the connection builders |
| 8 | Python and JavaScript dependencies have no unaccepted known advisories | CI workflow `.github/workflows/security-scan.yml` | Re-run `pip-audit` and `npm audit`; check the two accepted ignores |
| 9 | The migration and seed paths cannot run unreviewed DDL hooks | `hook_gate.py`, `ddl_hook_policy_staging.py`, `DECISIONS.md` records | Review the gate and the seven staging approvals |

## 6. Commands and queries
Backend (from `backend/`, with `PYTHONPATH=.` and the project virtual environment):
`pytest -p no:cacheprovider -q tests/test_secret_hygiene.py`; the full suite takes about an hour.
Dependency audits: `uv export --frozen --no-dev --no-hashes --no-emit-project -o req.txt` then
`uvx pip-audit -r req.txt --no-deps --disable-pip`; frontend: `npm ci` and `npm audit --omit=dev` in `frontend/`.

Database checks for a read-only login on the staging project (the owner can run these for you):
```sql
-- Data API roles have no access to the nexoro schema
select r.rolname,
       has_schema_privilege(r.rolname, 'nexoro', 'USAGE') as schema_usage,
       count(c.oid) filter (where has_table_privilege(r.rolname, c.oid, 'SELECT,INSERT,UPDATE,DELETE')) as tables_open,
       count(c.oid) as nexoro_tables
from (values ('anon'), ('authenticated'), ('authenticator'), ('service_role')) as r(rolname)
cross join pg_class c
join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'nexoro'
where c.relkind in ('r', 'p', 'v', 'm')
group by r.rolname order by r.rolname;

-- Row-level security is enabled and forced on every nexoro table
select c.relname, c.relrowsecurity, c.relforcerowsecurity
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'nexoro' and c.relkind in ('r', 'p') order by 1;
```
(Some tables may legitimately have RLS off, for example internal reference tables; the reviewer should ask the owner why
for each one that does.)

## 7. Known open items and accepted uncertainties (do not re-report as new)
- Open by design, needed before RG1: M1 incident-response runbook and tabletop, M2 backup/restore and key escrow, M4 MFA for
  platform admins, RR-1 prompt-injection sign-off; M3 before uploads; M6 before Stage 7.
- Accepted with expiry: pillow CVE-2026-137940 and wcmatch CVE-2026-141598 (not reachable; until 2027-03-31 or a fix), RR-4 (no
  channel binding on the pooler), RR-2 residuals (SCRAM verifier logging; pooler logs not exported).
- Not shown: that role settings (`statement_timeout` and others) take effect through the pooler (DS1 row 14, part 2).
- DS1 row 16 rollback on Supabase; the `e2b` transitive licences; viewer-write refusal on staging (no API path to add a viewer).
- Invite flow: only Supabase's built-in email sender was exercised (team addresses only); no resend; no per-address rate limit.
- Staging is on Render's free and starter plans, public over the internet with synthetic data. There is no monitoring or alerting.
- CI actions are pinned to major versions, not commit hashes.

## 8. Questions the reviewer is asked to answer
1. Is anything in section 5 false, overstated or unproven by its evidence?
2. Can one tenant read or write another's data through any route, the worker, or the admin functions?
3. Can a non-admin reach any `nexoro_admin.*` function or Studio action, or forge the signed context?
4. Is the invite flow safe (open redirects, token handling in the `/accept-invite` page, the redirect allow-list, the service key)?
5. Are the accepted uncertainties in section 7 acceptable at RG0, and which must be closed before RG1?
6. Anything missing from the plan that you would expect (for example rate limiting, logging of secrets, session handling)?

## 9. Rules for the reviewer
- Staging only, read-only, synthetic data. Do not create real accounts or send real email. Do not run migrations, seeds or
  model calls. Ask the owner before anything that changes state.
- Never paste or store a key, token or password in the findings. Secret values stay in the Render and Supabase dashboards.
- Claude's notes (this file included) are leads, not conclusions.

## 10. What to return
A short written report: findings ranked by severity, each with where, how to reproduce, and the suggested fix; a verdict on
whether the S8-T06 criterion is met at RG0 and what blocks RG1. Record it in `docs/evidence/S8-T06.md` and the gate log of
`docs/SECURITY_PLAN.md`, with the reviewer's name and date, so the owner can decide the task's status.
