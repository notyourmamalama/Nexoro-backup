# NEXORO — Master Project Stages & Progress Tracker

Single central progress record. Last updated: **2026-11-29**. Branch `prototype/investor-preview`, HEAD `9a612e6`
(plus ~109 uncommitted changed files that hold the Stage 2.2 email-draft work; see S4).

---

## NEXT ACTION (exactly one)

### S3-T15 — Confirm the E2B backend with one complete live run on the current code

- **Why it is necessary:** the browser sandbox carries S3-T16, S3-T17, S3-T18, S4-T16/T17 and Stage 7. A complete live run passed on 2026-11-24 (E9), but `e2b_backend.py`, `service.py` and `browser.py` were edited after it. One run on today's code turns that evidence into proof for four tasks at once (S3-T15, S3-T16 in part, S3-T18, S7-T02). The harness fixes H1–H4 are already implemented and tested offline (E10), so nothing needs building first.
- **Dependencies:** S3-T14. **Satisfied (VERIFIED).**
- **Exact completion criteria:**
  - [ ] The owner raises `MAX_PROVISIONS` (ledger is 9 of 9; Option B needs 2 more) and approves the spend.
  - [ ] `pytest tests/live/test_e2b_browser_live.py --run-e2b-live -s` runs both sandboxes with the live gate set per `docs/NEXORO_E2B_FINAL_VALIDATION_PLAN.md`.
  - [ ] The results show `validation_complete: true`, no FAIL row, `provider kill at timeout` PASS and `confirmed gone running=0` for both sandboxes.
  - [ ] The results JSON is kept: copy it into `docs/evidence` (D4).
