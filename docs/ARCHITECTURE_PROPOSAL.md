# Nexoro — Technical Architecture Proposal (v0.1, for approval)

Status: **Approved with amendments (2026-11-09).** The amendments in [`DECISIONS.md`](DECISIONS.md) take precedence over this document.
Date: 2026-11-09

---

## 1. Environment inspection

### 1.1 Project directory
`D:\Nexoro` is **empty** (no files, no hidden files) and is **not a git repository**. There is no existing code to preserve; this is a greenfield build.

### 1.2 Development machine

| Item | Found | Notes |
|---|---|---|
| OS | Windows 11 Home 10.0.22631 | Shell: Windows PowerShell 5.1 |
| CPU / RAM | Intel i3-7100U (2C/4T), **8 GB RAM** | Constrains how many local services we run at once |
| Disk | D: 459 GB free | Fine |
| Node.js / npm | v24.21.0 / 11.19.0 | OK for Next.js. No pnpm/yarn (npm is enough) |
| Python | 3.14.7 (default), **3.12.16 available via uv** | uv 0.13.7 installed |
| git | **NOT installed** | Required before Phase 0 |
| Docker | **NOT installed** | No local Supabase stack / testcontainers |
| PostgreSQL | **NOT installed** | |
| Redis | **NOT installed** | Redis has no official Windows build |
| WSL | Not available | |
| Supabase / Vercel / GitHub CLIs | Not installed | Not needed until later phases |
| VS Code | Installed | |

### 1.3 Consequences for the agreed stack
The agreed stack is sound, but four components do not run natively or comfortably on this machine: **Postgres, Redis, Celery (Windows), and Playwright-in-a-worker on 8 GB RAM**. Section 9 lists these as architectural issues with recommendations.

---

## 2. Architectural principles

1. **The backend is the only authority.** The browser never talks to the database directly. Next.js calls FastAPI; FastAPI enforces auth, tenancy, permissions and approvals. Supabase is used for **Auth and Storage**, not as a client-side data API.
2. **Tenant isolation in three layers:** (a) every tenant-owned row has `tenant_id`; (b) a repository layer that cannot query tenant data without a tenant context; (c) Postgres RLS as defence-in-depth (see §5).
3. **Agents never hold privileges.** The LLM only *proposes* tool calls. A deterministic `ToolExecutor` checks grants, scopes, limits and approval policy *every time* before executing.
4. **Everything that executes is recorded:** runs, tasks, LLM calls, tool invocations, approvals, admin actions.
5. **Provider-agnostic AI layer:** LangGraph orchestrates; LLM calls go through our own `LLMProvider` interface (Anthropic first).
6. **Minimal dependencies**, each justified.

---

## 3. System overview

```
                ┌───────────────────────────── Vercel ─────────────────────────────┐
                │  Next.js app                                                      │
                │   /studio/*   Master Studio (platform_admin only)                 │
                │   /app/*      Client Workspace (tenant users)                     │
                │   Supabase Auth (browser SDK) → obtains JWT                       │
                └───────────────┬───────────────────────────────┬──────────────────┘
                     HTTPS (JWT)│                     WSS (JWT) │
                ┌───────────────▼───────────────────────────────▼──────────────────┐
  Render        │ FastAPI  "api" service                                            │
  web service   │  /api/v1/admin/*   → require platform_admin                       │
                │  /api/v1/client/*  → require tenant membership + role             │
                │  /ws               → event stream (subscribes to Redis pub/sub)   │
                │  Domain services · Repositories · Audit · Policy engine           │
                └───────┬───────────────────────┬───────────────────────┬──────────┘
                        │ SQLAlchemy            │ enqueue / control     │ pub/sub
                ┌───────▼────────┐      ┌───────▼────────┐      ┌───────▼────────┐
                │ PostgreSQL     │      │ Redis          │◄─────┤ events         │
                │ (Supabase)     │      │ broker + bus   │      └───────▲────────┘
                │ RLS policies   │      └───────┬────────┘              │
                │ LangGraph      │              │                       │
                │ checkpoints    │      ┌───────▼───────────────────────┴────────┐
                └───────▲────────┘      │ Celery workers  (Render bg worker)      │
                        │               │  queue "runtime": LangGraph runs        │
                        └───────────────┤  queue "browser": Playwright tools      │
                                        │  LLMProvider → Anthropic API            │
                                        └─────────────────────────────────────────┘
```

