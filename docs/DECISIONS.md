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
- The RLS design must be reviewed carefully (see notes below).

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

## RLS design review notes (input for Phase 1 — not yet implemented)

The proposal used transaction-local settings `app.tenant_id` and `app.is_platform_admin` read by RLS
policies. Points to resolve in Phase 1:

1. **What the setting protects against.** Any session connected as the app role can set these values,
   so RLS keyed on them protects against *application bugs* (a forgotten tenant filter), not against a
   compromised backend or leaked DB credentials. That is acceptable only if the DB credentials exist
   solely in backend environments, and the anon/authenticated Supabase roles have no access to Nexoro tables.
2. **Transaction-local only.** Always `set_config('app.tenant_id', $1, true)` (equivalent to `SET LOCAL`).
   A session-level `SET` would leak across pooled connections to another tenant's request.
3. **Fail closed when unset.** After a custom setting has been used in a session, it reads back as an
   empty string, not NULL. Policies must use `NULLIF(current_setting('app.tenant_id', true), '')::uuid`
   so an unset value matches no rows (instead of erroring or matching unexpectedly).
4. **Remove `app.is_platform_admin` as a blanket RLS bypass.** A single boolean that disables tenant
   isolation is too powerful a lever. Proposed instead: admin endpoints that act on one tenant set
   `app.tenant_id` to that tenant explicitly; the few genuinely cross-tenant admin queries (tenant list,
   global audit view) use a separate, narrowly granted DB role or `SECURITY DEFINER` functions, each
   covered by tests. Platform-admin status is decided in the backend from our `users` table, never from
   JWT claims or client input.
5. **Keep Nexoro tables off Supabase's Data API.** Use a dedicated `nexoro` schema that is not exposed,
   and revoke privileges from `anon` and `authenticated`.
6. **Coverage test.** A test fails if any table with a `tenant_id` column lacks RLS enabled + forced
   and a policy.
7. **Connection pooling.** Transaction-local settings work with both Supabase pooler modes; prepared
   statements do not work in transaction mode. To be verified in Phase 1 (see D5).

These notes require director approval before Phase 1 implements RLS.