- **Required verification:** the results file, the event log and the provider's own list.
- **Owner approval required:** YES — the provision limit (a code constant plus its pinning tests) and paid E2B (bound about $0.10 for two sandboxes, from the code's price constants).
- **Queued after it:** S3-T17 (add a snapshot-text check, then Step A on current code, then Step B with a real model), S4-T12 (real-model email draft).

**Current development focus:** one clean E2B confirmation, then the real agent browser task (Stage 3), then the real-model email draft (Stage 4).

## Open decisions

| # | Decision | Needed from | Affects | Blocks now? |
|---|---|---|---|---|
| D1 | **Hosted database migration gap.** `fl1_0001` and `dl1_0001` exist only on the local dev database. `docs/DECISIONS.md` (2026-11-22) records the migration SQL as not applied to any live database; no later hosted application is recorded. When and where to apply it. | Owner | S1-T06, S8-T04 | No |
| D2 | **E2B provision limit.** `MAX_PROVISIONS` is 9 and the ledger has 9 attempts, so any live E2B run is refused. Raising it is a code constant plus its pinning tests. | Owner | S3-T15, S3-T16, S3-T17 | **Yes** |
| D3 | **Leftover files.** Nine untracked files (SQL-editor captures and `migrate.py.recovery-copy`) are in `backend/`; none is used by code or tests. Commit, move to `docs/evidence`, or delete. | Owner | none | No |
| D4 | **Live evidence is not protected.** The offline tests write their results and event logs to the same temp-folder names as live runs (about 287 event files on 2026-11-24 alone). The real run's results JSON was overwritten that way. Offline runs should write under a pytest temp directory, and a live run's results should be copied into `docs/evidence`. | Owner | S3-T15 confirmation | No |

---

## Nexoro vision

Nexoro is an AI workforce platform. Customers create and manage AI workspaces. Each workspace has a **Lead Agent**
and customers talk mainly to it. The Lead Agent delegates work to **specialist agents**, each with its own skills,
tools and permissions. Agents execute work in controlled, isolated environments. Customers can observe, supervise
and approve consequential actions. Agents can use integrations and communication identities (email first). The
system gives reliable task execution, results and history, with tenant isolation, permissions and audit as
foundations. Nexoro pays AI providers; customers supply no model keys.

## Stage summary

*Counts are task counts, not a percentage of the product.*

<!-- STAGE-TABLE-START -->
| Stage | Name | Verified tasks | Total tasks | Status |
|---|---|---:|---:|---|
| 1 | Platform Foundation | 7 | 14 | Largely built; core security verified, data features unverified |
| 2 | Model Intelligence & Cost Management | 3 | 10 | Gateway and real NIM verified; tiers, budgets, usage unverified |
| 3 | Execution & Orchestration | 14 | 18 | All local execution, reliability and approval work verified; the E2B backend needs a clean live re-run, then the isolation checks and a real agent browser task |
| 4 | Integrations & Agent Identities | 10 | 21 | Email pipeline verified locally; real-model draft is next |
| 5 | Master Studio | 0 | 11 | APIs exist; Studio is a skeleton |
| 6 | Client Application | 0 | 13 | Early pages exist; none verified |
| 7 | Agent Desktop Visibility & Human Takeover | 0 | 9 | Browser sandbox only |
| 8 | Commercial Readiness & Product Integration | 0 | 9 | Not started |
<!-- STAGE-TABLE-END -->

**Verified task count: 34 out of 105** (a task-count measure only).

---

## Status definitions and evidence rules

| Status | Meaning |
|---|---|
| NOT STARTED | No meaningful implementation evidence exists. |
| IN PROGRESS | Implementation has started but is incomplete. |
| IMPLEMENTED — UNVERIFIED | Code or infrastructure exists, but the acceptance criteria are not proven. |
| VERIFIED | The task's own acceptance criteria are met with sufficient evidence. |
| BLOCKED | A known dependency, approval, environment or external issue prevents progress. |

Evidence order: live provider run > local PostgreSQL end-to-end > focused integration tests > focused unit tests >
code inspection > documentation claims. A module, route, migration, offline test, scripted model or frontend page
alone does not prove a working workflow. Historical evidence is used with its source and date and is **not**
claimed as rerun.

### Evidence sources used in this baseline

| Ref | Date | Source | What it supports |
|---|---|---|---|
| E1 | 2026-11-22 | `docs/DECISIONS.md` (Stage 1.2 closure), commits `2b37bae`..`12086c9` | Live 8-test run on `nexoro-test` (2026-11-12), L-3 and canary checks (owner-run, partly owner-reported). Also states the M2 SQL had not been applied to any live database at that date. |
| E2 | 2026-11-13 | commits `db2dab3`, `4cb1971`, `26a2541`, `fcca044` | RBAC routes, asymmetric JWT validation, DS-1 live scenarios on local PostgreSQL 17.12. |
| E3 | 2026-11-18 | `D:\Phases\2.txt` §7 (owner brief) | Earlier recorded runs: 3,582 passed / 68 skipped; 115 gateway tests; PostgreSQL integration 20/20. Not rerun. |
| E4 | 2026-11-23/24 | `docs/NEXORO_E2B_FINAL_VALIDATION_PLAN.md` §1 | The plan's summary of the 2026-11-23 live run, written before the harness fixes H1–H4 (now implemented). **Superseded by E9 and E10.** Checks 1–11 were never executed live. |
| E5 | 2026-11-28 | commit `9a612e6` message | Real NVIDIA NIM model (nemotron-3.5-lightning-30b-a3b): Lead plans and delegates, a separate worker runs the specialist, result persisted and consolidated, 4 of 4 final live runs; 10 mocked-wire PostgreSQL tests. |
| E6 | 2026-11-29 | this project's Stage 2.2 sessions (not committed) | Agent Identity: live mailbox sync (1 event), live read-only listings, one provider draft created earlier, ledger migration `dl1_0001` applied to the local dev database, draft reconciled and recorded, task `908af995` assigned and executed with replay. 366 focused tests passed (draft guard/ledger/planner/HTTP, Agent Identity, connectors, PostgreSQL ledger and inbound worker on a throwaway cluster); Ruff, format and strict mypy clean. |
| E7 | 2026-11-29 | `pytest --collect-only` | 5,600 tests are **collected**. This is not a pass count; the full suite was not run for this tracker. |
| E8 | 2026-11-29 | Stage 3 mission test runs (this session, local PostgreSQL 17 throwaway cluster, offline) | Observed passes for task, lease, retry, crash, approval, delegation, sandbox and API-to-worker tests; see S3 tasks. No live provider, E2B or paid model was used. |
| E9 | 2026-11-22..24 | Live result files and event logs in the temp folder, read 2026-11-29 | **The real complete run:** 2026-11-24 07:05–07:10 UTC, two sandboxes, `complete=True` (event log only; its results JSON was overwritten, see D4). 2026-11-24 13:44 worker-stack run (`nexoro-worker-live-8eb6c7ba2709.json`): 11 of 11 PASS. 2026-11-23 22:13: earlier pre-fix run, 30 PASS / 4 FAIL, aborted. **Not live:** `nexoro-live-results.json` and `...1795503534-...` (2026-11-24 12:28 and 13:18) and about 286 other event logs are written by the offline tests (sub-second, no sandbox ids). All of these files live outside the repository. |
| E10 | 2026-11-29 | Offline live-harness tests, this session | `pytest tests/test_live_diagnostics.py tests/test_live_events.py tests/test_live_modes.py tests/test_live_gate.py tests/test_live_harness.py tests/test_e2b_worker_stack.py tests/test_conftest_hooks.py`: 259 passed. They cover independent stages, the NOT_TESTED manifest of 14 checks, provider-kill, cookie fixtures. |

---

# STAGE 1 — Platform Foundation

### S1-T01 — Tenant model and signed tenant context
- **Status:** VERIFIED
- **Dependencies:** none
- **Completion criteria:**
  - [x] Every tenant-scoped query runs under a signed, verified tenant context.
  - [x] A principal from tenant A cannot read or write tenant B rows.
- **Evidence required:** focused PostgreSQL integration tests.
- **Current evidence:** E2 (DS-1 live scenarios, local PG 17.12), E3 (tenant context listed implemented and tested), E6 (other-tenant refusals in PostgreSQL ledger/inbound tests, 2026-11-29).
- **Verification:** `tests/test_pg_*` isolation cases; `tests/test_principal_live.py`.
- **Notes:** none.

### S1-T02 — Authentication: asymmetric JWT validation
- **Status:** VERIFIED
- **Dependencies:** none
- **Completion criteria:**
  - [x] Signature, issuer, audience and expiry are validated; invalid tokens are refused.
- **Evidence required:** focused unit/integration tests.
- **Current evidence:** E2 commits `79ea893`, `4cb1971`, `26a2541`; E3.
- **Verification:** auth test modules; dev issuer exercised through the dev stack (2026-11-29).
- **Notes:** the live identity provider is covered by S1-T03.

### S1-T03 — Supabase-issued login end to end
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T02
- **Completion criteria:**
  - [ ] A real Supabase user logs in from the client app and receives a session.
  - [ ] The API accepts that token and resolves the user's tenant and role.
  - [ ] An expired or foreign token is refused.
- **Evidence required:** live run against the configured Supabase project.
- **Current evidence:** `--auth supabase` mode and a login page exist; every recorded workflow used the local dev issuer.
- **Verification:** log in through `/login` against Supabase and call `/me`.
- **Notes:** none.

### S1-T04 — Authorization and RBAC
- **Status:** VERIFIED
- **Dependencies:** S1-T01, S1-T02
- **Completion criteria:**
  - [x] Routes enforce tenant role; owner-only actions refuse members.
  - [x] Admin and client route groups are separated.
- **Evidence required:** focused tests.
- **Current evidence:** E2 commit `db2dab3`; E3; `tests/test_rbac_admin.py`, `tests/test_route_coverage.py` exist; owner-only reconciliation refusal covered in E6.
- **Verification:** route-coverage and RBAC tests.
- **Notes:** the 2026-11-18 count is historical; not rerun.

### S1-T05 — Database schema and migration chain on local PostgreSQL
- **Status:** VERIFIED
- **Dependencies:** none
- **Completion criteria:**
  - [x] The full reviewed revision chain applies to a fresh PostgreSQL.
  - [x] A new revision applies to an existing populated database without data loss.
- **Evidence required:** local PostgreSQL run.
- **Current evidence:** E6: every PostgreSQL test builds the full chain on a throwaway cluster; `dl1_0001` applied on top of `fl1_0001` to the populated local dev DB (backup taken and restored to verify first), row counts intact.
- **Verification:** `tests/pg_support.py::provisioned_cluster`; the 2026-11-29 migration run.
- **Notes:** 16 revisions in `app/db/migrate.py`.

### S1-T06 — Migrations applied to a hosted test/staging database
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [ ] The current chain (through `dl1_0001`) is applied to the hosted test or staging database via the guarded runner.
  - [ ] Version row and constraints are verified there.
- **Evidence required:** staging run with the TEST/staging guard.
- **Current evidence:** E1 records that, as of 2026-11-22, the migration SQL had not been applied to any live database; no later hosted application is recorded. Runner and guards exist.
- **Verification:** `python -m app.db.migrate apply` with the confirm-ref guard.
- **Notes:** a deployment prerequisite, not needed for local product work.

### S1-T07 — Row-level security and tenant isolation
- **Status:** VERIFIED
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [x] RLS is enabled and forced on tenant tables; the application role cannot bypass it or delete ledger rows.
  - [x] Cross-tenant reads, writes and foreign-key crossings are refused.
- **Evidence required:** PostgreSQL integration tests.
- **Current evidence:** E1 (A2 live run on `nexoro-test`), E2, E6 (`channel_drafts` forced RLS, column grants and no DELETE inspected on the live local DB, 2026-11-29).
- **Verification:** `pg_class`/`pg_policies` inspection; isolation tests.
- **Notes:** the `nexoro_app` L-3 check is a documented accepted uncertainty (E1).

### S1-T08 — Agent registry, versions and publishing
- **Status:** VERIFIED
- **Dependencies:** S1-T01
- **Completion criteria:**
  - [x] Agents are stored per tenant with immutable versions; a version can be published and read back.
  - [x] A task or channel pins the version it ran with.
- **Evidence required:** focused PostgreSQL tests.
- **Current evidence:** E3 (agent management persistence implemented); the local dev stack serves six seeded agents; tasks record their pinned version (E6).
- **Verification:** agent API and PostgreSQL tests.
- **Notes:** none.

### S1-T09 — Skills and agent permissions
- **Status:** VERIFIED
- **Dependencies:** S1-T08
- **Completion criteria:**
  - [x] Versioned skills can be assigned to an agent.
  - [x] A tool is usable only if the agent's assigned skill grants it.
- **Evidence required:** focused tests plus a workflow use.
- **Current evidence:** E3 (48 skills tests); in E6 the executor required a skill grant for `agentidentity.create_draft` on every run.
- **Verification:** skills tests; the assign route's grant check.
- **Notes:** none.

### S1-T10 — Memory
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [ ] An agent can store, retrieve and archive a memory scoped to its tenant.
  - [ ] Memory is not visible across tenants.
- **Evidence required:** PostgreSQL tests or a workflow.
- **Current evidence:** `app/memory`, memory routes and `tests/test_memory_postgres.py` exist; no recorded pass.
- **Verification:** run the memory PostgreSQL tests.
- **Notes:** none.

### S1-T11 — Knowledge sources and search
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [ ] A source can be added, extracted and searched; proposals need approval.
  - [ ] Results are tenant-scoped.
- **Evidence required:** PostgreSQL tests or a workflow.
- **Current evidence:** `app/knowledge`, routes and `tests/test_knowledge*.py` exist; no recorded pass.
- **Verification:** run the knowledge tests.
- **Notes:** none.

### S1-T12 — File storage and attachments
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [ ] A file can be uploaded, read back and deleted, scoped to tenant.
  - [ ] A file attached to a conversation reaches the agent.
- **Evidence required:** PostgreSQL test or live document workflow.
- **Current evidence:** `app/files`, files routes and a document live test exist; no recorded pass.
- **Verification:** `tests/test_pg_documents.py`, `tests/live/test_nim_documents_pg_live.py`.
- **Notes:** none.

### S1-T13 — Conversations and turns API
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [ ] A customer message creates a turn that reaches the Lead Agent and returns events and messages.
  - [ ] History and summaries are retrievable.
- **Evidence required:** PostgreSQL workflow.
- **Current evidence:** conversations/turns routes and PostgreSQL tests exist; E5 submitted work to the team through the engine, not recorded through this API.
- **Verification:** `tests/test_pg_conversations.py` plus a live turn.
- **Notes:** none.

### S1-T14 — Foundational API surface coverage
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T04
- **Completion criteria:**
  - [ ] Every route is covered by an authorization test.
  - [ ] The API inventory matches the contract.
- **Evidence required:** route-coverage test result.
- **Current evidence:** `tests/test_route_coverage.py` exists; a focused run on 2026-11-29 included it in a larger set that passed (E6).
- **Verification:** run it on its own and record the result.
- **Notes:** none.

---

# STAGE 2 — Model Intelligence & Cost Management

### S2-T01 — Model Gateway and alias routing
- **Status:** VERIFIED
- **Dependencies:** none
- **Completion criteria:**
  - [x] Agents call aliases; the gateway routes to the configured provider; keys stay server-side.
- **Evidence required:** focused tests plus real provider run.
- **Current evidence:** E3 (115 gateway tests), E5.
- **Verification:** `tests/test_model_gateway.py`; E5 live runs.
- **Notes:** none.

### S2-T02 — NVIDIA NIM adapter with real inference
- **Status:** VERIFIED
- **Dependencies:** S2-T01
- **Completion criteria:**
  - [x] A real NIM model answers through the gateway; no key appears in any stored row.
- **Evidence required:** live provider run.
- **Current evidence:** E5 — 4 of 4 final live runs; 10 mocked-wire PostgreSQL tests.
- **Verification:** `tests/live/test_nim_delegation_pg_live.py`.
- **Notes:** one model only.

### S2-T03 — Model tiers and per-tier aliases
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T01, S1-T08
- **Completion criteria:**
  - [ ] Each tier maps to a configured alias; a task's alias comes from its agent's tier.
  - [ ] Each tier alias answers through a real provider.
- **Evidence required:** focused tests plus live run per tier.
- **Current evidence:** `tests/test_model_tiers.py`; the draft planner picks the alias from the tier (offline, E6). Only the nano alias has run live.
- **Verification:** live call per tier alias.
- **Notes:** none.

### S2-T04 — Alias permission enforcement by tier
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T03
- **Completion criteria:**
  - [ ] The gateway refuses an alias above the agent's tier.
  - [ ] Reassigning a task never lowers the intended tier.
- **Evidence required:** focused tests.
- **Current evidence:** the assign guard (agent tier at or above the snapshot) passed offline on 2026-11-29 (E6); the gateway-side refusal has no recorded pass.
- **Verification:** gateway tier tests.
- **Notes:** none.

### S2-T05 — Escalation policy
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T03
- **Completion criteria:**
  - [ ] A failed or uncertain attempt escalates to a stronger alias only when policy allows.
  - [ ] The escalation decision is recorded.
- **Evidence required:** focused tests and one live escalation.
- **Current evidence:** `tests/test_escalation.py` exists; no recorded pass or live run.
- **Verification:** run it and perform one live escalation.
- **Notes:** none.

### S2-T06 — Token accounting and usage records
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T02
- **Completion criteria:**
  - [ ] Each real model call writes a usage record with tokens, alias and task.
  - [ ] Records are tenant-scoped.
- **Evidence required:** PostgreSQL inspection after a live run.
- **Current evidence:** E5 captures per-call token evidence in the live test; usage persistence from a live run is not separately recorded.
- **Verification:** inspect usage rows after the S4-T12 live run.
- **Notes:** none.

### S2-T07 — Budgets, reservations and spending limits
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T06
- **Completion criteria:**
  - [ ] A call over budget is refused before the provider is contacted.
  - [ ] Reservations are released on failure.
- **Evidence required:** PostgreSQL tests.
- **Current evidence:** `tests/test_budget_reservations.py`, `tests/test_pg_budgets.py`, `tests/test_cost_budget.py` exist; no recorded pass.
- **Verification:** run them.
- **Notes:** none.

### S2-T08 — Usage and cost reporting API
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S2-T06
- **Completion criteria:**
  - [ ] `/usage/summary` and `/usage/records` return correct per-tenant totals.
- **Evidence required:** API test with real records.
- **Current evidence:** routes and `tests/test_usage*.py` exist; no recorded pass.
- **Verification:** run after S2-T06.
- **Notes:** none.

### S2-T09 — Real inference at every tier and on escalation
- **Status:** IN PROGRESS
- **Dependencies:** S2-T03, S2-T05
- **Completion criteria:**
  - [ ] Each tier runs one real task through its alias.
  - [ ] One real escalation completes.
- **Evidence required:** live provider run.
- **Current evidence:** one tier/model verified (E5).
- **Verification:** live runs with recorded alias and tokens.
- **Notes:** approval and paid usage required.

### S2-T10 — Provider failure handling
- **Status:** VERIFIED
- **Dependencies:** S2-T02
- **Completion criteria:**
  - [x] 401/403/404/400 are not retried; 429 and 5xx are bounded; no key in any stored row.
- **Evidence required:** mocked-wire PostgreSQL tests.
- **Current evidence:** E5 — `tests/test_pg_nim_mocked.py` (10 tests), recorded in the commit message; not rerun here.
- **Verification:** that test module.
- **Notes:** none.

---

# STAGE 3 — Execution & Orchestration

### S3-T01 — Task creation through the authenticated API
- **Status:** VERIFIED
- **Dependencies:** S1-T04
- **Completion criteria:**
  - [x] An authenticated `POST /tasks` creates a persisted task with an idempotency key.
  - [x] A duplicate key returns the existing task.
- **Evidence required:** API test against local PostgreSQL.
- **Current evidence:** E8-D (2026-11-29, `tests/test_pg_staging_workflow.py`: 3 passed in 61 s): an authenticated `POST /tasks` persists the task, a separate worker process runs it, the same API reads it back; a viewer is refused (403) and another tenant sees nothing. Duplicate-key replay: `tests/test_tasks.py` in E8-A (2026-11-29, 322 passed, 1 skipped).
- **Verification:** `pytest tests/test_pg_staging_workflow.py tests/test_tasks.py`.
- **Notes:** none.

### S3-T02 — Assignment through the API with guards
- **Status:** VERIFIED
- **Dependencies:** S1-T04, S1-T08
- **Completion criteria:**
  - [x] Assign succeeds for the intended agent through the HTTP route.
  - [x] A different agent is refused unless it covers the scope, tier and channel assignment.
- **Evidence required:** HTTP workflow plus tests.
- **Current evidence:** E6 — assign of `908af995` returned HTTP 200 for the intended agent (2026-11-29); guard tests passed offline.
- **Verification:** `tests/test_draft_planner_http.py`; the live assign.
- **Notes:** none.

### S3-T03 — Dispatcher and separate worker execution
- **Status:** VERIFIED
- **Dependencies:** S3-T02
- **Completion criteria:**
  - [x] A task is picked up by a worker process separate from the API.
  - [x] The result is persisted and retrievable.
- **Evidence required:** local PostgreSQL end-to-end.
- **Current evidence:** E5 (separate worker ran the specialist); E6 (worker completed `908af995` within seconds of assignment, execution recorded).
- **Verification:** `tests/test_pg_process.py`; the two live runs.
- **Notes:** none.

### S3-T04 — Task claiming and leases
- **Status:** VERIFIED
- **Dependencies:** S3-T03
- **Completion criteria:**
  - [x] Two workers never hold one task; leases expire and are recovered; heartbeats extend them.
- **Evidence required:** PostgreSQL concurrency tests.
- **Current evidence:** E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster): `test_a_model_call_longer_than_the_lease_keeps_its_claim_and_runs_exactly_once`, `test_concurrent_workers_reclaiming_an_expired_task_produce_exactly_one_owner`, `test_a_stale_worker_can_neither_heartbeat_nor_finish_once_another_worker_owns_the_task`, two real concurrent connections never claim one task (`test_pg_integration.py`); heartbeat/lease validation in E8-A (2026-11-29, 322 passed, 1 skipped).
- **Verification:** `pytest tests/test_pg_worker_reliability.py tests/test_pg_integration.py tests/test_lease_heartbeat.py`.
- **Notes:** none.