**Three components, clear boundaries:**

| Component | Code location | Boundary |
|---|---|---|
| Master Studio | `frontend` route group `(studio)` + `backend/app/api/admin` | Only `platform_admin` role. Separate router, separate dependency guard. |
| Client Workspace | `frontend` route group `(workspace)` + `backend/app/api/client` | Only members of the tenant; every query tenant-scoped. |
| AI Runtime | `backend/app/runtime` (+ Celery worker entrypoint) | No HTTP surface of its own. Receives jobs from the queue; writes results via the same repositories; emits events to Redis. Imports domain models but **not** API routers. |

---

## 4. Repository layout (monorepo)

```
nexoro/
├─ frontend/                      Next.js (App Router), TS, Tailwind, shadcn/ui
│  ├─ src/app/(auth)/             login, callback
│  ├─ src/app/(studio)/studio/    Master Studio pages
│  ├─ src/app/(workspace)/app/    Client Workspace pages
│  ├─ src/lib/api/                typed API client (generated from OpenAPI)
│  ├─ src/lib/ws/                 WebSocket client + TanStack Query cache updates
│  ├─ src/stores/                 Zustand (UI state only, never server data)
│  └─ src/components/ui/          shadcn components
├─ backend/
│  ├─ app/
│  │  ├─ core/        config (pydantic-settings), security (JWT verify), logging
│  │  ├─ db/          engine, session, tenant context, base model
│  │  ├─ models/      SQLAlchemy models
│  │  ├─ schemas/     Pydantic request/response models
│  │  ├─ repositories/tenant-scoped data access
│  │  ├─ services/    business logic (clients, teams, agents, approvals, audit…)
│  │  ├─ policy/      permission + approval policy engine
│  │  ├─ api/admin/   Master Studio endpoints
│  │  ├─ api/client/  Client Workspace endpoints
│  │  ├─ api/ws.py    WebSocket gateway
│  │  └─ runtime/
│  │     ├─ providers/   LLMProvider interface, AnthropicProvider, FakeProvider (tests)
│  │     ├─ graphs/      LangGraph graphs: single_agent, team (boss→workers)
│  │     ├─ tools/       Tool registry, ToolExecutor, tool implementations
│  │     ├─ events.py    event publishing (Redis)
│  │     └─ worker.py    Celery app + tasks
│  ├─ alembic/
│  └─ tests/
├─ docs/              architecture, ADRs, runbooks
├─ .env.example       (no secrets committed — ever)
└─ README.md
```

**Recommendation:** one Next.js app with two route groups rather than two separate apps (see Decision D2).

---

## 5. Identity, tenancy and permissions

### 5.1 Authentication
- Supabase Auth issues JWTs to the browser. FastAPI verifies them (Supabase JWKS / signing key from env) on every HTTP request and WebSocket connect.
- Identity in our DB: `users` row keyed by Supabase `auth.users.id`.
- Client users are **invited/created by Master Studio** (no public sign-up), via the Supabase Admin API called **only from the backend** with the service key (never sent to the browser).

### 5.2 Roles
| Scope | Role | Capabilities |
|---|---|---|
| Platform | `platform_admin` | Everything in Master Studio, across all tenants. Stored in our DB, not trusted from JWT claims. |
| Tenant | `owner` | Manage tenant users, connections, approvals, permitted agent settings |
| Tenant | `member` | Chat, submit objectives, view runs, approve if granted |
| Tenant | `viewer` | Read-only reports and history |

Exact permission strings (e.g. `agents.configure`, `runs.pause`, `approvals.decide`) are checked in backend dependencies; the frontend only hides UI.

### 5.3 Tenant isolation (defence in depth)
1. **Schema:** every tenant-owned table has non-null `tenant_id` + composite indexes.
2. **Application:** each request resolves a `TenantContext`; repositories require it and always filter by `tenant_id`. Admin endpoints must pass an explicit tenant id — there is no "unscoped" repository for tenant data.
3. **Database RLS:** the API/worker connect as a dedicated role **without** `BYPASSRLS`. Each transaction runs `SET LOCAL app.tenant_id = …` (and `app.is_platform_admin`), and RLS policies on every tenant table check it. A bug that forgets a filter returns zero rows instead of another tenant's data.
4. **Tests:** a cross-tenant test suite that attempts to read/modify tenant B's data as tenant A, for every resource.

