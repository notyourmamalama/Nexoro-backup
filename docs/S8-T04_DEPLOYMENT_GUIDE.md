# S8-T04 — Hosted staging deployment guide

**Status: prepared, NOT applied.** Nothing here has been deployed, built as an image, or connected to Render.
`DECISIONS.md` (2026-11-09) requires separate approval for any public deployment. The owner runs every
hosted step; secrets are typed into the host's dashboard, never into chat or the repository.

## What is in the repository
| File | Purpose |
|---|---|
| `backend/Dockerfile` | One image for the API and the worker (dependencies pinned by `uv.lock`, non-root user). |
| `backend/.dockerignore` | Keeps `.env*`, tests, tools and scratch files out of the build. |
| `render.yaml` | Render blueprint: `nexoro-staging-api` (web), `nexoro-staging-worker` (worker) and `nexoro-staging-web` (the frontend, Node), all Singapore and `starter`. |
| `backend/tests/test_deploy_artifacts.py` | Offline checks: no inline secret, every variable is one the code reads, staging only, non-root image. |

## Decisions (all five APPROVED by the owner, 2026-12-07; recorded in `DECISIONS.md`)
1. **Public reachability.** APPROVED for STAGING only, with synthetic data (the demo workspace) and no real customer data.
2. **Plan and cost.** Changed 2026-12-25 (docs/DECISIONS.md): `free` for the API and the frontend (they sleep after about 15 minutes idle), `starter` for the worker (about $7 a month; whether it fits in 512 MB is unconfirmed).
3. **Region.** APPROVED: Singapore, then measure the Singapore-to-Mumbai latency during the hosted run. If it is too slow, move the database, not the API.
4. **Frontend host.** APPROVED: Render, as `nexoro-staging-web`. It needs `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL` and
   `NEXT_PUBLIC_SUPABASE_ANON_KEY` at BUILD time (public values, inlined into the bundle); set `CORS_ORIGINS` on the API to the
   frontend's URL. Never set the local-development sign-in mode on a hosted service (a test enforces this).
5. **Model provider.** APPROVED: none for the first run. Only the read-only `check` smoke run; one billable `task` run needs a separate explicit approval.

## Variables (names only; values are the owner's)
Shared by API and worker (`nexoro-staging` group): `SUPABASE_PROJECT_REF`, `SUPABASE_URL`,
`DATABASE_ADMIN_URL`, `NEXORO_APP_DB_PASSWORD`, `NEXORO_PRINCIPAL_KEY_ID`, `NEXORO_PRINCIPAL_KEY`,
`AUTH_JWT_ALGORITHMS` (`ES256`: REQUIRED, the API refuses to start without it; found at the first hosted deploy, 2026-12-25), `AUTH_JWT_ISSUER` and `AUTH_JWT_AUDIENCE` (optional: the issuer is derived from `SUPABASE_URL` and the audience defaults to `authenticated`), `NEXORO_CREDENTIAL_KEY_ID`, `NEXORO_CREDENTIAL_KEY`.
Frontend (`nexoro-staging-web`): `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` (all public), `NODE_VERSION=24`.
Fixed in the file: `ENVIRONMENT=staging`, `LOG_LEVEL`, `DATABASE_SSL_ROOT_CERT=/app/certs/supabase-staging-ca.crt`.
API only: `CORS_ORIGINS`. Worker only: `NEXORO_DISPATCHER_KEY_ID`, `NEXORO_DISPATCHER_KEY`. The worker's clients come from the database (`NEXORO_DISPATCH_SOURCE=database`, needs migration `dp1_0001`), not from an environment list.
Worker only, optional: `NEXORO_ALERT_WORKER_URL`, `NEXORO_ALERT_FAILURES_URL`, `NEXORO_ALERT_QUEUE_URL` (secret ping addresses; setup in `docs/S8-T05_ALERTS_OPTIONS.md`).

**Leave unset:** `NEXORO_UPLOADS`. Clients cannot send files unless it is `on`, and it must stay off until files are scanned (M3, `docs/S8-T06_UPLOAD_SAFETY_OPTIONS.md`).

**Not yet listed (add when the feature is wanted):** `NEXORO_MODEL_ROUTES`, `NEXORO_MODEL_ALLOWED`, `NEXORO_MODEL_DEFAULT_ALLOWED` (the aliases every client without its own entry may use; set it with the routes so a new client can use a model without a restart),
`NEXORO_PROVIDER_KEY_VARIABLES` and the provider key variable it names (model tasks); `NEXORO_SANDBOX_BACKEND`,
`NEXORO_E2B_API_KEY` (sandboxes; the E2B provision limit is exhausted, D2); `NEXORO_DESKTOPS` (`on` gives agents desktops; needs the
e2b backend and a template with a screen, S7-T01; same value on the API and the worker); `NEXORO_SCREEN_VIEW_KEY` (a secret, 64 hex characters, the same on both) with
`NEXORO_SCREEN_VIEW_LISTEN` on the worker (`host:port`, private network only) and `NEXORO_SCREEN_VIEW_URL` on the API
(without them no click or text can be approved, S4-T17); `NEXORO_TASK_EVIDENCE` (`on` keeps pictures and actions of an agent's computer, S7-T05; same value on
the API and the worker, only after the migration `ev2_0001`, the new version of both services, and a contract and privacy text that say so); the Gmail variables. The API and
worker refuse to start on a missing or half-set value, and the refusal names the variable, never its value,
so any gap shows up at the first start.

## Owner steps
1. Approve the decisions above. 2. In Render, create the blueprint from `render.yaml` and enter each secret.
3. Confirm the Supabase staging database accepts the host's connection (network rules, TLS verify-full).
4. Smoke, in stages: `python tools/staging_smoke.py check --api <host> --tenant <uuid>` (read-only). Then ONE
   `task ... --allow-model-call` only with explicit approval (billable). While live, record the Singapore-to-
   Mumbai latency and run the two open staging checks (viewer-write refusal, tenant data).
5. Record `docs/evidence/S8-T04.md`; mark the task VERIFIED only if the hosted run meets the criterion.

## Supabase sign-in settings (every new project, production too)
Nexoro cannot see these, so a forgotten one gives no error. Save, reload the page, then test:

| Setting in Supabase | Value | Test |
|---|---|---|
| Authentication, Sign In / Providers, Email: require current password when updating | on | a wrong current password on "My account" is refused |
| Access token expiry (JWT) | 900 seconds | "My account" names 15 minutes |
| Redirect URLs | only this frontend's `/accept-invite` and reset pages | an invitation and a reset link open |

The first one was off on staging until 2027-01-02, and a wrong password was accepted (`docs/S10-T03_MY_ACCOUNT_DESIGN.md`).

## Not proven
The image has never been built (no Docker here) and the blueprint has never been applied. The frontend,
monitoring (S8-T05) and backup/recovery (S8-T08) are outside this change.