### S3-T05 — Retry and backoff
- **Status:** VERIFIED
- **Dependencies:** S3-T03
- **Completion criteria:**
  - [x] A failed task retries with backoff up to a limit, then fails permanently.
- **Evidence required:** PostgreSQL tests.
- **Current evidence:** E8-A (2026-11-29, 322 passed, 1 skipped): retries back off, stop at the limit, a non-retryable failure ends at once, error text bounded (`tests/test_tasks.py`, `tests/test_task_runner.py`); an exhausted lease fails the task exactly once (E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster)).
- **Verification:** `pytest tests/test_tasks.py tests/test_task_runner.py tests/test_pg_lease_expiry.py`.
- **Notes:** none.

### S3-T06 — Crash recovery
- **Status:** VERIFIED
- **Dependencies:** S3-T04
- **Completion criteria:**
  - [x] A task whose worker dies is recovered once, with no lost or double result.
- **Evidence required:** a real process-kill test.
- **Current evidence:** E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster): `test_a_killed_worker_is_recovered_by_lease_expiry_and_another_worker_finishes` kills a real worker process, the task is reclaimed once and finished once; E8-D (2026-11-29, `tests/test_pg_staging_workflow.py`: 3 passed in 61 s): a killed worker resumes from the completed step and its sandbox execution is recovered. Sandbox recovery: `tests/test_crash_recovery.py` (E8-A (2026-11-29, 322 passed, 1 skipped)).
- **Verification:** `pytest tests/test_pg_worker_reliability.py tests/test_pg_staging_workflow.py tests/test_crash_recovery.py`.
- **Notes:** none.

### S3-T07 — Duplicate-execution prevention for ordinary tasks
- **Status:** VERIFIED
- **Dependencies:** S3-T04
- **Completion criteria:**
  - [x] A task runs at most once per claim; a replayed completion is ignored.
