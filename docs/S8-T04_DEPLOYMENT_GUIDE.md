# S8-T04 — Hosted staging deployment guide

**Status: prepared, NOT applied.** Nothing here has been deployed, built as an image, or connected to Render.
`DECISIONS.md` (2026-11-09) requires separate approval for any public deployment. The owner runs every
hosted step; secrets are typed into the host's dashboard, never into chat or the repository.

## What is in the repository
| File | Purpose |
|---|---|
| `backend/Dockerfile` | One image for the API and the worker (dependencies pinned by `uv.lock`, non-root user). |
| `backend/.dockerignore` | Keeps `.env*`, tests, tools and scratch files out of the build. |
| `render.yaml` | Render blueprint: `nexoro-staging-api` (web) and `nexoro-staging-worker` (worker), Singapore, `starter` plan. |
| `backend/tests/test_deploy_artifacts.py` | Offline checks: no inline secret, every variable is one the code reads, staging only, non-root image. |

## Decisions the owner must make first
1. **Public reachability.** The API gets a public URL. Approve that for STAGING, or choose a private option.
2. **Plan and cost.** `starter` is a placeholder; Render bills per service (two services here).
3. **Region.** Singapore is provisional; the database is in Mumbai, so every round trip crosses regions.
   Measure before trusting it (`DECISIONS.md`, latency note).
4. **Frontend host.** Not chosen, so not in the blueprint. The frontend needs `NEXT_PUBLIC_API_URL`,
   `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` and `NEXT_PUBLIC_AUTH_MODE` at build time.
5. **Model provider.** Which key the worker may use for model tasks (billable).

## Variables (names only; values are the owner's)
Shared by API and worker (`nexoro-staging` group): `SUPABASE_PROJECT_REF`, `SUPABASE_URL`,
`DATABASE_ADMIN_URL`, `NEXORO_APP_DB_PASSWORD`, `NEXORO_PRINCIPAL_KEY_ID`, `NEXORO_PRINCIPAL_KEY`,
`AUTH_JWT_ISSUER`, `AUTH_JWT_AUDIENCE`, `NEXORO_CREDENTIAL_KEY_ID`, `NEXORO_CREDENTIAL_KEY`.
Fixed in the file: `ENVIRONMENT=staging`, `LOG_LEVEL`, `DATABASE_SSL_ROOT_CERT=/app/certs/supabase-staging-ca.crt`.
API only: `CORS_ORIGINS`. Worker only: `NEXORO_DISPATCHER_KEY_ID`, `NEXORO_DISPATCHER_KEY`, `NEXORO_DISPATCH_TARGETS`.

**Not yet listed (add when the feature is wanted):** `NEXORO_MODEL_ROUTES`, `NEXORO_MODEL_ALLOWED`,
`NEXORO_PROVIDER_KEY_VARIABLES` and the provider key variable it names (model tasks); `NEXORO_SANDBOX_BACKEND`,
`NEXORO_E2B_API_KEY` (sandboxes; the E2B provision limit is exhausted, D2); the Gmail variables. The API and
worker refuse to start on a missing or half-set value, and the refusal names the variable, never its value,
so any gap shows up at the first start.

## Owner steps
1. Approve the decisions above. 2. In Render, create the blueprint from `render.yaml` and enter each secret.
3. Confirm the Supabase staging database accepts the host's connection (network rules, TLS verify-full).
4. Smoke, in stages: `python tools/staging_smoke.py check --api <host> --tenant <uuid>` (read-only). Then ONE
   `task ... --allow-model-call` only with explicit approval (billable). While live, record the Singapore-to-
   Mumbai latency and run the two open staging checks (viewer-write refusal, tenant data).
5. Record `docs/evidence/S8-T04.md`; mark the task VERIFIED only if the hosted run meets the criterion.

## Not proven
The image has never been built (no Docker here) and the blueprint has never been applied. The frontend,
monitoring (S8-T05) and backup/recovery (S8-T08) are outside this change.