---

## 6. Core data model (initial)

```
tenants(id, name, slug, status, created_at)
users(id = supabase uid, email, display_name, is_platform_admin)
memberships(tenant_id, user_id, role)
resource_limits(tenant_id, max_agents, max_teams, monthly_token_budget, max_concurrent_runs, …)
usage_records(tenant_id, period, tokens_in, tokens_out, tool_calls, cost_estimate)

teams(id, tenant_id, name, description, orchestration_enabled, boss_agent_id NULL)
agents(id, tenant_id, name, role_title, system_prompt, model, temperature,
       status[active|paused|disabled], client_editable_fields jsonb)
team_members(team_id, agent_id, position)

tools(id, key, name, description, risk_level[read|write|sensitive], input_schema)   -- global catalogue
agent_tool_grants(agent_id, tool_id, tenant_id, config jsonb, requires_approval bool)
connections(id, tenant_id, provider, account_label, encrypted_credentials, scopes, status)

conversations(id, tenant_id, agent_id | team_id, created_by)
messages(id, conversation_id, tenant_id, role, content, run_id NULL)

runs(id, tenant_id, team_id | agent_id, objective, mode[independent|team],
     status[queued|running|awaiting_approval|paused|succeeded|failed|terminated],
     started_by, started_at, finished_at, error, graph_thread_id)
tasks(id, run_id, tenant_id, parent_task_id, assigned_agent_id, instruction,
      status, attempt, max_attempts, result, error)
tool_invocations(id, task_id, tenant_id, tool_id, input, output, status, duration_ms)
llm_calls(id, task_id, tenant_id, provider, model, tokens_in, tokens_out, latency_ms)
approvals(id, tenant_id, run_id, tool_invocation_id, requested_action, payload_summary,
          status[pending|approved|rejected|expired], decided_by, decided_at)

audit_logs(id, tenant_id NULL, actor_type[user|agent|system], actor_id, action,
           target_type, target_id, metadata, ip, created_at)    -- append-only
```

---

## 7. AI Runtime design

### 7.1 Provider abstraction
```python
class LLMProvider(Protocol):
    async def complete(self, req: CompletionRequest) -> CompletionResult: ...
    def stream(self, req: CompletionRequest) -> AsyncIterator[StreamEvent]: ...
```
- `AnthropicProvider` uses the official `anthropic` SDK directly (tool use, streaming, prompt caching). Default model configurable per agent (e.g. `claude-sonnet-5-5` for workers, `claude-opus-5-5` for Boss Agents — to be confirmed for cost).
- `FakeProvider` returns scripted responses so runtime logic is tested deterministically without API cost.
- We do **not** use `langchain-anthropic`; LangGraph nodes call our provider. This keeps the abstraction ours and the dependency set small.

### 7.2 Execution modes
- **Independent mode (single agent):** graph `agent → (tool_call → policy → execute)* → respond`. Used for chat and single-agent objectives.
- **Team mode (Boss Agent):** graph
  `boss_plan → dispatch(tasks) → worker_execute[n] → boss_review → (re-plan | finish)`.
  The Boss can only delegate to agents that are members of its team. Each worker task is a `tasks` row with retries (`attempt / max_attempts`, exponential backoff). Results return to the Boss as structured messages; the Boss writes the final report.
- If `orchestration_enabled = false`, the team's agents are available only individually.

### 7.3 Tool execution & permissions
```
LLM proposes tool_use ─► ToolExecutor
    1. tool granted to this agent in this tenant?          no → reject (recorded, told to LLM)
    2. input validates against tool's JSON schema?          no → reject
    3. tenant limits (rate, budget) ok?                     no → reject
    4. risk == sensitive OR grant.requires_approval?       yes → create Approval, interrupt graph
    5. execute with tenant-scoped credentials (decrypted only inside executor)
    6. record tool_invocation + audit log, emit event
```
- The LLM is only *shown* granted tools, **and** the executor re-checks — prompt injection cannot add tools.
- Credentials for connected accounts are encrypted at rest (AES-GCM, key from env) and never placed in prompts.