- **Evidence required:** concurrency test.
- **Current evidence:** E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster): `test_two_production_workers_never_run_the_same_task_twice_on_real_postgres`, `test_two_workers_never_claim_the_same_task_with_real_concurrent_connections`, stale workers are fenced; `test_duplicate_delivery_cannot_create_a_second_execution_for_one_attempt` (E8-A (2026-11-29, 322 passed, 1 skipped)).
- **Verification:** `pytest tests/test_pg_integration.py -k 'two_workers or two_production'`.
- **Notes:** none.

### S3-T08 — Lead Agent planning and delegation with a real model
- **Status:** VERIFIED
- **Dependencies:** S2-T02, S3-T03
- **Completion criteria:**
  - [x] The Lead understands the assigned workforce, plans, picks an authorised specialist and delegates.
  - [x] Done with a real model, not a mock.
- **Evidence required:** live run.
- **Current evidence:** E5 — 4 of 4 live runs, with a rule added after a real model answered directly in about 2 of 3 early runs.
- **Verification:** `tests/live/test_nim_delegation_pg_live.py`.
- **Notes:** one model, one workforce shape.

### S3-T09 — Specialist execution in a separate worker
- **Status:** VERIFIED
- **Dependencies:** S3-T08
- **Completion criteria:**
  - [x] The specialist runs the delegated task with only its own skills and tools.
  - [x] The customer's goal is passed as labelled context, not instructions.
- **Evidence required:** live run.
- **Current evidence:** E5.
- **Verification:** same live test.
- **Notes:** none.

### S3-T10 — Result consolidation and derived completion
- **Status:** VERIFIED
- **Dependencies:** S3-T09
- **Completion criteria:**
  - [x] The Lead consolidates child results and completion is derived in code; no completion without a plan.
- **Evidence required:** live run plus mocked-wire tests.
- **Current evidence:** E5.
- **Verification:** same live test; `tests/test_pg_nim_mocked.py`.
- **Notes:** none.

### S3-T11 — Tool execution, grants and permissions
- **Status:** VERIFIED
- **Dependencies:** S1-T09
- **Completion criteria:**
  - [x] A tool runs only with a live connection grant, agent skill grant and task scope.
  - [x] Every call writes an execution record.
- **Evidence required:** tests plus a workflow.
- **Current evidence:** E8-A (2026-11-29, 322 passed, 1 skipped): `tests/test_delegated_tools.py`, `tests/test_task_scope.py`, connector executor tests; unauthorised delegations create no task (E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster)); the execution record exists before the provider is called (`test_crash_recovery.py`); the draft tool ran through the live grant, skill and ledger checks on 2026-11-29 (E6).
- **Verification:** `pytest tests/test_delegated_tools.py tests/test_task_scope.py tests/test_pg_delegation.py`.
- **Notes:** counted UNVERIFIED because only one tool was exercised live.

### S3-T12 — Approval workflows enforced server-side
- **Status:** VERIFIED
- **Dependencies:** S3-T11
- **Completion criteria:**
  - [x] A sensitive call is held until a human approves the exact payload; the approval is consumed once.
- **Evidence required:** PostgreSQL workflow.
- **Current evidence:** E8-A (2026-11-29, 322 passed, 1 skipped): `tests/test_approvals.py` (26 tests) — a sensitive step pauses the task with an exact, digest-bound request; approval runs the action exactly once; rejection, expiry, revocation and cancellation block it; a changed payload, another task or another agent needs a new approval; only another human owner of the same tenant can decide; the executor alone cannot skip the approval; racing executors and racing humans resolve to one; fails closed without a task repository.
- **Verification:** `pytest tests/test_approvals.py tests/test_approval_records.py tests/test_approvals_sql.py`.
- **Notes:** none.

### S3-T13 — Cancellation and timeouts
- **Status:** VERIFIED
- **Dependencies:** S3-T03
- **Completion criteria:**
  - [x] Cancelling stops further steps; a task past its timeout ends in a defined state.
- **Evidence required:** PostgreSQL test.
- **Current evidence:** E8-A (2026-11-29, 322 passed, 1 skipped): cancelling revokes open approvals, a cancelled task never runs, a task cancelled mid-run posts no reply, cancelling during a tool call stops the worker with no further write; a worker that never finishes is cancelled as timed out and never blocks the answer (`tests/test_orchestration.py`); E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster): an exhausted lease ends in a defined failed state.
- **Verification:** `pytest tests/test_tasks.py tests/test_orchestration.py tests/test_pg_lease_expiry.py -k 'cancel or timed_out or exhausted'`.
- **Notes:** none.

### S3-T14 — Sandbox Manager (lifecycle, records, API)
- **Status:** VERIFIED
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [x] A sandbox is provisioned, bound to one tenant and task, tracked and destroyed; credentials are single-use.
- **Evidence required:** focused tests plus live use.
- **Current evidence:** E8-C (2026-11-29, 217 passed; one boundary test then failed and was fixed, see history): `tests/test_sandbox*.py`, `tests/test_browser_driver.py`, `tests/test_pg_browser_egress.py`; E8-B (2026-11-29, 85 passed in 661 s, real PostgreSQL 17 throwaway cluster): one sandbox row per attempt, concurrent opens create exactly one, closed rows are immutable, outages fail closed, the usage record agrees. Backend under test is the in-process one; E2B is S3-T15.
- **Verification:** `pytest tests/test_sandbox.py tests/test_sandbox_boundary.py tests/test_sandbox_sql.py tests/test_pg_integration.py -k sandbox`.
- **Notes:** none.

### S3-T15 — E2B backend: provisioning, network policy and destruction
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T14
- **Completion criteria:**
  - [ ] Provision and readiness; no public traffic; allow-listed hosts only; disallowed hosts, redirects and downloads refused; the sandbox destroyed.
- **Evidence required:** live provider run.
- **Current evidence:** Corrected 2026-11-29. Live: the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9): real provider sandboxes, `run complete=True`; stages PASS: root page, credentials, interaction, redirects and links, ip literals, cookie, runaway page, provider kill at timeout (sandbox gone after its recorded end, we did not destroy it), second-sandbox cookie isolation, second-sandbox cross-environment credential; INCONCLUSIVE by design: network probes and DNS, browser policy, process inspection; both sandboxes `confirmed gone running=0`. The 2026-11-23 22:13 run (30 PASS, 4 FAIL, aborted) was the earlier, pre-fix run whose failing rows (redirect, disallowed link, `fronting_1111`) passed in the 2026-11-24 run. That run, and the 13:44 worker-stack run, are older than the last edits to `app/sandbox/e2b_backend.py` (13:55), `app/sandbox/service.py` (13:59) and `app/connectors/browser.py` (12:56) on 2026-11-24; what those edits changed is not recorded. Offline harness (H1–H4 are implemented): 259 passed on 2026-11-29 (E10).
- **Verification:** `tests/live/test_e2b_browser_live.py`.
- **Notes:** Status stays IMPLEMENTED — UNVERIFIED only because of the edits after the live run. One confirmation run on the current code closes it (full validation plan, Option B). S3-T15 is about the backend and its policy; an agent choosing the actions is S3-T17.

### S3-T16 — Sandbox isolation inspection (checks 1–11)
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [ ] No credential in other processes; key file removed; Chromium sandboxed; no stale downloads; cookies absent in a fresh sandbox; cross-sandbox credential refused; runaway page bounded.
- **Evidence required:** live E2B run.
- **Current evidence:** Part of this is already live: the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9): real provider sandboxes, `run complete=True`; stages PASS: root page, credentials, interaction, redirects and links, ip literals, cookie, runaway page, provider kill at timeout (sandbox gone after its recorded end, we did not destroy it), second-sandbox cookie isolation, second-sandbox cross-environment credential; INCONCLUSIVE by design: network probes and DNS, browser policy, process inspection; both sandboxes `confirmed gone running=0`. Remaining: the three INCONCLUSIVE stages are by design (the probe cannot see the peer address; E2B's metadata address is the provider's own; the API key check cannot be a PASS) and the plan's checks 1–5 (no key in other processes, key file removed, Chromium flags, renderer seccomp) rest on the process-inspection stage. That run, and the 13:44 worker-stack run, are older than the last edits to `app/sandbox/e2b_backend.py` (13:55), `app/sandbox/service.py` (13:59) and `app/connectors/browser.py` (12:56) on 2026-11-24; what those edits changed is not recorded.
- **Verification:** the validation plan's Option A or B.
- **Notes:** Needs a confirmation run on the current code (same run as S3-T15). Paid E2B, owner approval.

### S3-T17 — Real browser task by an agent through the worker
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15, S3-T11, S2-T02
- **Completion criteria:**
  - [ ] A real model asks for browser actions; Nexoro validates and runs them in the agent's own sandbox.
  - [ ] The result and evidence are persisted; the sandbox is destroyed.
- **Evidence required:** live run with a real model and E2B.
- **Current evidence:** `tests/live/test_e2b_worker_live.py` ran live once on 2026-11-24 13:43 (evidence `nexoro-worker-live-8eb6c7ba2709.json`, E9): ledger attempts 8 → 9, one sandbox, `max_sandboxes: 1`, `retries: 0`, all 11 checks PASS, cleanup `confirmed_none_running`. It ran BEFORE the 13:55/13:59 edits to `e2b_backend.py` and `service.py`. Its steps are pre-written `browser.navigate` and `browser.snapshot` calls through `TaskRunner` with no model, so it does not show an agent choosing the actions; it checks the snapshot's host only, not its text.
- **Verification:** run the live worker test.
- **Notes:** Step A (scripted steps, no model) has one recorded pass on older code; it can be rerun only after the owner raises `MAX_PROVISIONS` (ledger is 9 of 9) and a snapshot-text check is added. Step B (a real NIM model chooses the actions) is untouched and is what this task requires. Depends on S3-T15 being re-verified.

### S3-T18 — Sandbox cleanup and termination
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [ ] A stuck or timed-out sandbox is killed by Nexoro and by the provider.
- **Evidence required:** live run.
- **Current evidence:** Offline: `tests/test_crash_recovery.py` and the sandbox suites (E8). Live: provider kill at timeout PASS in the 2026-11-24 07:05 run (sandbox not running after its recorded end, not destroyed by us) and `confirmed gone running=0` for both sandboxes (E9). That run, and the 13:44 worker-stack run, are older than the last edits to `app/sandbox/e2b_backend.py` (13:55), `app/sandbox/service.py` (13:59) and `app/connectors/browser.py` (12:56) on 2026-11-24; what those edits changed is not recorded.
- **Verification:** check 11 of the validation plan.
- **Notes:** Confirmed by the same confirmation run as S3-T15.

---

# STAGE 4 — Integrations & Agent Identities

### S4-T01 — Agent Identity connection and credential storage
- **Status:** VERIFIED
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [x] The API key is stored encrypted, never printed or stored in a row, and used to reach the provider.
- **Evidence required:** live provider run.
- **Current evidence:** E6 — live read-only mailbox listing succeeded using the stored connection (2026-11-29); earlier live calls in the same project.
- **Verification:** `DraftReconciler` lookup; secret-hygiene tests.
- **Notes:** none.

### S4-T02 — Agent mailbox provisioning
- **Status:** VERIFIED
- **Dependencies:** S4-T01
- **Completion criteria:**
  - [x] The Research Agent has its own provider mailbox, bound to one channel.
- **Evidence required:** live provider run.
- **Current evidence:** E6 — channel `626a1ef4…` for `research-agent@agent-identity.dev`.
- **Verification:** channel and identity rows; live listing.
- **Notes:** the other five agents have no mailbox.

### S4-T03 — Channel assignment and intended-agent guard
- **Status:** VERIFIED
- **Dependencies:** S4-T02, S3-T02
- **Completion criteria:**
  - [x] Only agents assigned to the channel with a live tool grant can take its tasks.
- **Evidence required:** tests plus live assign.
- **Current evidence:** E6.
- **Verification:** `tests/test_draft_planner_http.py`.
- **Notes:** none.

### S4-T04 — Mailbox retrieval
- **Status:** VERIFIED
- **Dependencies:** S4-T01
- **Completion criteria:**
  - [x] One owner sync pulls new mail from the provider.
- **Evidence required:** live provider run.
- **Current evidence:** E6 — one live sync stored event `0d022950…`.
- **Verification:** sync route plus event inspection.
- **Notes:** manual trigger only (see S4-T21).

### S4-T05 — Inbound ingestion and duplicate prevention
- **Status:** VERIFIED
- **Dependencies:** S4-T04
- **Completion criteria:**
  - [x] An email becomes one stored event; re-syncing creates none; failed events recover with backoff.
- **Evidence required:** PostgreSQL tests plus live.
- **Current evidence:** E6 — `tests/test_pg_inbound*.py` passed; one live event.
- **Verification:** those tests.
- **Notes:** none.

### S4-T06 — Draft planning: one pending task per email
- **Status:** VERIFIED
- **Dependencies:** S4-T05
- **Completion criteria:**
  - [x] Each inbound email yields exactly one pending, unassigned draft task keyed `email-draft:<event>`; the router never also plans it.
- **Evidence required:** PostgreSQL tests plus live.
- **Current evidence:** E6 — live task `908af995…` created pending and unassigned; planner/ownership tests passed.
- **Verification:** `tests/test_draft_planner.py`.
- **Notes:** none.

### S4-T07 — Model-tier-aware draft tasks
- **Status:** VERIFIED
- **Dependencies:** S4-T06, S2-T03
- **Completion criteria:**
  - [x] The task records the intended agent, tier snapshot and the tier's model alias.
- **Evidence required:** task row inspection.
- **Current evidence:** E6 — `908af995` carries `intended_agent_id` and `intended_tier=nano`.
- **Verification:** task row; planner tests.
- **Notes:** the alias was not exercised against a real model (S4-T12).

### S4-T08 — Draft ledger
- **Status:** VERIFIED
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [x] Migration `dl1_0001` is applied; one row per email; states and constraints enforced; RLS forced.
- **Evidence required:** local PostgreSQL.
- **Current evidence:** E6 — applied 2026-11-29 after a verified backup; constraints, indexes, policies and grants inspected.
- **Verification:** inspection queries; `tests/test_pg_draft_ledger.py`.
- **Notes:** not applied to hosted databases (S1-T06).

### S4-T09 — Provider-boundary duplicate prevention
- **Status:** VERIFIED
- **Dependencies:** S4-T08
- **Completion criteria:**
  - [x] No create-draft request leaves without a committed `creating` row; the claim is spent once.
  - [x] Uncertain outcomes are never retried; a draft whose id cannot be stored fails as `draft_record_failed`.
  - [x] A task for an already-drafted email replays the stored draft.
- **Evidence required:** PostgreSQL tests plus local workflow.
- **Current evidence:** E6 — guard, ledger and PostgreSQL tests; `908af995` replayed with the ledger row unchanged and the draft id returned.
- **Verification:** `tests/test_draft_guard.py`, `tests/test_draft_ledger.py`, `tests/test_pg_draft_ledger.py`.
- **Notes:** the provider has no documented draft idempotency key; protection is Nexoro-side. The guard is in-process trust.

### S4-T10 — Existing-draft reconciliation (data path)
- **Status:** VERIFIED
- **Dependencies:** S4-T08
- **Completion criteria:**
  - [x] An unrecorded provider draft is found by one read-only lookup, proposed as a candidate, and recorded only after owner confirmation.
- **Evidence required:** live read-only lookup plus ledger inspection.
- **Current evidence:** E6 — candidate `01a225f6…` found and recorded as `reconciled` on 2026-11-29.
- **Verification:** the ledger row; the lookup output.
- **Notes:** the write used `record_reconciled` directly; there is no API route (S4-T11).

### S4-T11 — Owner reconciliation API and screen
- **Status:** NOT STARTED
- **Dependencies:** S4-T10, S6-T13
- **Completion criteria:**
  - [ ] An owner can run the lookup and confirm a candidate from the product.
- **Evidence required:** HTTP test.
- **Current evidence:** only the service class exists.
- **Verification:** HTTP test.
- **Notes:** build only if reconciliation is still needed after S4-T12.

### S4-T12 — Real-model email draft end to end
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T01..T10, S2-T02
- **Completion criteria:**
  - [ ] The owner sends ONE new test email to the Research Agent's mailbox (human action).
  - [ ] One sync stores exactly one new event and one pending, unassigned draft task.
  - [ ] The owner assigns it to the intended agent; the worker runs it with the real NIM alias of the agent's tier.
  - [ ] The draft is model-written with no invented facts; recipient and reply target equal the stored sender and message id.
  - [ ] Exactly one unsent provider draft exists in the correct thread; the ledger row is `created`; re-running replays it with no second create request.
  - [ ] Task, execution, usage and ledger rows agree; nothing was sent.
- **Evidence required:** live run with a real model and Agent Identity.
- **Current evidence:** all components verified separately; the provider-create path ran once earlier with a scripted brain, before the guard; the guarded create path has run only offline.
- **Verification:** a live run on the local PostgreSQL stack with a real model; owner approval needed for paid NIM, one sync and one create-draft request.
- **Notes:** none.