### 7.4 Approvals, pause, terminate
- LangGraph **checkpointing in Postgres** (`langgraph-checkpoint-postgres`) persists graph state. An approval-required step uses a LangGraph `interrupt`; the run becomes `awaiting_approval`, the worker is released. When a client approves, the API enqueues a `resume` job.
- **Pause:** sets a flag in Redis + DB; graph checks it between nodes, checkpoints and exits cleanly → `paused`. Resume re-enqueues from checkpoint.
- **Terminate:** same flag with `terminate`, plus Celery revoke for stuck tasks → `terminated`.
- Master Studio can pause/terminate any run; clients can pause/terminate runs in their tenant (if permitted).

### 7.5 Live monitoring
Workers publish events (`run.status`, `task.started`, `llm.token`, `tool.invoked`, `approval.requested` …) to Redis channel `tenant:{id}`. The FastAPI WebSocket gateway authenticates the socket, subscribes only to channels the user may see, and forwards events. The frontend applies events to the TanStack Query cache. Studio admins may subscribe to all tenants.

---

## 8. Frontend design
- **TanStack Query** owns all server state; **Zustand** only for UI state (sidebar, selected run, chat draft).
- Typed API client generated from FastAPI's OpenAPI schema (`openapi-typescript`), so frontend and backend types cannot drift.
- Next.js `middleware` redirects by session/role for UX only; every authorisation decision is repeated in FastAPI.
- The Next.js server holds **no** admin secrets; only the public Supabase URL + anon key go to the browser.

---

## 9. Architectural issues found (require approval)

### Issue A — No local Postgres / Docker
- **Problem:** No Postgres, no Docker. Local Supabase stack needs Docker and ~4 GB RAM.
- **Consequence:** Can't run migrations or integration tests locally; local Supabase would overload 8 GB RAM.
- **Recommendation:** Install **native PostgreSQL 17 for Windows** for local dev + tests (lightweight). Use a **hosted Supabase project** (free tier) for Auth/Storage in dev, and later as the production database. Our RLS uses `app.tenant_id` session settings (not Supabase-only `auth.uid()`), so the same migrations run on both.

### Issue B — Redis and Celery on Windows
- **Problem:** Redis has no official Windows build; Celery does not officially support Windows (the default prefork pool fails).
- **Consequence:** The worker cannot run the way it will in production on Render (Linux).
- **Recommendation:** Dev: use a free hosted Redis (Upstash or Render Key Value) or Memurai (Redis-compatible Windows build); run Celery locally with `--pool=threads`. Production on Render: normal Linux Celery worker. Keep the job interface (`enqueue_run`, `resume_run`, `cancel_run`) behind a small `JobQueue` abstraction so the rest of the code is unaware of Celery.

### Issue C — RLS is bypassed by default from a backend
- **Problem:** If SQLAlchemy connects as `postgres` / the Supabase service role, **all RLS is silently bypassed**.
- **Consequence:** "RLS" would exist on paper only.
- **Recommendation:** As in §5.3 — dedicated `nexoro_app` role without `BYPASSRLS`, `SET LOCAL app.tenant_id` per transaction, and an automated test that fails if any tenant table lacks a policy. Migrations run as a separate owner role.

### Issue D — Python 3.14 default
- **Problem:** Machine default is Python 3.14; some packages (Playwright, asyncpg/psycopg wheels, Celery deps) lag on the newest Python.
- **Recommendation:** Pin the backend to **Python 3.12** via uv (`.python-version`), matching Render's supported runtimes.

### Issue E — Playwright resource cost
- **Problem:** Browser automation is memory-heavy; on Render it needs browser binaries in the image.
- **Recommendation:** Isolate browser tools on a separate Celery queue/worker (`browser`), deployed as its own Render service (Docker) only when Phase 7 arrives. Locally, run it only when testing browser tools.

### Issue F — git not installed
- **Recommendation:** Install Git for Windows before Phase 0 so every phase is a reviewable commit.

---

## 10. Decisions requested from the project director