### S4-T13 — Draft review and approved send
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T12, S3-T12
- **Completion criteria:**
  - [ ] A human approves a reviewed draft and exactly one send happens; rejection sends nothing.
  - [ ] `can_send` stays false until deliberately enabled.
- **Evidence required:** local PostgreSQL then live.
- **Current evidence:** reply routes (approve/reject/resolve), `tests/test_pg_replies.py` and a send tool exist; sending is deliberately disabled and has not been run live.
- **Verification:** approve one draft to a test address.
- **Notes:** no send has ever been made by this system.

### S4-T14 — Gmail OAuth and inbound
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T05
- **Completion criteria:**
  - [ ] A user authorises Gmail; mail is pulled into events.
- **Evidence required:** live run.
- **Current evidence:** connector, routes and `tests/live/test_gmail_live.py` exist; E1 lists Gmail as outside closure.
- **Verification:** the live test.
- **Notes:** none.

### S4-T15 — AgentMail
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T05
- **Completion criteria:**
  - [ ] An AgentMail inbox receives and sends through Nexoro with the same guards.
- **Evidence required:** live run.
- **Current evidence:** connector, PostgreSQL tests and a live test file exist; no recorded run.
- **Verification:** the live test.
- **Notes:** none.

### S4-T16 — Agent-facing browser connector
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15, S3-T11
- **Completion criteria:**
  - [ ] An agent with the browser skill performs a permitted browse task through the tool path.
- **Evidence required:** live run.
- **Current evidence:** `app/connectors/browser.py` and tests exist.
- **Verification:** same as S3-T17.
- **Notes:** none.

### S4-T17 — Computer-use connector
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [ ] The model receives screen images and Nexoro validates and performs mouse and keyboard actions.
- **Evidence required:** live run.
- **Current evidence:** `app/connectors/computer.py` and `tests/test_computer_environment.py` exist.
- **Verification:** live computer-use task.
- **Notes:** depends on S7-T01.

### S4-T18 — Integration permission management
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T01
- **Completion criteria:**
  - [ ] Grants, expiry, rotation and revocation are enforced; a revoked connection stops working at once.
- **Evidence required:** PostgreSQL tests plus a live check.
- **Current evidence:** routes (`revoke`, `rotate`, `expire`, `grants`) and tests exist.
- **Verification:** revoke the Agent Identity connection and confirm the next call is refused.
- **Notes:** none.

### S4-T19 — Phone identity
- **Status:** NOT STARTED
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] An agent has a provider number; inbound and outbound calls or texts pass the same guards.
- **Evidence required:** live run.
- **Current evidence:** none.
- **Verification:** live call or text.
- **Notes:** provider not chosen (open question in the vision document).

### S4-T20 — Social integrations
- **Status:** NOT STARTED
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] One officially supported platform is connected through delegated access with audit.
- **Evidence required:** live run.
- **Current evidence:** none.
- **Verification:** one post or message.
- **Notes:** provider not chosen.

### S4-T21 — Automatic inbound sync and planner pass
- **Status:** NOT STARTED
- **Dependencies:** S4-T06
- **Completion criteria:**
  - [ ] New mail is pulled and planned on a schedule without a manual sync call.
  - [ ] The schedule never runs two syncs at once.
- **Evidence required:** local PostgreSQL run.
- **Current evidence:** sync is a manual owner route.
- **Verification:** send one email and observe a pending task with no action.
- **Notes:** needed for the email workflow to work unattended.

---

# STAGE 5 — Master Studio

### S5-T01 — Studio access and shell
- **Status:** IN PROGRESS
- **Dependencies:** S1-T04
- **Completion criteria:**
  - [ ] Only Nexoro staff reach Studio; clients are refused server-side.
- **Evidence required:** HTTP test plus browser check.
- **Current evidence:** one `/studio` page and `/admin/me` route exist; admin routes are only `me`.
- **Verification:** staff and client tokens.
- **Notes:** none.

### S5-T02 — Client (tenant) creation
- **Status:** NOT STARTED
- **Dependencies:** S5-T01
- **Completion criteria:**
  - [ ] Staff create a tenant with its owner, status and limits from Studio.
- **Evidence required:** end-to-end run.
- **Current evidence:** tenants are seeded by scripts only.
- **Verification:** create a client and log in as its owner.
- **Notes:** none.

### S5-T03 — Workspace provisioning
- **Status:** NOT STARTED
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [ ] A new client gets a default workspace with a Lead Agent.
- **Evidence required:** end-to-end run.
- **Current evidence:** the dev seed does this for one tenant.
- **Verification:** provision a fresh client.
- **Notes:** none.

### S5-T04 — Agent and team provisioning
- **Status:** IN PROGRESS
- **Dependencies:** S5-T03, S1-T08
- **Completion criteria:**
  - [ ] Staff add specialists and set the Lead relationship from Studio.
- **Evidence required:** end-to-end run.
- **Current evidence:** agent APIs exist; no Studio screens.
- **Verification:** add a specialist.
- **Notes:** none.

### S5-T05 — Specialist configuration and versions
- **Status:** IN PROGRESS
- **Dependencies:** S5-T04
- **Completion criteria:**
  - [ ] Instructions, tier and limits are edited and published as a new version.
- **Evidence required:** UI run.
- **Current evidence:** `PATCH` and `publish` routes exist.
- **Verification:** publish and run a task on it.
- **Notes:** none.

### S5-T06 — Skill assignment
- **Status:** IN PROGRESS
- **Dependencies:** S5-T04, S1-T09
- **Completion criteria:**
  - [ ] Skills are assigned and removed from Studio.
- **Evidence required:** UI run.
- **Current evidence:** API and a skills panel in the client app exist.
- **Verification:** assign a skill and see the tool appear.
- **Notes:** none.

### S5-T07 — Integration configuration
- **Status:** IN PROGRESS
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] Staff create connections and mailbox channels for a client from Studio.
- **Evidence required:** UI run.
- **Current evidence:** connection and channel APIs exist; mailbox setup so far used scripts.
- **Verification:** provision a mailbox from the UI.
- **Notes:** none.

### S5-T08 — Permission configuration
- **Status:** IN PROGRESS
- **Dependencies:** S5-T04
- **Completion criteria:**
  - [ ] Channel assignments, grants and approval requirements are set from Studio.
- **Evidence required:** UI run.
- **Current evidence:** assignment and grant APIs exist.
- **Verification:** change a grant and see a call refused.
- **Notes:** none.

### S5-T09 — Entitlements
- **Status:** NOT STARTED
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [ ] Features and limits per client are set and enforced by the API.
- **Evidence required:** end-to-end run.
- **Current evidence:** none.
- **Verification:** disable a feature and see it refused.
- **Notes:** needed by S8-T03.

### S5-T10 — Agent and task monitoring
- **Status:** IN PROGRESS
- **Dependencies:** S5-T01
- **Completion criteria:**
  - [ ] Staff see agents, queues, task traces, errors and usage across a client.
- **Evidence required:** UI run.
- **Current evidence:** monitoring summary, task trace and diagnostics routes exist; no Studio view.
- **Verification:** inspect a failed task from Studio.
- **Notes:** none.

### S5-T11 — Emergency controls
- **Status:** NOT STARTED
- **Dependencies:** S5-T10
- **Completion criteria:**
  - [ ] Staff stop one agent, one tenant or all execution; running work halts and new claims are refused.
- **Evidence required:** end-to-end run.
- **Current evidence:** per-task cancel only.
- **Verification:** stop a tenant mid-task.
- **Notes:** none.

---

# STAGE 6 — Client Application

### S6-T01 — Client authentication
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T03
- **Completion criteria:**
  - [ ] A client logs in, sees only its tenant, and is logged out on expiry.
- **Evidence required:** browser run.
- **Current evidence:** `/login` and session code exist; dev issuer only.
- **Verification:** browser run with a real user.
- **Notes:** none.

### S6-T02 — Dashboard
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S6-T01
- **Completion criteria:**
  - [ ] Shows workforce status, active and recent tasks, notifications.
- **Evidence required:** browser run.
- **Current evidence:** a tenant home page exists; content not verified.
- **Verification:** browser run.
- **Notes:** none.

### S6-T03 — Lead Agent chat
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T13, S3-T08
- **Completion criteria:**
  - [ ] A customer message reaches the Lead and the delegated result appears with live progress.
- **Evidence required:** browser run with a real model.
- **Current evidence:** chat page, turn-progress component and turns route exist.
- **Verification:** browser run.
- **Notes:** none.

### S6-T04 — Team view
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S6-T01
- **Completion criteria:**
  - [ ] Shows the Lead and specialists with status.
- **Evidence required:** browser run.
- **Current evidence:** team page and component exist.
- **Verification:** browser run.
- **Notes:** none.

### S6-T05 — Agent detail pages
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S6-T04
- **Completion criteria:**
  - [ ] Shows profile, skills, identity and recent work.
- **Evidence required:** browser run.
- **Current evidence:** agent page, profile, skills panel and identity component exist.
- **Verification:** browser run.
- **Notes:** none.

### S6-T06 — Task tracking
- **Status:** IN PROGRESS
- **Dependencies:** S6-T02
- **Completion criteria:**
  - [ ] Lists tasks with status; a detail view shows steps and trace.
- **Evidence required:** browser run.
- **Current evidence:** only turn progress inside chat.
- **Verification:** browser run.
- **Notes:** none.

### S6-T07 — Approval inbox
- **Status:** NOT STARTED
- **Dependencies:** S3-T12
- **Completion criteria:**
  - [ ] Pending approvals are listed and approved, rejected or changed with the exact payload shown.
- **Evidence required:** browser run.
- **Current evidence:** API exists; no UI.
- **Verification:** approve one real action.
- **Notes:** none.

### S6-T08 — Results and history
- **Status:** NOT STARTED
- **Dependencies:** S6-T06
- **Completion criteria:**
  - [ ] Completed work, outputs and a searchable history are available.
- **Evidence required:** browser run.
- **Current evidence:** API for results exists; no UI.
- **Verification:** browser run.
- **Notes:** none.

### S6-T09 — Usage display
- **Status:** NOT STARTED
- **Dependencies:** S2-T08
- **Completion criteria:**
  - [ ] Usage and spend are shown for the tenant.
- **Evidence required:** browser run.
- **Current evidence:** API only.
- **Verification:** browser run.
- **Notes:** none.

### S6-T10 — Integration settings
- **Status:** IN PROGRESS
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] A client connects, reauthorises or disconnects permitted integrations.
- **Evidence required:** browser run.
- **Current evidence:** an external-identity component shows an agent's identity; no connect flow.
- **Verification:** browser run.
- **Notes:** none.

### S6-T11 — File uploads and attachments
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S1-T12
- **Completion criteria:**
  - [ ] A file attached in chat reaches the agent and is listed in the conversation.
- **Evidence required:** browser run.
- **Current evidence:** attachments component and files API exist.
- **Verification:** browser run with a real file.
- **Notes:** none.

### S6-T12 — Generated artifact access
- **Status:** IN PROGRESS
- **Dependencies:** S6-T11
- **Completion criteria:**
  - [ ] Files an agent produces can be opened or downloaded by the right tenant only.
- **Evidence required:** browser run.
- **Current evidence:** file content route exists; no verified UI.
- **Verification:** browser run.
- **Notes:** none.

### S6-T13 — Email draft review screen
- **Status:** NOT STARTED
- **Dependencies:** S4-T12, S4-T13
- **Completion criteria:**
  - [ ] A customer sees the inbound email and the draft, and approves or rejects it.
- **Evidence required:** browser run.
- **Current evidence:** reply routes exist; no UI.
- **Verification:** browser run.
- **Notes:** the customer-facing end of the email workflow.

---

# STAGE 7 — Agent Desktop Visibility & Human Takeover

### S7-T01 — Per-agent isolated desktop environment
- **Status:** IN PROGRESS
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [ ] Each agent gets its own graphical desktop bound to it alone, with ownership, health check, reset and shutdown; two agents never share one.
- **Evidence required:** live run with two agents.
- **Current evidence:** the E2B template is a headless browser sandbox bound to a task (E4); no graphical desktop or per-agent binding.
- **Verification:** two concurrent agent desktops.
- **Notes:** the largest open item in the product vision.

### S7-T02 — Browser interaction inside the sandbox
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [ ] Navigation, click, type and back run under the allow-list policy with refusals for disallowed actions.
- **Evidence required:** live provider run.
- **Current evidence:** Corrected 2026-11-29. In the 2026-11-24 07:05 live run the interaction, redirects-and-links and ip-literals stages passed (E9); the earlier 2026-11-23 failures were from the pre-fix run. Held at IMPLEMENTED — UNVERIFIED only because `app/connectors/browser.py` and the backend were edited after that run.
- **Verification:** `tests/live/test_e2b_browser_live.py`.
- **Notes:** sandbox-level; agent-driven use is S3-T17.

### S7-T03 — Live screen streaming
- **Status:** NOT STARTED
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [ ] An authorised user sees the agent's screen live; another tenant cannot.
- **Evidence required:** live run.
- **Current evidence:** none; technology not chosen.
- **Verification:** two tenants.
- **Notes:** none.

### S7-T04 — Observation (screen capture for the model)
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [ ] The model receives screenshots after each action.
- **Evidence required:** live run.
- **Current evidence:** `computer.py` references screenshots; no recorded run.
- **Verification:** live computer-use task.
- **Notes:** none.

### S7-T05 — Evidence capture
- **Status:** NOT STARTED
- **Dependencies:** S7-T04
- **Completion criteria:**
  - [ ] Screenshots and action logs are stored per task for later review.
- **Evidence required:** run plus stored artefacts.
- **Current evidence:** none.
- **Verification:** open a past task's evidence.
- **Notes:** none.

### S7-T06 — Human takeover
- **Status:** NOT STARTED
- **Dependencies:** S7-T03
- **Completion criteria:**
  - [ ] An authorised human takes control and hands it back explicitly; the agent cannot act meanwhile.
- **Evidence required:** live run.
- **Current evidence:** none.
- **Verification:** takeover mid-task.
- **Notes:** none.

### S7-T07 — Pause and resume
- **Status:** NOT STARTED
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [ ] A session pauses and resumes without losing state.
- **Evidence required:** live run.
- **Current evidence:** none.
- **Verification:** pause mid-task.
- **Notes:** none.

### S7-T08 — Execution controls
- **Status:** NOT STARTED
- **Dependencies:** S7-T07
- **Completion criteria:**
  - [ ] Stop, time limit and emergency stop apply to a session and are enforced server-side.
- **Evidence required:** live run.
- **Current evidence:** none beyond per-task cancel.
- **Verification:** stop a running session.
- **Notes:** none.

### S7-T09 — Human-versus-agent action attribution
- **Status:** NOT STARTED
- **Dependencies:** S7-T06
- **Completion criteria:**
  - [ ] Every action in a session records who performed it.
- **Evidence required:** audit rows.
- **Current evidence:** none.
- **Verification:** inspect a session with a takeover.
- **Notes:** none.

---

# STAGE 8 — Commercial Readiness & Product Integration

### S8-T01 — Plans and subscriptions model
- **Status:** NOT STARTED
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [ ] Plans and a tenant's subscription state are stored and drive status.
- **Evidence required:** end-to-end run.
- **Current evidence:** none.
- **Verification:** change a plan.
- **Notes:** none.

### S8-T02 — Billing and payments
- **Status:** NOT STARTED
- **Dependencies:** S8-T01
- **Completion criteria:**
  - [ ] A payment provider charges a subscription and updates state through verified webhooks.
- **Evidence required:** provider test mode run.
- **Current evidence:** none.
- **Verification:** test-mode charge.
- **Notes:** provider not chosen.

### S8-T03 — Entitlement enforcement
- **Status:** NOT STARTED
- **Dependencies:** S5-T09, S8-T01
- **Completion criteria:**
  - [ ] Limits and features follow the plan and are enforced by the API and workers.
- **Evidence required:** end-to-end run.
- **Current evidence:** none.
- **Verification:** exceed a limit.
- **Notes:** none.

### S8-T04 — Hosted deployment
- **Status:** IN PROGRESS
- **Dependencies:** S1-T06
- **Completion criteria:**
  - [ ] API, worker and frontend run hosted with managed secrets; a smoke workflow passes.
- **Evidence required:** hosted run.
- **Current evidence:** a staging smoke tool and staging workflow test exist; no recorded hosted run.
- **Verification:** hosted smoke run.
- **Notes:** do this only when it blocks a product milestone.

### S8-T05 — Production monitoring and alerting
- **Status:** NOT STARTED
- **Dependencies:** S8-T04
- **Completion criteria:**
  - [ ] Failures, queue depth and worker health raise alerts.
- **Evidence required:** a triggered alert.
- **Current evidence:** none.
- **Verification:** force a failure.
- **Notes:** none.

### S8-T06 — Security hardening
- **Status:** IN PROGRESS
- **Dependencies:** S1-T07
- **Completion criteria:**
  - [ ] Hardening items and accepted uncertainties are closed; secret scanning passes; no key reaches client code.
- **Evidence required:** review and scan results.
- **Current evidence:** E1: SCRAM enforcement, DDL-hook gate, secret-scan fixes, accepted uncertainties listed. No independent human review.
- **Verification:** the closure list.
- **Notes:** none.