| # | Decision | My recommendation |
|---|---|---|
| D1 | Local infra per Issues A/B (native Postgres + hosted Supabase Auth + hosted Redis/Memurai + Celery threads pool) | Approve |
| D2 | One Next.js app with `/studio` and `/app` route groups vs two separate Next.js apps | One app now (half the RAM, one deploy); backend boundary is what enforces security. Can split later without backend changes. |
| D3 | Supabase used for Auth + Storage only; all data access through FastAPI (no Supabase client-side table access) | Approve |
| D4 | Direct `anthropic` SDK behind `LLMProvider` (no LangChain chat-model wrappers) | Approve |
| D5 | LangGraph Postgres checkpointer for pause/resume/approval | Approve |
| D6 | Client sign-up: invite-only from Master Studio | Approve |
| D7 | Default models: Boss = Opus, Worker = Sonnet, cheap utility = Haiku | Confirm cost appetite |
| D8 | Python 3.12 pinned | Approve |

---

## 11. Proposed development phases

Each phase ends with a report (files, libraries, features, tests, issues, next steps) and waits for approval.

| Phase | Scope | Exit criteria (tested) |
|---|---|---|
| **0. Foundation** | git init, monorepo scaffold, FastAPI skeleton + `/health`, Next.js skeleton, config via env, `.env.example`, lint/format, pytest + vitest wired | Both apps start; health check test passes; no secrets in repo |
| **1. Data & tenancy core** | SQLAlchemy models, Alembic migrations, `nexoro_app` role + RLS, TenantContext, repositories, audit log service | Migrations up/down; cross-tenant isolation tests pass; RLS coverage test passes |
| **2. Auth & RBAC** | Supabase JWT verification, users/memberships, platform_admin guard, permission dependencies, invite flow | Unauthorised / wrong-tenant / wrong-role requests rejected in tests |
| **3. Master Studio core** | Admin API + UI: clients, users, teams, agents, boss designation, tool grants, resource limits, audit log viewer | CRUD works end-to-end in browser; API tests |
| **4. Runtime v1 – single agent chat** | LLMProvider (Anthropic + Fake), single-agent graph, conversations/messages, Celery + Redis, WebSocket streaming | Real chat with an agent from Client Workspace; runtime tests with FakeProvider |
| **5. Tools, permissions, approvals** | Tool registry, ToolExecutor, 2–3 safe built-in tools, approval interrupts, approval UI | Ungranted tool rejected; sensitive tool blocks until approved; tests |
| **6. Team orchestration** | Boss/worker graph, tasks, retries, pause/resume/terminate, live run monitor (Studio + Workspace) | Objective → Boss delegates → workers → report, visible live; failure/retry tests |
| **7. Integrations** | Encrypted connections, first OAuth provider, Playwright browser tool on its own queue | Connected account usable only by granted agents in owning tenant |
| **8. Limits, usage & reports** | Token/cost metering, limit enforcement, task history and reports | Over-budget run blocked; reports accurate |
| **9. Deployment** | Vercel (frontend), Render (API, worker, Redis), Supabase prod project, migrations pipeline | Deployed prototype passes smoke tests |

---

## 12. Dependencies (proposed minimum)

**Backend:** fastapi, uvicorn, sqlalchemy (2.x), psycopg (3), alembic, pydantic-settings, pyjwt[crypto], httpx, redis, celery, langgraph, langgraph-checkpoint-postgres, anthropic, cryptography; *later:* playwright. *Dev:* pytest, pytest-asyncio, ruff, mypy.

**Frontend:** next, react, typescript, tailwindcss, shadcn/ui (copied components + radix deps), @tanstack/react-query, zustand, @supabase/supabase-js, @supabase/ssr; *dev:* openapi-typescript, vitest, eslint.

---

## 13. Action needed before Phase 0
1. Approve or amend decisions D1–D8.
2. Install **Git for Windows** and **PostgreSQL 17** (Windows installer).
3. Create a **Supabase project** (dev) and a **free Redis** instance (Upstash/Render) — or approve Memurai locally. Keys go into a local `.env` you create; I will never ask you to paste secrets into chat.
4. An **Anthropic API key** will be needed from Phase 4 (local `.env` only).