### S8-T07 — Customer onboarding
- **Status:** NOT STARTED
- **Dependencies:** S5-T03, S6-T01
- **Completion criteria:**
  - [ ] A new client goes from invite to a first completed task without staff running scripts.
- **Evidence required:** end-to-end run.
- **Current evidence:** none.
- **Verification:** onboard a test client.
- **Notes:** none.

### S8-T08 — Product reliability: backup, recovery and load
- **Status:** NOT STARTED
- **Dependencies:** S8-T04
- **Completion criteria:**
  - [ ] Automated backups restore successfully; the worker pool handles concurrent tenants.
- **Evidence required:** restore and load runs.
- **Current evidence:** one manual backup and restore (2026-11-29, local) only.
- **Verification:** restore drill.
- **Notes:** none.

### S8-T09 — Complete customer workflows end to end
- **Status:** NOT STARTED
- **Dependencies:** S4-T13, S6-T03, S6-T07, S6-T13, S3-T17
- **Completion criteria:**
  - [ ] A customer's goal in chat is delegated, performed (including an email or browser step), approved and shown in history.
  - [ ] An inbound email becomes an approved sent reply.
- **Evidence required:** real-model run in a hosted environment.
- **Current evidence:** none.
- **Verification:** both workflows run with a test customer.
- **Notes:** none.

---

## Future update rules

When asked to update Nexoro's progress:

1. Read `docs/PROJECT_STAGES.md` first.
2. Preserve existing task IDs.
3. Identify the relevant tasks.
4. Use the new implementation and verification evidence.
5. Update only statuses supported by evidence.
6. Add new tasks only when genuinely necessary.
7. Assign new IDs sequentially within the stage.
8. Update dependencies.
9. Record status changes and their evidence.
10. Update NEXT ACTION after a milestone completes.
11. Add a dated history entry.
12. Never erase historical entries.
13. Never claim a test passed unless its result was observed or reliably recorded.
14. Never confuse collected tests with passing tests.
15. Never mark code existence as proof of a working product.
16. Never turn optional improvements into mandatory blockers.
17. Never recommend side quests when an essential product task remains incomplete.

---

## Progress history (newest first)

### 2026-11-29 — Correction of the previous correction (live evidence re-read)

- **Affected tasks:** S3-T15, S3-T16, S3-T18, S7-T02 (evidence rewritten, statuses unchanged); NEXT ACTION; Open decisions (D4 added).
- **Completed work:** approved H1–H4 task. Reading the code showed all four are already implemented (independent `stage()` groups, a 14-check manifest with NOT_TESTED, `await_provider_kill`, cookie fixtures) and 259 offline harness tests pass (E10), so no source change was made. Reading the event logs showed that the two 2026-11-24 "results" files I cited in the entry below (12:28 and 13:18, incl. the cookie-isolation FAIL) are written by the offline tests, not live runs. A real, complete two-sandbox run exists in the 2026-11-24 07:05 UTC event log.
- **Evidence:** E9 (rewritten), E10 (new).
- **Status changes:** none. S3-T15 and S7-T02 stay IMPLEMENTED — UNVERIFIED, now for one reason only: the backend, service and browser connector were edited after the last live run.
- **Decisions:** the next action is one confirmation run (Option B), not harness work. The entry below stated that H1–H4 were unimplemented and that the 2026-11-24 runs failed; both statements were wrong and are superseded here.
- **Blockers:** D2 (provision limit).
- **Evidence gaps:** that run's results JSON is lost; only its event log remains.

### 2026-11-29 — Evidence correction after the S3-T17 preflight

- **Affected tasks:** S3-T15 and S7-T02 (VERIFIED → IMPLEMENTED — UNVERIFIED); S3-T16, S3-T17 (evidence and notes); NEXT ACTION; new Open decisions section.
- **Completed work:** read-only inspection of `tests/live/test_e2b_worker_live.py`, the ledger and the raw live result files in the temp folder. Recorded them as E9 and marked E4 as superseded where it disagrees.
- **Evidence:** raw files show 4 FAIL rows on 2026-11-23, incomplete runs with a cookie-isolation FAIL on 2026-11-24, and a clean 11-of-11 worker-stack run on 2026-11-24 13:44 that predates edits to `e2b_backend.py` and `service.py`. The ledger is at 9 of 9 attempts.
- **Status changes:** S3-T15 VERIFIED → IMPLEMENTED — UNVERIFIED; S7-T02 VERIFIED → IMPLEMENTED — UNVERIFIED. Reason: my earlier statuses rested on the plan document's summary; the raw results do not support them. Verified count 36 → 34 (Stage 3: 14, Stage 7: 0).
- **Decisions:** the next action changes from S3-T17 to S3-T15, because S3-T17 depends on a reliable backend. The skipped `test_a_lapsed_approval_of_a_conversation_task_notifies_too` is a notification test, not approval enforcement, so S3-T12 stays VERIFIED.
- **Blockers:** D2 (provision limit) and D1 (hosted migrations); see Open decisions.
- **Evidence gaps:** the result files are outside the repository; the plan's claim that redirects and disallowed links were refused conflicts with the FAIL rows.

### 2026-11-29 — Stage 3 verification pass (offline and local PostgreSQL)

- **Affected tasks:** S3-T01, S3-T04, S3-T05, S3-T06, S3-T07, S3-T11, S3-T12, S3-T13, S3-T14 (to VERIFIED); S3-T16, S3-T17, S3-T18 (notes); NEXT ACTION.
- **Completed work:** ran the Stage 3 test groups that had no recorded pass and recorded the observed results (evidence E8-A..D below). Found and fixed one regression of my own: `api/client/tasks.py` built its own `ToolExecutor`, which `tests/test_sandbox_boundary.py` forbids; it now reuses `get_tool_executor` from `api/client/connectors.py`.
- **Evidence:** E8-A 322 passed, 1 skipped (`test_tasks`, `test_dispatcher`, `test_lease_heartbeat`, `test_crash_recovery`, `test_worker_runtime`, `test_approvals*`, `test_delegation`, `test_delegated_tools`, `test_escalation`, `test_conversation_lease_expiry`; the skip is "no helper builds a conversation task waiting on an approval"). E8-B 85 passed in 661 s on a throwaway PostgreSQL (`test_pg_lease_expiry`, `test_pg_worker_reliability` including a real process kill, `test_pg_process`, `test_pg_delegation`, `test_pg_nim_mocked`, `test_pg_integration`, `test_pg_conversations`). E8-C 217 passed and 1 failed (`test_sandbox_boundary`), then passed after the fix (112 passed in the rerun of `test_sandbox_boundary`, `test_draft_planner_http`, `test_tasks`, `test_route_coverage`); mypy clean on the changed file. E8-D `test_pg_staging_workflow` 3 passed.
- **Status changes:** S3-T01, T04, T05, T06, T07, T11, T12, T13, T14: IMPLEMENTED — UNVERIFIED → VERIFIED (local PostgreSQL and offline tests only; in-process sandbox, scripted models).
- **Decisions:** no new runtime. Existing PostgreSQL leases, dispatcher and workers already satisfy the reliability criteria with evidence, so Temporal, DBOS, Celery, Redis, LangGraph and Pydantic AI were not adopted (see report). Playwright is already used inside the sandbox driver. E2B stays pinned at 2.64.0.
- **Blockers:** S3-T16, S3-T17, S3-T18 need paid E2B (and NIM for T17). A conversation task waiting on an approval has no helper for the lease-expiry test (skipped).
- **Evidence gaps:** the full suite was not run; these results do not prove live E2B or real-model behaviour.

### 2026-11-29 — Initial roadmap baseline

- **Affected tasks:** all (initial creation, 105 tasks).
- **Completed work:** eight stages established; repository inspected read-only; historical evidence E1–E7 mapped to tasks; next action selected.
- **Evidence:** repository state at HEAD `9a612e6` with ~109 uncommitted files; git history; `docs/DECISIONS.md`; `docs/NEXORO_E2B_FINAL_VALIDATION_PLAN.md`; commit `9a612e6`; this project's 2026-11-29 email-workflow sessions; `pytest --collect-only` (5,600 collected, not run).
- **Status changes:** none (first entry).
- **Decisions:** only the email-draft path and the delegation path count as VERIFIED among product workflows; areas without a recorded pass (memory, knowledge, files, budgets, usage, leases, approvals, most of the client app) start at IMPLEMENTED — UNVERIFIED rather than being assumed working. Hosted deployment is deliberately not prioritised.
- **Blockers:** no real-model email draft; no agent-driven browser task; the Stage 2.2 work is uncommitted; hosted databases lack `dl1_0001`.
- **Evidence gaps:** full test suite not run for this tracker; the E2B live results file is not in the repository; Supabase live login not recorded.
