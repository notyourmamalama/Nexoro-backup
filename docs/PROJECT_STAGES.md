# NEXORO — Master Project Stages & Progress Tracker

Single central progress record. Last updated: **2026-12-06**. Branch `prototype/investor-preview`, HEAD `b813e4e`
(plus about 246 uncommitted changed or new paths: the Stage 2.2 email-draft work, Stage 5 admin work and Stage 6 changes; nothing from this period is committed).

---

## NEXT ACTION (exactly one)

### Decide the pending approvals below (owner): Stage 6 is complete

- **State:** Stage 6: all 13 tasks S6-T01 to T13 VERIFIED (S6-T07 and T10 on 2026-12-06 with a real Gmail account).
- **Action:** choose which pending approval to take first (the dev-database migrations, or the owner-run S8-T04 Render setup in `docs/S8-T04_DEPLOYMENT_GUIDE.md`); each needs its own approval.
- **Done 2026-12-06:** S6-T07 (one real approved Gmail send) and S6-T10 (live Gmail connect, refused renewal, reconnect, disconnect): `docs/evidence/S6-T07-T10-live-run.md`.
- **Pending approvals:** apply `dl2_0001`, `ck1_0001`, `ph1_0001` and `rr1_0001` to the dev database. The S4-T19a packet authorizes no live action. Done: commits (the work is committed through `7cc8a2e`), the push to the backup remote (2026-12-07), the S4-T11 browser check, and the five S8-T04 hosting decisions (2026-12-07).
- **Not proven:** notifications from a real failing or pausing agent (S6-T02); callback logging in any hosting or proxy layer (S6-T10); cost calculation (no price list); live-model attachment use (S6-T11).
- **Also open:** S1-T15, D1, D2, D5. (D6 resolved 2026-12-07.)

**Current development focus:** completing the existing customer application. Parked: S4-T19a/b (paused indefinitely by the owner, 2026-12-05).

## Open decisions

| # | Decision | Needed from | Affects | Blocks now? |
|---|---|---|---|---|
| D1 | **Hosted database migration gap.** `fl1_0001` and `dl1_0001` exist only on the local dev database. `docs/DECISIONS.md` (2026-11-22) records the migration SQL as not applied to any live database; no later hosted application is recorded. When and where to apply it. 2026-12-06: the chain through `rw1_0001` is applied to hosted STAGING (S1-T06, `docs/evidence/S1-T06.md`); the dev database and S8-T04 remain. | Owner | S1-T06, S8-T04 | No |
| D2 | **E2B provision limit.** The owner raised `MAX_PROVISIONS` from 18 to 19 on 2026-12-31 for one S7-T03 live run (15 to 18 on 2026-12-30 for S7-T01); that run was made the same day; the local ledger has 19 attempts, so NO provision remains. Any further live E2B run needs a new owner decision to raise the limit. | Owner | any new live E2B work | No |
| D3 | **Leftover files.** Nine untracked files (SQL-editor captures and `migrate.py.recovery-copy`) are in `backend/`; none is used by code or tests. Commit, move to `docs/evidence`, or delete. | Owner | none | No |
| D4 | **Live evidence is not protected.** The offline tests write their results and event logs to the same temp-folder names as live runs (about 287 event files on 2026-11-24 alone). The real run's results JSON was overwritten that way. Offline runs should write under a pytest temp directory, and a live run's results should be copied into `docs/evidence`. | Owner | S3-T15 confirmation | No |
| D5 | **Model differentiation (product/configuration decision, not a runtime defect).** All three tier aliases (`nano`, `worker`, `boss`) currently resolve to `nvidia/nemotron-3.5-lightning-30b-a3b` in live runs (the dev stack uses `dev-scripted`). Nexoro routes by tier and enforces the permission boundaries; the tiers do not use different underlying models. Decide later: keep one model for all tiers initially, or configure distinct models and define the intended capability, cost, latency and escalation relationship. Nothing is configured now. A separate entry here is enough; no new Stage 2 task is needed. | Owner | S2-T03, S2-T09 (interpretation only) | No |
| D6 | **Maintenance: stale migration-order test.** RESOLVED 2026-12-07 (commit `05f8137`): `tests/test_usage_budgets_repo.py::test_the_revision_follows_the_current_head_and_is_the_new_head` no longer pins list positions; it checks that `bg1_0001` directly follows `cv1_0001` and that the head is the last revision. It was never a Stage 2 budget or runtime defect. | Maintenance | none | No |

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
| 1 | Platform Foundation | 15 | 15 | Verified at local and throwaway-PostgreSQL scope, and the chain through `rw1_0001` applied to and catalog-checked on the hosted staging database (2026-12-06): tenant context and RLS, auth, RBAC, agents, skills, memory, knowledge, files, conversations, route coverage and database role enforcement for writes (`rw1_0001`); sign-in checked with real Supabase accounts against a local database. Nothing is applied to the dev database or the TEST project beyond what earlier stages recorded; a `nexoro_app` login and the signed-context smoke test passed on staging, but no tenant data or viewer-write refusal has been exercised there |
| 2 | Model Intelligence & Cost Management | 10 | 10 | Complete: gateway, NIM, tiers, escalation, budgets, usage accounting and reporting verified (one model serves all three tiers, D5) |
| 3 | Execution & Orchestration | 18 | 18 | Complete: execution, reliability, approvals, the E2B backend, a real-model browser task on real E2B and the seven isolation checks (one live run, S3-T16) verified |
| 4 | Integrations & Agent Identities | 20 | 23 | Email loop verified end to end (unattended intake, a real draft, one human-approved real send) and integration permissions proven at the real execution boundary, including a live revocation check; a real model used a real desktop with the owner's approval (S4-T17, one live run, not on staging) |
| 5 | Master Studio | 11 | 11 | Staff gate (S5-T01), client creation (S5-T02), the default Lead Agent of a new client (S5-T03), adding specialists under the Lead (S5-T04), publishing a new agent version with its token limit (S5-T05), assigning and removing skills (S5-T06), connections and mailboxes for a client (S5-T07), agent access to mailboxes and connections (S5-T08), per-client features and limits (S5-T09) agent and task monitoring (S5-T10) and emergency stop of all execution, one client or one agent (S5-T11) verified at local and throwaway-stack scope |
| 6 | Client Application | 13 | 13 | Sign-in and tenant separation verified with two real accounts on a local app; other screens verified at local scope. Approving a real action (S6-T07) and live Gmail connect, reauthorise and disconnect (S6-T10) verified on 2026-12-06 with a throwaway account; some checks remain offline-only (see S6-T10) |
| 7 | Agent Desktop Visibility & Human Takeover | 9 | 9 | Browser sandbox (S7-T02) and one isolated desktop per agent (S7-T01, live with two agents); owners and members can watch a working desktop (S7-T03, live on one machine, off on staging); people can pause an agent, and an owner can use its computer and give it back, with every action recorded (S7-T06, S7-T07, S7-T09, live on one machine, not on staging); the model gets a new picture after each action (S7-T04, one live run, not on staging); Stop, a 25-minute limit and the emergency stop delete a working desktop within about 10 seconds (S7-T08, live on three machines, not on staging); a finished task shows what the agent did, with pictures of key moments kept 14 days (S7-T05, live on one machine, off by default, not on staging) |
| 8 | Commercial Readiness & Product Integration | 6 | 10 | Plans and contracts (S8-T01), hosted deployment (S8-T04), alerts (S8-T05), customer onboarding (S8-T07, built-in email sender only), recovery and load (S8-T08) and the customer workflows (S8-T09) verified on staging; S8-T02 is not needed and the other three are not complete |
| 9 | Complete Interface | 5 | 7 | Page check, chats, company knowledge, notes and the client list verified, partly at local scope; the front page waits for the lawyer's texts, the first steps for a new person |
| 10 | Core Functions | 3 | 10 | Workspace name, members and my account verified; notifications are partly built (the email is missing); the rest is not started |
<!-- STAGE-TABLE-END -->

**Verified task count: 110 out of 126; one more (S8-T02) is not needed, so 15 are left: 6 of stages 1 to 8 and 9 of stages 9 and 10, added on 2027-01-01** (87 re-counted from every task's status on 2026-12-06, plus S8-T04 and S8-T07 on 2026-12-25 and S8-T09, S8-T05 and S8-T08 on 2026-12-26 and S7-T01 on 2026-12-30 and S7-T03, S7-T06, S7-T07, S7-T09 and S4-T17 on 2026-12-31 and S7-T04, S7-T08 and S7-T05 on 2027-01-01 and S8-T01, S9-T02, S9-T04 to S9-T07, S10-T01, S10-T02 and S10-T03 on 2027-01-02: 15 + 10 + 18 + 20 + 11 + 13 + 9 + 6 + 5 + 3; S8-T10 was added on 2026-12-26) (a task-count measure only; S4-T14 and S4-T15 are counted at local-mock scope, not live).

---

## Status definitions and evidence rules

| Status | Meaning |
|---|---|
| NOT STARTED | No meaningful implementation evidence exists. |
| NOT NEEDED | The owner decided that the product does not need it. It stays in the total and is not work left. |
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
| E11 | 2026-11-29 | `docs/evidence/e2b-s3t17-stepA-20261129-191706/` (`nexoro-worker-live-38c8aad21022.json`, `pytest-output.txt`), read 2026-11-29 | **Live, current code:** S3-T17 Step A. `1 passed in 37.87s`, 12 of 12 checks PASS, one real E2B sandbox, snapshot marker present, cleanup `confirmed_none_running`, ledger 9 → 10, no model. In-memory repositories. The evidence is uncommitted. |
| E12 | 2026-11-29 | Offline Step B tests, this session (local, in-memory repositories, no provider) | `pytest tests/test_browser_agent_loop.py tests/test_browser_agent_live_offline.py tests/live/test_browser_agent_live.py`: 28 passed, 2 skipped (the two paid live tests). Regression: 588 passed (non-PostgreSQL groups) and 18 passed (PostgreSQL delegation and mocked NIM). Ruff, format, mypy clean. No E2B, no paid model. |
| E13 | 2026-11-29 | `docs/evidence/b1-nim-inprocess-20261129-195957/` (`nexoro-agent-live-in-process-b1c923a30466.json`, `pytest-output.txt`, `started.txt`), read 2026-11-29 | **Live, paid NIM only:** S3-T17 gate B1. 1 failed (check 7: answer was the page title, not the heading), 9 of 10 checks PASS, 3 model calls, 3398/459 tokens, in-process pages, no E2B (ledger still 10, no lock). Evidence is uncommitted. |
| E14 | 2026-11-29 | `docs/evidence/b1-rerun-nim-inprocess-20261129-200450/` (`nexoro-agent-live-in-process-5055d7997c51.json`, `pytest-output.txt`, `started.txt`), read 2026-11-29 | **Live, paid NIM only:** S3-T17 gate B1 rerun with the corrected goal. `1 passed in 15.92s`, 10 of 10 checks PASS, 3 model calls, 3431/549 tokens, answer `NEXORO-SYNTHETIC-SECOND-OK`, in-process pages, no E2B (ledger 10, no lock). Evidence is uncommitted. |
| E15 | 2026-11-29 | Offline B2 preparation, this session | `pytest tests/test_browser_agent_loop.py tests/test_browser_agent_live_offline.py tests/live/test_browser_agent_live.py tests/test_e2b_worker_stack.py`: 58 passed, 2 skipped (the paid tests; the B2 test skips with the live gate closed); Ruff, format, mypy clean. Includes the E2B harness over the fake provider SDK: success, model failure, ledger without room, and Ctrl+C mid-loop. No E2B, no NIM. |
| E16 | 2026-11-29 | Offline review and tightening, this session | Corrected B1 evidence re-read (E14); `pytest tests/test_browser_agent_loop.py tests/test_browser_agent_live_offline.py tests/live/test_browser_agent_live.py tests/test_e2b_worker_stack.py`: 64 passed, 2 skipped (the paid tests). New: exact-equality check parametrized over six replies (exact, trimmed, inside a sentence, with a full stop, lower case, the title); richer evidence asserted for both variants. Ruff, format, mypy clean (465 files). No NIM, no E2B. |
| E17 | 2026-11-29 | `docs/evidence/b2-nim-e2b-20261129-205934/` (`nexoro-agent-live-e2b-a2d78cb296e3.json`, `pytest-output.txt` (UTF-8), read 2026-11-29) | **Live, paid NIM and one E2B sandbox:** S3-T17 gate B2. `1 passed in 36.02s`, 14 of 14 checks PASS, 3 model calls, 4172/557 tokens, answer exactly `NEXORO-SYNTHETIC-SECOND-OK`, sandbox `i7fbmkrq1jy22sktsfffv`, cleanup `confirmed_none_running`, ledger 11 of 11, no lock. In-memory repositories. The sibling folder `docs/evidence/b2-nim-e2b-20261129-204338/` is NOT B2 evidence: it is an attempt that skipped itself (the E2B key had been cleared) and holds a mistaken copy of the Step A evidence file; it is kept unchanged. Evidence is uncommitted. |
| E18 | 2026-11-29 | Stage 2 Phase A, this session (each file run individually, throwaway PostgreSQL where marked) | `test_model_tiers.py` 16, `test_model_gateway.py` 7, `test_escalation.py` 17, `test_budget_reservations.py` 43, `test_cost_budget.py` 9, `test_usage.py` 19, `test_usage_budgets_repo.py` 30 passed + 1 failed (stale migration-order pin, D6), `test_pg_budgets.py` 21, `test_pg_platform_counters.py` 25, `test_pg_cost.py` 1, `test_draft_planner.py` tier/alias subset 6, `test_worker_runtime.py` configuration subset 13: all passed. New tests: `tests/test_pg_usage_api.py` (1) and one in `tests/test_model_tiers.py`. No paid call, no E2B. |
| E19 | 2026-11-29 | Stage 2 live harness proven offline (fake provider, throwaway PostgreSQL) | `pytest tests/test_stage2_live_offline.py tests/test_pg_usage_api.py tests/live/test_stage2_live.py`: 8 passed, 1 skipped (the paid test). Proven: the exact three-call sequence, two injected nano failures with no provider call, the failure-triggered escalation child, the call ceiling (4th refused), the token cap, a failure stopping the sequence, tenant-budget refusal before the provider, evidence never overwritten, usage rows and API read-back. Ruff, format, mypy clean (468 files). |
| E20 | 2026-11-29 | `docs/evidence/stage2-live-2026-11-29.md` and `.json` and `docs/evidence/stage2-live-run-output-20261129-222930.txt`, read 2026-11-29 | **Live, paid NIM only:** the Stage 2 session. `1 passed in 39.85s`, 13 of 13 checks PASS; 3 provider requests (ceiling 4), 2 injected nano failures without a request, 1,138 tokens (cap 4,000), latencies 2.17 / 2.16 / 2.59 s (provider boundary), usage records, reservations and escalation read from PostgreSQL, usage API read-back and tenant isolation. Disposable cluster removed; no E2B. Evidence is uncommitted. |
| E21 | 2026-11-30 | `docs/evidence/s4-t12-2026-11-30-042033.md` and `.json` (final); intermediate read-backs `…-041814`, `…-041947`; the failed first attempt `s4-t12-2026-11-30.md` and `.json`; guard logs `s4-t12-guard-20261129.jsonl` and `s4-t12-guard-20261130.jsonl`; backup `C:\Nexoro-backups\s4t12-pre-20261129\` | **Live, paid NIM and the mailbox:** the S4-T12 email draft on the local stack. First attempt: the first NVIDIA inference timed out at 91 s (provider_unavailable), guard halted, nothing drafted. Second attempt: 2 NVIDIA calls (1,168/706 and 1,467/274 tokens), one draft POST (201), provider read-back of the draft and one `mail.sent` read, 33 of 33 checks PASS, nothing sent; one mailbox sync of 5 GET requests earlier. The first two intermediate read-backs contain driver bugs (wrong task looked up, usage not summed) and are superseded; the provider reads in them were reused, not repeated. Uncommitted. |
| E22 | 2026-11-30 | `docs/evidence/s4-t12a-2026-11-30-044138.md` and `.json` (corrected evaluation); the first evaluation `s4-t12a-2026-11-30.*`; guard log `s4-t12a-guard-20261130.jsonl` | **Live, no paid model, no mailbox request:** the S4-T12a replay on the scripted dev stack with the guard at 0 reads and 0 draft POSTs. A second task for the same email replayed draft `01a22a7e…`; ledger unchanged; 0 NVIDIA, 0 mailbox, 0 sends; 13 of 13 checks PASS. The first evaluation's one failure was a checker bug, fixed and re-evaluated from the saved run. Uncommitted. |
| E23 | 2026-11-30 | `docs/evidence/s6-t03-live-chat-2026-11-30.md`; guard log `s6-t03-guard-20261130.jsonl` | **Live, paid NIM, real browser pane:** one real customer request through the Lead Agent chat on the local dev stack: live progress, Lead delegates to the Research Agent, consolidated answer, 3 tasks completed, 4 real NVIDIA calls (7,239 in / 2,240 out), conversation and usage persisted, no mailbox request, nothing sent. The answer is flagged 'partly covered (unverified)' because the Lead recorded no plan. Uncommitted. |
| E24 | 2026-11-30 | `docs/evidence/s4-t21-live-2026-11-30.md` (all runs); guard logs `s4-t21-guard-20261130-run2.jsonl` to `-run5.jsonl` | **Live, mailbox reads only:** the unattended email step with a viewer-only service identity. Runs 1 to 3: scheduled pulls worked but the mailbox held no new email (the test email had not reached the provider). Final run: one new inbound email became exactly one `channel_events` row and one pending, agent-less connector task (scope `agentidentity.create_draft`); a second pull created nothing; 12 GETs, 0 POSTs, 0 model calls, 0 drafts; nothing assigned or run; runtime stopped. Uncommitted. |
| E25 | 2026-11-30 | `docs/evidence/s4-t13-live-record-2026-11-30.md`; driver evidence `s4-t13-live-2026-11-30-163134.md` and `.json` (9 of 9 checks PASS; the earlier `...-163106.*` and `s4-t13-live-2026-11-30.*` stopped on driver bookkeeping and sent nothing); guard log `s4-t13-guard-20261130.jsonl` with `.send-claim`, `.send-authorized`, `.state.json`; `s4-t13-phase-e-preparation.md`; pre-run backup `D:\Nexoro-Archive\backups\2026-11-30\nexoro_it_before_s4t13_phase_e.dump` | **Live, real Agent Identity and real NVIDIA NIM on the local stack:** Draft A rejected by the owner (0 sends); Draft B revised with the owner's wording and approved by the owner; the guard's authorization bound to that proposal and digest; exactly one `POST /mail/send`, 202, provider message id `01a22d49-e400-78fd-a070-2bfe7cf660e9`; approval consumed; one succeeded send execution; content hash equals the approved hash; the owner confirmed receipt at the recipient; `can_send` closed afterwards. 4 model calls, 2 provider drafts, 1 send. Not done: provider `mail.sent` read-back. Uncommitted. |
| E26 | 2026-11-30 | `docs/evidence/milestone1-customer-task-history-2026-11-30.md` | **Offline, local stack, browser (no live provider, model or send):** Milestone 1, customer task history, task detail and email review with audit history, on the existing backend. Frontend 61 tests, `tsc`, ESLint, Prettier clean; 6 new backend HTTP tests (history, isolation, approve, reject, content-hash binding, duplicate click); 221 backend regression tests pass; browser run on the real stack's data. Uncommitted. |
| E27 | 2026-12-01 | `docs/evidence/milestone1-revise-route-2026-12-01.md`; guard log `m1-revise-guard-20261201.jsonl` | **Offline and local disposable stack (no provider, model or send):** the production `POST /replies/{id}/revise` 503 fixed (the production factory never passed the platform identity; 16 lines in `production_app.py`, no migration). 2 new PostgreSQL tests through the production app (fail without the fix); 149 related tests pass. Browser run on a NEW throwaway cluster: edit in the UI gave a new proposal and hash (`3f13bf3db1b7` to `f45eb71b278e`), new approval bound to the new digest, old approval rejected, old digest refused (409), rejection final; 0 sends, 0 provider calls. Uncommitted. |
| E28 | 2026-12-01 | `docs/evidence/milestone2-2026-12-01.md`; `backend/tests/test_pg_connection_permissions.py` | **Offline, real PostgreSQL 17 (no provider, model or send):** S4-T18 integration permissions through the real executor (10 tests: revoke, ungrant, agent and tenant isolation, grant on a revoked connection, rotation and failed rotation, a queued task after revocation, two revocation races); S4-T21's ownership and blocked-event recovery safeguards re-confirmed. 113 related tests pass. Live check not performed. Uncommitted. |
| E29 | 2026-12-01 | `docs/evidence/milestone2-2026-12-01.md` (live check section); limiter log `docs/evidence/m2-livecheck-provider-requests-20261201.jsonl` | **Live, one read-only provider request, disposable key and throwaway database:** S4-T18 live check. The owner connected a separate disposable Agent Identity key; exactly one `GET /me` (limiter log: 1 request, allowed); local revoke (credential gone, one `revoked` event); a queued task was denied `connection_unusable` with no further request; the real connection and real dev database were never touched. Uncommitted. |
| E30 | 2026-12-01 | `docs/evidence/milestone3-2026-12-01.md` (sections 5 to 7: delegation, S3-T16, remaining requirements); `backend/tests/test_delegated_browser.py`; `backend/tests/test_pg_delegated_browser.py`; `backend/tests/test_pg_production_browser.py` (section 8: production composition; section 9: sufficiency assessment); `backend/tests/test_agent_tool_selection.py`; `backend/tests/test_pg_agent_tools.py` | **Offline and real PostgreSQL 17 (no model, E2B, provider or send):** S4-T16 tool selection and dispatch across more than one registered tool (9 tests), persistence and tenant isolation of a model-driven task; analysis of what S3-T17 did and did not prove; approval packets for S4-T16, S4-T14 and S4-T15. Uncommitted. |
| E31 | 2026-12-02 | `docs/evidence/milestone3-s4-t14-tier1-mock-2026-12-02.md`; `backend/tests/test_pg_gmail_mock.py` | **Local mock only, real PostgreSQL 17 (no Google call of any kind):** S4-T14 Tier 1, the pull path to one event and one task, duplicate, denial and tenant isolation; 65 tests pass. Not live evidence. Uncommitted. |
| E32 | 2026-12-02 | `docs/evidence/milestone3-s4-t15-mock-2026-12-02.md`; `backend/tests/test_pg_agentmail_mock.py` | **Local mock only, real PostgreSQL 17 (no AgentMail call):** S4-T15 receive and send halves; 50 tests pass. Not live evidence. Uncommitted. |
| E33 | 2026-12-02 | `docs/evidence/s4-t11-owner-reconciliation-2026-12-02.md` | **Offline, real PostgreSQL 17 throwaway clusters (no provider, model or send):** S4-T11 owner reconciliation routes, migration `dl2_0001`, replies-page section. Uncommitted. |
| E34 | 2026-12-03 | `docs/evidence/s3-t16-offline-preparation-2026-12-03.md`; `docs/evidence/e2b-run-11400ae72734-events.jsonl` (preserved copy of the 2026-11-24 event log) | **Offline preparation only (no sandbox):** S3-T16 harness changes and 7 tests; 339 related tests pass. Not verification. Uncommitted. |
| E35 | 2026-12-03 | `docs/evidence/s3-t16-live-20261203-run-aa7f9b15935f/` (passing run); `docs/evidence/s3-t16-live-20261203-run-255dc95ff375/` (failed first run); `docs/evidence/s3-t16-live-approval-packet-2026-12-03.md` | **Live E2B, two runs of two sandboxes each, run by the owner:** S3-T16. Second run: seven of seven items PASS, sandboxes destroyed. No model call. Uncommitted. |
| E36 | 2026-12-04 | `docs/evidence/s4-t20-slack-offline-2026-12-04.md`; `docs/evidence/channel-foundation-offline-2026-12-04.md`; `backend/tests/test_slack.py`, `backend/tests/test_pg_slack.py` | **Offline, mock Slack and real PostgreSQL 17 throwaway clusters (no Slack call):** S4-T20 Slack adapter and the shared channel foundation. Not live evidence. Uncommitted |
| E37 | 2026-12-04 | `docs/evidence/s4-t19-phone-offline-2026-12-04.md`; `backend/tests/test_phone.py`, `backend/tests/test_pg_phone.py` | **Offline, mock Agent Identity and real PostgreSQL 17 throwaway clusters (no provider call, number or phone call):** S4-T19a inbound phone, MOCK-VERIFIED. Not live evidence. Uncommitted |
| E38 | 2026-12-05 | `docs/evidence/s4-t17-vision-offline-2026-12-05.md`; `backend/tests/test_computer_vision.py` | **Offline: scripted model and scripted environment.** A validated screenshot reaches the model as an image through the real runner, executor and sandbox; clicks are bounded by the observed screen; no image bytes are stored. No real model, desktop or isolation boundary. |
| E39 | 2026-12-05 | `docs/evidence/s4-t17-approval-offline-2026-12-05.md`; `backend/tests/test_computer_approval.py` | **Offline: scripted model and screen.** Click and type pause for an owner's approval bound to the exact action and screen hash; changed screen, rejection, expiry, repeats and retries do not execute. No real environment, model or input event. |
| E40 | 2026-12-05 | `docs/evidence/s4-t17-session-offline-2026-12-05.md`; `backend/tests/test_computer_session.py` | **Offline: scripted model and environment.** The environment that showed the screen is kept through the approval pause and runs the approved action; a lost or expired session fails the task and is never replaced. In one process's memory; no real browser or desktop state. |
| E41 | 2026-12-05 | `docs/evidence/s6-customer-app-local-e2e-2026-12-05.md`; `frontend/src/lib/api/approval-view.test.ts` | **Local end-to-end, scripted development model, throwaway database.** Chat to delegation, result, PDF report, history search, and approve/reject from the new inbox (seeded test approvals). Not live; hosted sign-in and agent resume from the inbox not shown. |
| E42 | 2026-12-05 | `docs/evidence/s6-t01-real-sign-in-local-2026-12-05.md` | **Real Supabase sign-in, local database and scripted model.** The owner signed in and used the workspace. Sign-out shown (browser-side only); expiry and tenant separation not shown. |
| E43 | 2026-12-05 | `docs/evidence/S6-T04.md` | **Local browser, scripted model, throwaway database.** Team view with status. |
| E44 | 2026-12-05 | `docs/evidence/S6-T05.md` | **Local browser, scripted model, throwaway database.** Agent detail pages. |
| E45 | 2026-12-05 | `docs/evidence/S6-T11.md` | **Local browser, scripted model.** Chat attachment reaches the agent. |
| E46 | 2026-12-05 | `docs/evidence/S6-T12.md` | **Local browser and HTTP checks, two disposable tenants.** Generated file access. |
| E47 | 2026-12-05 | `docs/evidence/S6-T01.md` | **Local browser, disposable test accounts, stand-in sign-in endpoints.** Expiry logout and tenant isolation; two logout faults fixed. |
| E48 | 2026-12-05 | `docs/evidence/S6-T08.md` | **Local browser, scripted model.** Results, files and history search, with its limit. |
| E49 | 2026-12-05 | `docs/evidence/S6-T02.md` | **Local browser, scripted model, one seeded approval.** Dashboard lists, counts and states. |
| E50 | 2026-12-05 | `docs/evidence/S6-T09.md` | **Local browser, scripted model.** Usage figures match the API; spend unavailable (no price list). |
| E51 | 2026-12-05 | `docs/evidence/S6-T10.md` | **Local browser, fake providers.** Connect, expire, reconnect, disconnect for key-based and OAuth accounts. |
| E52 | 2026-12-05 | `docs/evidence/S6-T07.md` | **Local browser, fixture approvals, fake provider.** Permissions, rejection, approval, expiry and tenant isolation; no action executed. |
| E53 | 2026-12-05 | `docs/evidence/stage6-final-local-pass.md` | **Local production build, scripted model, stand-in sign-in.** Customer workflow, history paging and two-customer check. |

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
- **Status:** VERIFIED (real Supabase sign-in and signing keys, 2026-12-05; local throwaway database; token refusals shown offline and partly live)
- **Dependencies:** S1-T02
- **Completion criteria:**
  - [x] A real Supabase user logs in from the client app and receives a session.
  - [x] The API accepts that token and resolves the user's tenant and role.
  - [x] An expired or foreign token is refused.
- **Evidence required:** live run against the configured Supabase project.
- **Current evidence:** `docs/evidence/S1-T03.md`, 2026-12-06 (reconciliation; no new live call): E42 and S6-T01 Run 2 (2026-12-05) are live sign-ins of real accounts against the staging Supabase project, validated by the API against the project's ES256 keys, with a no-local-account token refused and a forced expiry logging out; 554 offline authentication tests passed (expired, wrong issuer or audience, forged signature, unknown key, forged claims).
- **Verification:** log in through `/login` against Supabase and call `/me` (done as the workspace sign-in in E42 and Run 2; no standalone `/me` call recorded).
- **Notes:** the database was a throwaway local one, roles seeded from user ids; natural expiry not waited for; a foreign-issuer or wrong-key token was refused by offline tests, not tried live. Full suite not run.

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
- **Status:** VERIFIED
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [x] The current chain (through `dl1_0001`) is applied to the hosted test or staging database via the guarded runner.
  - [x] Version row and constraints are verified there.
- **Evidence required:** staging run with the TEST/staging guard.
- **Current evidence:** `docs/evidence/S1-T06.md` (2026-12-06, owner-run on hosted STAGING): bootstrap applied (44 statements) and verified; chain applied through `rw1_0001` (1,439 statements, one transaction); `python -m app.db.catalog_check --env staging` PASS: version row exactly `rw1_0001` and the catalog (including 464 constraints) equals `tests/golden/nexoro_catalog.json`. Addendum: signing key loaded and `smoke_principal --env staging` 9/9 PASS (login as `nexoro_app`, signed-context and denial checks, nothing written). Limits: no viewer-write refusal or tenant data on staging, outputs owner-pasted.
- **Verification:** `python -m app.db.migrate apply` with the confirm-ref guard.
- **Notes:** a deployment prerequisite, not needed for local product work. 2026-12-06: the approval packet is prepared and NOT run (`docs/S1-T06_STAGING_APPROVAL_PACKET.md`: 46 revisions through `rw1_0001`, render, read-only preflight, owner decisions, apply, verify, rollback); the owner chose "prepare only". Later the same day the owner ran the steps; see the evidence file.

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
- **Status:** VERIFIED (local scope: throwaway PostgreSQL 17)
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [x] An agent can store, retrieve and archive a memory scoped to its tenant.
  - [x] Memory is not visible across tenants.
- **Evidence required:** PostgreSQL tests or a workflow.
- **Current evidence:** `docs/evidence/S1-T10.md`, 2026-12-06: `tests/test_pg_memory.py` (new, 5 passed on real PostgreSQL 17: store, read back, list, archive, correction, per-subject facts, another workspace sees and changes nothing, viewer and owner rights); memory offline suites 106 passed. The existing `test_memory_postgres.py` uses a fake database and is not server evidence.
- **Verification:** run the memory PostgreSQL tests (done; a real-PostgreSQL test file was added because the existing one is a fake-driver test).
- **Notes:** local scope. Not covered on real PostgreSQL: search, expiry, the fenced write; HTTP routes covered by S1-T14. Full suite not run.

### S1-T11 — Knowledge sources and search
- **Status:** VERIFIED (local scope: throwaway PostgreSQL 17, rule-based extractor)
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [x] A source can be added, extracted and searched; proposals need approval.
  - [x] Results are tenant-scoped.
- **Evidence required:** PostgreSQL tests or a workflow.
- **Current evidence:** `docs/evidence/S1-T11.md`, 2026-12-06: `tests/test_pg_knowledge.py` (new, 5 passed on real PostgreSQL 17: add, extract with verbatim evidence, search, approval into a verified memory, final decisions, removal purges, failed document, another workspace sees and changes nothing, viewer refused); offline knowledge suites 63 passed. The existing suites are in-memory or SQL-text reviews, not server evidence.
- **Verification:** run the knowledge tests (done; a real-PostgreSQL test file was added because the existing ones do not use a server).
- **Notes:** local scope. No model-backed extractor run; replace/versioning, concurrent ingest and HTTP routes not covered on real PostgreSQL. Full suite not run.

### S1-T12 — File storage and attachments
- **Status:** VERIFIED (local scope: throwaway PostgreSQL 17, local file folder, scripted model)
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [x] A file can be uploaded, read back and deleted, scoped to tenant.
  - [x] A file attached to a conversation reaches the agent.
- **Evidence required:** PostgreSQL test or live document workflow.
- **Current evidence:** `docs/evidence/S1-T12.md`, 2026-12-06: `test_pg_documents`, `test_pg_document_completion` and `test_pg_partial_documents` on real PostgreSQL 17, 52 passed (upload, byte-exact download, delete with tombstone, tenant scoping, viewer refusals, extraction, the Lead and specialist receiving the attached pages in their recorded requests). S6-T11 and S6-T12 browser runs cover the same flow in the UI.
- **Verification:** `tests/test_pg_documents.py` (done). `tests/live/test_nim_documents_pg_live.py` was not run (paid).
- **Notes:** local scope. The model is scripted and storage is a local folder; the live NIM document test is not run. Full suite not run.

### S1-T13 — Conversations and turns API
- **Status:** VERIFIED (local scope: throwaway PostgreSQL 17, scripted model; HTTP route evidenced by S6-T03)
- **Dependencies:** S1-T01, S1-T05
- **Completion criteria:**
  - [x] A customer message creates a turn that reaches the Lead Agent and returns events and messages.
  - [x] History and summaries are retrievable.
- **Evidence required:** PostgreSQL workflow.
- **Current evidence:** `docs/evidence/S1-T13.md`, 2026-12-06: `tests/test_pg_conversations.py` 18 passed on real PostgreSQL 17 (turn reaches the Lead through the production worker, answered once, events in order, concurrency, fencing, cross-tenant refusals); new `tests/test_pg_conversation_history.py` 4 passed (history order and paging, summary with citations and regeneration, foreign citations refused, another workspace refused). S6-T03 (live) covers the HTTP chat route.
- **Verification:** `tests/test_pg_conversations.py` plus a live turn (the live turn is S6-T03's E23; done).
- **Notes:** local scope. The turn tests are service-level, not HTTP; summaries are caller-written, not model-generated. Full suite not run.

### S1-T14 — Foundational API surface coverage
- **Status:** VERIFIED (offline test evidence; the inventory is the one pinned in the test, see Notes)
- **Dependencies:** S1-T04
- **Completion criteria:**
  - [x] Every route is covered by an authorization test.
  - [x] The API inventory matches the contract.
- **Evidence required:** route-coverage test result.
- **Current evidence:** `docs/evidence/S1-T14.md`, 2026-12-06: `tests/test_route_coverage.py` alone, 12 passed; the six RBAC suites, 158 passed; the real app has 162 routes on 136 paths under `/api/v1` with no guard violation.
- **Verification:** run it on its own and record the result (done).
- **Notes:** "the contract" is the inventory pinned in the test; `docs/PHASE2_CONTRACT.md` lists only three routes and there is no full API contract or OpenAPI snapshot. Guard kind per route is proven, not a separate refusal test for every route.


### S1-T15 — Database role enforcement for write policies
- **Status:** VERIFIED (local scope: throwaway PostgreSQL 17; `rw1_0001` not applied to the dev or any hosted database)
- **Dependencies:** S1-T05
- **Completion criteria:**
  - [x] Row-level security policies distinguish roles on writes: a VIEWER-signed context (including a worker's service identity) cannot update or delete connections or credentials, insert channels, assign agents to channels, set `can_send`, create agents or assign tasks, except the narrow inserts the service paths need (events, a connector task with scope `agentidentity.create_draft`).
  - [x] A PostgreSQL test per refused write proves it for a real viewer membership, and the two service paths and the other existing flows still pass.
- **Evidence required:** a migration on a throwaway cluster plus the PostgreSQL permission tests.
- **Current evidence:** `docs/evidence/S1-T15.md`, 2026-12-06: migration `rw1_0001` (role lookup from the membership table; restrictive write policies on connections, credentials, channels, assignments, agents and tasks); `tests/test_pg_role_writes.py` 6 passed; the finding test rewritten so every write it recorded as allowed is now refused; 56 PostgreSQL files run on the new migration with the failures found fixed (see the evidence file); catalog golden regenerated. The 2026-11-30 finding it answers is recorded in the evidence file.
- **Verification:** the permission tests above after the migration.
- **Notes:** local scope. The owner's "Start S1-T15" was taken as approval to write and test the migration on throwaway clusters only; the hosted rollout needs the approvals in `docs/S1-T06_STAGING_APPROVAL_PACKET.md` (D1). Only the six named tables are covered; other manage-only tables remain service-layer enforced. One unrelated `test_pg_agentmail` failure untouched.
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
- **Status:** VERIFIED
- **Dependencies:** S2-T01, S1-T08
- **Completion criteria:**
  - [x] Each configured tier (nano, worker, boss) maps deterministically to its configured alias, and a task's alias is resolved from its agent's tier.
  - [x] Each tier's configured alias answers through a real provider (live, E20).
- **Evidence required:** focused tests plus live run per tier.
- **Current evidence:** `tests/test_model_tiers.py`; the draft planner picks the alias from the tier (offline, E6). Only the nano alias has run live. **Offline, E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`):** `test_model_tiers.py` 16 passed (`test_a_tier_step_resolves_its_alias_from_configuration`, `test_a_tier_step_without_configured_aliases_fails_closed`); `test_draft_planner.py` alias-from-tier cases passed (`test_the_alias_is_the_one_the_agents_own_tier_maps_to[nano|worker|boss]`, `test_a_missing_tier_mapping_blocks_the_event_and_creates_nothing`); `test_worker_runtime.py` configuration cases passed (`test_configuration_builds_a_gateway_that_enforces_tenant_and_tier`, bad routes refused naming the variable). **Current configuration:** aliases `nano`, `worker`, `boss`; the dev stack routes all three to `dev-scripted`; every live run so far routes all three to `nvidia/nemotron-3.5-lightning-30b-a3b` (`NEXORO_LIVE_MODEL`); no environment file defines model routes. **LIVE, 2026-11-29 16:59:30–17:00:14 UTC (E20; evidence `docs/evidence/stage2-live-2026-11-29.md` and `.json`; full output `docs/evidence/stage2-live-run-output-20261129-222930.txt`):** one bounded session, `1 passed in 39.85s`, 13 of 13 checks PASS; 3 paid requests reached NVIDIA (ceiling 4, none refused), 2 injected nano failures made no request, tokens reported 1,138 (cap 4,000), disposable PostgreSQL, production worker composition and production usage API. **Tier results:** nano alias → route `s2-nano`, task `e12f8300…`, 438 in / 61 out, 2.17 s, answer `READY`; boss alias → route `s2-boss`, task `84761635…`, 94 / 200, 2.16 s; worker alias → route `s2-worker`, child task `73557209…` (via escalation), 117 / 228, 2.59 s. Provider-reported model on every call: `nvidia/nemotron-3.5-lightning-30b-a3b`. **Supplementary live evidence, 2026-11-30 (`docs/evidence/s4-t12-2026-11-30-042033.md` and `.json` (E21)):** a nano-tier Research Agent's draft task resolved alias `nano` through the production planner and worker and ran two real NVIDIA calls (the email-draft alias path, run live with tool use). It adds a second real `nano` sample only; `worker` and `boss` remain evidenced by E20.
- **Verification:** live call per tier alias.
- **Notes:** none. Tier routing and permission boundaries exist, but distinct model capability is not configured (a product decision, see D5), which is not a runtime defect. Alias creation paths other than email drafts (conversation turns, intake, consolidation) were not run individually in this pass. **Not proven:** that the tiers differ in capability (one model serves all three routes, D5); behaviour with other models.

### S2-T04 — Alias permission enforcement by tier
- **Status:** VERIFIED
- **Dependencies:** S2-T03
- **Completion criteria:**
  - [x] The gateway refuses an alias above the agent's tier.
  - [x] Reassigning a task never lowers the intended tier.
- **Evidence required:** focused tests.
- **Current evidence:** the assign guard (agent tier at or above the snapshot) passed offline on 2026-11-29 (E6); the gateway-side refusal has no recorded pass. **Audit and offline evidence, 2026-11-29 (E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`)):** *Enforcement is one place.* `ModelRequest` is constructed in exactly one site, `TaskRunner._model_step` (`app/execution/runner.py`), with `max_tier` taken from the agent version PINNED to the task (`TaskService.resolve`, `app/tasks/service.py`); `ModelGateway.complete` (`app/llm/gateway.py`) refuses a request with no `max_tier` and drops every route above it (`model_tier_not_allowed`) before any provider is contacted. Claiming requires `agent_id IS NOT NULL` (`app/tasks/postgres.py`), so the runner's `"worker"` default for a missing agent context is not reachable for a claimed task (read, not separately tested; no weakness is claimed). *Creation paths* (alias comes from the agent's tier map, or from the caller on `POST /tasks`; a tier snapshot `intended_agent_id`/`intended_tier` exists ONLY on email-draft tasks and is not mandatory elsewhere): `app/comms/inbound.py::draft_alias/draft_task`, `app/execution/intake.py::submit_task`, `app/memory/turns.py::_reply_task`, `TaskService` connector creation, `TaskRunner` consolidation and escalation/delegation children, and the API route. Because the ceiling is applied at run time from the pinned version, an alias chosen above the agent's tier at creation fails closed whichever path created it. *Reassignment* has one path, `TaskService.assign` (`app/tasks/service.py`; one SQL `UPDATE`, `app/tasks/postgres.py`), which re-pins the assignee's CURRENT version and, for tasks carrying a snapshot, calls `_require_intended` (assignee must cover the tool scope and hold a tier at or above the snapshot). A task without a snapshot can be assigned to any agent, but it then runs under the assignee's pinned ceiling, so a stronger alias is refused and a weaker alias stays the same alias. *Gateway side:* `test_asking_for_a_stronger_tier_than_the_agents_own_is_refused_by_the_gateway`, `test_a_weaker_agent_cannot_use_a_stronger_tier_directly_or_cross_tenants`, `test_configuration_builds_a_gateway_that_enforces_tenant_and_tier` (nothing refused reaches a provider). *Assignment side:* `test_a_weaker_tier_agent_cannot_take_a_task_whose_alias_was_made_for_a_stronger_one`, `test_assigning_later_does_not_rebuild_or_escalate_the_stored_alias`. *One test added for a real gap:* `test_a_task_keeps_the_tier_ceiling_of_the_agent_version_it_was_pinned_to` (publishing a stronger agent version afterwards does not raise the ceiling of a task already pinned); it passed on its first run.
- **Verification:** gateway tier tests.
- **Notes:** Verified offline on the real gateway and task service; no real-provider call is needed to prove a refusal that happens before the provider. Limit: a mandatory tier snapshot exists only for email-draft tasks; for every other task the restriction is the run-time ceiling, not an assignment-time check.

### S2-T05 — Escalation policy
- **Status:** VERIFIED
- **Dependencies:** S2-T03
- **Completion criteria:**
  - [x] A failed or uncertain attempt escalates to a stronger alias only when policy allows (retryable listed failures only, listed tiers only, after the configured attempts, depth and budget limits, once per task).
  - [x] The escalation decision is recorded (a child task on success; the denial reason on refusal).
  - [x] One real escalation completes with a real model (live, E20).
- **Evidence required:** focused tests and one live escalation.
- **Current evidence:** `tests/test_escalation.py` exists; no recorded pass or live run. **Offline, E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`):** `test_escalation.py` 17 passed (`test_escalation_hands_the_task_to_a_stronger_worker_as_a_recorded_child_task`, the four `test_a_denied_escalation_leaves_no_child_and_nano_carries_on[...]` cases, `test_the_depth_limit_is_enforced_in_backend_policy`, `test_a_chain_can_go_nano_to_worker_to_boss_within_the_limits_and_never_back`, `test_asking_twice_for_the_same_task_reuses_the_child_instead_of_creating_another`, budget cases); `test_model_tiers.py` 16 passed (`test_a_non_retryable_failure_never_escalates[provider_auth|provider_rejected|model_not_allowed]`, `test_a_retryable_failure_the_policy_does_not_list_is_not_escalated`, `test_the_first_failure_is_only_retried_not_escalated`, `test_a_worker_tier_task_does_not_escalate_unless_the_policy_allows_its_tier`, `test_there_is_at_most_one_failure_escalation_per_task_and_no_loop`). **Policy as implemented** (`app/execution/escalation.py`, `app/llm/config.py`): failure-triggered escalation only for `rate_limited` and `provider_unavailable`, on tiers in `escalating_tiers` (default nano), once `task.attempts >= failure_after_attempts` (default 2): attempt 1 fails and is retried the ordinary way; the failure of attempt 2 escalates to the next tier through a child task. **LIVE, 2026-11-29 16:59:30–17:00:14 UTC (E20; evidence `docs/evidence/stage2-live-2026-11-29.md` and `.json`; full output `docs/evidence/stage2-live-run-output-20261129-222930.txt`):** one bounded session, `1 passed in 39.85s`, 13 of 13 checks PASS; 3 paid requests reached NVIDIA (ceiling 4, none refused), 2 injected nano failures made no request, tokens reported 1,138 (cap 4,000), disposable PostgreSQL, production worker composition and production usage API. **Escalation:** parent task `ba752762…` (nano agent, alias `nano`, `max_attempts` 2): attempt 1 and attempt 2 each failed with an INJECTED retryable `provider_unavailable` (no provider request); attempt 1 was retried the ordinary way, the failure of attempt 2 qualified; the real policy recorded `{status: escalated, trigger: failure, from_tier: nano, to_tier: worker, failure_code: provider_unavailable, depth: 1}` and created child `73557209…` for the worker-tier agent, which completed with a REAL worker call (`READY`, 117 / 228 tokens). Parent finished `completed` (attempts 2/2), child `completed` (attempts 1/2, depth 1, origin `delegation`).
- **Verification:** run it and perform one live escalation.
- **Notes:** none. The planned controlled failure injection tests Nexoro's escalation workflow with a real model completing the child task; it does not prove recovery from an actual NVIDIA outage. **Not proven:** recovery from an actual NVIDIA outage (the two nano failures were injected behind the real gateway and policy); a model-initiated escalation by a real model; escalation from worker to boss with a real model.

### S2-T06 — Token accounting and usage records
- **Status:** VERIFIED
- **Dependencies:** S2-T02
- **Completion criteria:**
  - [x] Usage records carry the tokens, alias (in provenance), provider, model and task of a model call, and are tenant-scoped (offline, with a provider double, including on PostgreSQL).
  - [x] A REAL NVIDIA call produces a persisted PostgreSQL usage record with the actual returned token usage and the correct tenant, task, alias, provider and model (live, E20 and E21).
- **Evidence required:** PostgreSQL inspection after a live run.
- **Current evidence:** E5 captures per-call token evidence in the live test; usage persistence from a live run is not separately recorded. **Offline, E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`):** `test_pg_cost.py::test_model_call_usage_and_estimates_persist_with_tenant_task_and_agent_attribution` (real PostgreSQL: tokens, provider, model, `provenance.alias`, tenant, task, agent; idempotent repeat; tenant B sees none); `test_cost_budget.py::test_every_model_call_records_provider_model_tokens_and_attribution`; `test_usage.py` 19 passed (tenant isolation, attribution refusals); `test_pg_usage_api.py` reads model-call records back through the production API. The provider in these tests is a double. **LIVE, 2026-11-29 16:59:30–17:00:14 UTC (E20; evidence `docs/evidence/stage2-live-2026-11-29.md` and `.json`; full output `docs/evidence/stage2-live-run-output-20261129-222930.txt`):** one bounded session, `1 passed in 39.85s`, 13 of 13 checks PASS; 3 paid requests reached NVIDIA (ceiling 4, none refused), 2 injected nano failures made no request, tokens reported 1,138 (cap 4,000), disposable PostgreSQL, production worker composition and production usage API. **PostgreSQL usage records written by the three real calls** (`nexoro.usage_records`, joined to `nexoro.agent_versions` for the tier): input/output tokens 438/61 (nano, records `9e15d488…`, `28d66fdf…`), 94/200 (boss, `677b809b…`, `ffbf6f47…`), 117/228 (worker, `3cdafe27…`, `9073aae2…`), each on the right task, the owner tenant, agent version 1 and the right tier, with `provenance.alias` = `nano`/`boss`/`worker`, attempt 1, turn 0 and `resource_id` = the provider-reported model id. The token figures equal what the provider returned and what the reservations committed (499, 294, 345 = 1,138). The production API returned the same totals (649 in, 489 out, 3 records each) and the same record ids; another tenant saw nothing (404 reading this tenant's URL; 401 without a token). **Second live confirmation, 2026-11-30 (`docs/evidence/s4-t12-2026-11-30-042033.md` and `.json` (E21)):** two real NVIDIA calls of one task (`478c9d61…`, step `9bcf638a…`, Research Agent `c2e877bf…` v1, tier `nano`, tenant `0980e9ee…`) wrote four PostgreSQL usage rows with `measurement=actual`, `source=task_runner`, provider `nvidia` (the deployment-style route name, not the harness labels of E20), model `nvidia/nemotron-3.5-lightning-30b-a3b`, provenance alias `nano`, attempt 1 and turns 0 and 1: input 1,168 and 1,467, output 706 and 274 tokens. They equal the provider-reported figures logged at the request boundary (1,168/706 and 1,467/274) call for call. No tenant budget existed, so no reservations were made in that run (reservations remain evidenced by E20); `cost_amount` is empty (no price book).
- **Verification:** inspect usage rows after a live run (done: E20, and again after the S4-T12 run, E21).
- **Notes:** none. Proven live (E20, E21): real returned token counts and the real provider and model association. The stored `provider` value is the gateway route's provider NAME in this session's configuration (`s2-nano`, `s2-boss`, `s2-worker`), chosen so the evidence shows which route served each call; in a deployment it is whatever the route is named (`nvidia` in the dev stack). Latency, request text and response text are not stored in PostgreSQL; they are provider-boundary evidence in the JSON file.

### S2-T07 — Budgets, reservations and spending limits
- **Status:** VERIFIED
- **Dependencies:** S2-T06
- **Completion criteria:**
  - [x] A call over budget is refused before the provider is contacted.
  - [x] Reservations are created, settled (committed with the actual tokens) and released on failure, cancellation and unexpected errors; settlement is safe under concurrency; budgets are tenant-scoped.
- **Evidence required:** PostgreSQL tests.
- **Current evidence:** `tests/test_budget_reservations.py`, `tests/test_pg_budgets.py`, `tests/test_cost_budget.py` exist; no recorded pass. **Offline and PostgreSQL, 2026-11-29 (E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`)):** `test_budget_reservations.py` 43 passed, `test_cost_budget.py` 9 passed, `test_usage_budgets_repo.py` 30 passed (+1 unrelated stale migration-order test, see D6), `test_pg_budgets.py` 21 passed on a throwaway PostgreSQL, `test_pg_platform_counters.py` 25 passed. *Refused before the provider:* `test_an_exhausted_tenant_budget_ends_the_step_with_a_structured_denial_before_any_call`, `test_the_budget_is_consumed_across_steps_and_the_second_call_is_denied_with_real_numbers`, `test_the_production_worker_is_denied_by_a_tenant_budget_and_commits_within_one` (production worker on PostgreSQL: the tight tenant never reached the provider, the roomy one committed 18 tokens). *Created and settled:* `test_a_successful_call_is_reserved_recorded_then_committed_with_the_actual_tokens`, `test_commit_settles_without_double_counting_with_the_ledger`. *Failure release:* `test_a_provider_failure_releases_the_reservation_and_the_retry_is_accounted_once`, `test_an_unexpected_provider_exception_also_releases`, `test_a_cancellation_releases_the_reservation_and_propagates`, `test_a_ledger_failure_after_the_answer_keeps_the_reservation_until_it_expires`, `test_when_the_budget_store_is_down_the_step_fails_closed_and_retryable`. *Concurrency (PostgreSQL):* `test_concurrent_reservations_never_exceed_a_tenant_limit`, `..._an_agent_limit_...`, `..._the_platform_limit_across_tenants`, `test_the_same_key_reserved_concurrently_holds_exactly_once`, `test_concurrent_commit_and_release_of_one_key_settle_it_exactly_once`. *Tenant scoping:* `test_tenants_are_isolated_limits_reservations_keys_and_recovery`, `test_rls_and_grants_isolate_tenants_and_make_reservations_append_and_settle_only`, `test_one_tenant_can_neither_settle_nor_see_the_hold_of_another`. **Live confirmation, 2026-11-29 (E20):** with a 4,000-token tenant budget, the three real calls reserved 750, 626 and 1,165 tokens and were `committed` with the actual 499, 294 and 345; the two reservations of the injected failures were `released` (reason `released`); no reservation was left open.
- **Verification:** run them.
- **Notes:** Verified with provider doubles and real PostgreSQL. Not proven: concurrent budget contention with real provider calls, and a real over-budget refusal against NVIDIA (the refusal happens before any provider contact by design).

### S2-T08 — Usage and cost reporting API
- **Status:** VERIFIED
- **Dependencies:** S2-T06
- **Completion criteria:**
  - [x] `/usage/summary` and `/usage/records` return correct per-tenant totals and records, through the production application on PostgreSQL, with tenant isolation and unauthorised access rejected.
- **Evidence required:** API test with real records.
- **Current evidence:** routes and `tests/test_usage*.py` exist; no recorded pass. **2026-11-29 (E18 (2026-11-29, each file run individually: `pytest tests/<file> -v`)):** new `tests/test_pg_usage_api.py::test_the_usage_api_reports_model_token_totals_per_tenant_on_real_postgres` (production app, real JWTs, throwaway PostgreSQL): tenant A's two model calls report 1,400 input and 350 output tokens in the summary and the matching records (provider, model, `provenance.alias`, task ids; `tenant_id`/`idempotency_key` not exposed); tenant B sees only its own 7/3; B cannot read A's task ids or A's URL; a viewer gets 403; no token gets 401. Also `test_usage.py::test_the_api_reads_records_and_summaries_with_the_usual_conventions` (in-memory API) and `test_pg_cost.py` (PostgreSQL summary and isolation). **Live confirmation, 2026-11-29 (E20):** the production usage API on the disposable PostgreSQL returned the records and totals written by the three real NVIDIA calls, matched PostgreSQL id for id, and showed another tenant nothing.
- **Verification:** run after S2-T06.
- **Notes:** Verifies reporting using controlled PostgreSQL test records written through the real repository with a provider double. Real-provider accounting is an S2-T06 criterion, not proven here.

### S2-T09 — Real inference at every tier and on escalation
- **Status:** VERIFIED
- **Dependencies:** S2-T03, S2-T05
- **Completion criteria:**
  - [x] Each tier runs one real task through its alias.
  - [x] One real escalation completes.
- **Evidence required:** live provider run.
- **Current evidence:** one tier/model verified (E5). **2026-11-29 status check:** real NVIDIA inference exists for ONE model (`nvidia/nemotron-3.5-lightning-30b-a3b`) in the delegation runs (E5) and in the browser runs (E14, E17); a tier-by-tier real run and a real escalation are not yet recorded, and the usage records of real calls have not been inspected in PostgreSQL. **LIVE, 2026-11-29 16:59:30–17:00:14 UTC (E20; evidence `docs/evidence/stage2-live-2026-11-29.md` and `.json`; full output `docs/evidence/stage2-live-run-output-20261129-222930.txt`):** one bounded session, `1 passed in 39.85s`, 13 of 13 checks PASS; 3 paid requests reached NVIDIA (ceiling 4, none refused), 2 injected nano failures made no request, tokens reported 1,138 (cap 4,000), disposable PostgreSQL, production worker composition and production usage API. Real inference ran through each tier's alias (nano, boss, and worker via the real escalation policy) with the corresponding real usage records, and one real escalation completed.
- **Verification:** live runs with recorded alias and tokens.
- **Notes:** approval and paid usage required. Do not read different intelligence levels into this: all three tiers currently use the same model (D5). The planned session proves routing, gating, escalation and accounting with real inference, not that a higher tier is more capable. **Not proven:** different intelligence per tier (the same model serves all three, D5); a real multi-tier chain; real-world provider failure; concurrency and load. Cost: not computed (no price book); the 1,138 reported tokens were far below the 4,000 cap. On 2026-11-30 the first real provider failure was observed (`docs/evidence/s4-t12-2026-11-30-042033.md` and `.json` (E21)): one draft-task inference to NVIDIA received no response within the adapter's 90 s read timeout (reported as `provider_unavailable`), the task retried once and the S4-T12 guard halted it. A later run succeeded. This is not recovery from an outage and no tier other than `nano` ran.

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
- **Status:** VERIFIED
- **Dependencies:** S3-T14
- **Completion criteria:**
  - [x] Provision and readiness; no public traffic; allow-listed hosts only; disallowed hosts, redirects and downloads refused; the sandbox destroyed.
- **Evidence required:** live provider run.
- **Current evidence:** Restored 2026-11-29 after the regression review. Live: the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (12:35–12:40 local; run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9; NOT rerun today): real provider sandboxes, `run complete=True`. Provision-time rows come from the 2026-11-23 22:13 results file (`provider-recorded timeout equals the configured one` 300 s; metadata exactly task, attempt, policy; network config deny-all plus the one host; `allow_public_traffic=False`; sandbox destroyed, `running=0`) because the 11-24 results JSON was overwritten; `E2BBackend.provision` is unchanged since 2026-11-22. 11-24 stages PASS: root page, credentials, interaction, redirects and links (redirect to another domain, link to a disallowed host, direct disallowed host refused), ip literals, cookie, runaway page, provider kill at timeout, second-sandbox cookie isolation and cross-environment credential. `browser policy` finished INCONCLUSIVE: in that stage only the websocket row can be INCONCLUSIVE (`r.check` rows are PASS or FAIL, and any FAIL would have made the stage FAIL), so the download, file and password field, POST and unapproved-action rows passed. Both sandboxes `confirmed gone running=0`. Limitation, stated plainly: the later edits to `e2b_backend.py`, `service.py`, `backend.py`, `repository.py`, `postgres.py` and `connectors/browser.py` cannot be diffed from git (all were first committed together on 2026-11-27, no earlier version exists, and every bytecode cache was recompiled after the edits). Their content was reconstructed from this project's own session transcript, which records the patch scripts: docstrings only in `e2b_backend.py` and `browser.py`; two new methods in `e2b_backend.py` (`list_running`, `destroy_task`) that the live harness never calls; the rest is in `service.py` and the repositories, which the live harness never imports. A full-suite run recorded in the same transcript after those edits (2026-11-24 about 14:52 local): 4939 passed, 185 skipped, Ruff and mypy clean. Ruff's auto-format also ran after the edits (whitespace only, not provable).
- **Verification:** `tests/live/test_e2b_browser_live.py`.
- **Notes:** Not rerun today. Three stages stay INCONCLUSIVE by design (S3-T16). Offline harness: 259 passed on 2026-11-29 (E10). S3-T15 is about the backend and its policy; an agent choosing the actions is S3-T17.

### S3-T16 — Sandbox isolation inspection (checks 1–11)
- **Status:** VERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [x] No credential in other processes; key file removed; Chromium sandboxed; no stale downloads; cookies absent in a fresh sandbox; cross-sandbox credential refused; runaway page bounded.
- **Evidence required:** live E2B run.
- **Current evidence:** **LIVE, 2026-12-03 (E35, `docs/evidence/s3-t16-live-20261203-run-aa7f9b15935f/`):** one run, two sandboxes, all seven criterion items PASS (`s3_t16_verdict` PASS), both sandboxes confirmed gone. An earlier run the same day (`...-run-255dc95ff375/`) FAILED item 1 on the variable name `CREDENTIALS_DIRECTORY`; the rule was changed (the folder it names is now counted) before the passing run. **Earlier history:** Part of this is already live: the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9): real provider sandboxes, `run complete=True`; stages PASS: root page, credentials, interaction, redirects and links, ip literals, cookie, runaway page, provider kill at timeout (sandbox gone after its recorded end, we did not destroy it), second-sandbox cookie isolation, second-sandbox cross-environment credential; INCONCLUSIVE by design: network probes and DNS, browser policy, process inspection; both sandboxes `confirmed gone running=0`. Remaining: the three INCONCLUSIVE stages are by design (the probe cannot see the peer address; E2B's metadata address is the provider's own; the API key check cannot be a PASS) and the plan's checks 1–5 (no key in other processes, key file removed, Chromium flags, renderer seccomp) rest on the process-inspection stage. That run, and the 13:44 worker-stack run, are older than the last edits to `app/sandbox/e2b_backend.py` (13:55), `app/sandbox/service.py` (13:59) and `app/connectors/browser.py` (12:56) on 2026-11-24; what those edits changed is not recorded.
- **Offline preparation 2026-12-03 (E34, `docs/evidence/s3-t16-offline-preparation-2026-12-03.md`; NOT verification):** the live harness now gives each of the seven criterion items its own verdict (`s3_t16`), searches for a downloaded file by its bytes as well as its name, checks the deployed download fixture before provisioning and keeps each run's results under its own id. Network, DNS and browser policy are not part of this task's criterion. Row-level results of the 2026-11-24 run were not found (only stage statuses). A live run is still required and is not ready: no E2B provision remains (D2).
- **Verification:** VERIFIED 2026-12-03 on the passing live run, recorded at the owner's direction.
- **Notes:** **Limits of the verification:** one run on one template build (`2a6cb4a…f0065`, which may predate the latest change to `app/sandbox/backend.py`); code uncommitted over `aded2cb`; item 1 accepts the three documented `E2B_*` names and a `CREDENTIALS_DIRECTORY` whose folder is empty or absent (a passing row records neither which nor how many); `E2B_EVENTS_ADDRESS` (undocumented) was not in any other process; the search covers the environment key's value and variable names, so a credential in a file or under an unrelated name is not detected; network, DNS and browser policy are S3-T15's and their by-design inconclusive rows are unchanged. **Earlier note (before 2026-12-03):** Stays open on purpose: `network probes and DNS`, `browser policy` and `process inspection` finished INCONCLUSIVE in the 2026-11-24 run and cannot become PASS with this harness (the probe cannot see the peer address; E2B's metadata address is the provider's own; websocket attribution and the API-key absence check are inconclusive by design). The later code edits do not require a rerun (S3-T15 review). Closing it needs a harness change that lets those probes reach a verdict, or an owner decision to accept them as documented uncertainties. **Exactly what is open (2026-12-01 review):** process inspection (the plan's checks 1 to 5: no key in other processes, key file removed, Chromium flags, renderer seccomp), network probes and DNS, and browser policy; no separate verdict is recorded for stale downloads. All other stages passed live on 2026-11-24.

### S3-T17 — Real browser task by an agent through the worker
- **Status:** VERIFIED
- **Dependencies:** S3-T15, S3-T11, S2-T02
- **Completion criteria:**
  - [x] A real model asks for browser actions; Nexoro validates and runs them in the agent's own sandbox.
  - [x] The result and evidence are persisted; the sandbox is destroyed.
- **Evidence required:** live run with a real model and E2B.
- **Current evidence:** `tests/live/test_e2b_worker_live.py` ran live once on 2026-11-24 13:43 (evidence `nexoro-worker-live-8eb6c7ba2709.json`, E9): ledger attempts 8 → 9, one sandbox, `max_sandboxes: 1`, `retries: 0`, all 11 checks PASS, cleanup `confirmed_none_running`. That run predates the `SandboxManager.open` change (audit row written first, failed-open cleanup, earlier-attempt recovery; `service.py` 13:55–13:59), so the worker path has not run live since. 2026-11-29 (offline): the test now also asserts that the snapshot text contains the synthetic page's own marker `NEXORO-SYNTHETIC-INDEX-OK` (12 checks; a page without it fails exactly that check). Its steps are pre-written `browser.navigate` and `browser.snapshot` calls through `TaskRunner` with no model, so it does not show an agent choosing the actions. **2026-11-29 LIVE, Step A, on the current code** (evidence `docs/evidence/e2b-s3t17-stepA-20261129-191706/nexoro-worker-live-38c8aad21022.json` and `pytest-output.txt` (UTF-16, written by PowerShell); run started 13:47:14 UTC / 19:17 local; E11): `1 passed, 1 warning in 37.87s`; state `completed`; one real E2B sandbox (`sandbox_created` at 13:47:43, destroyed 13:47:45); both scripted steps ran through `TaskRunner` → `SandboxManager` → `ToolExecutor` → browser connector → `E2BBackend` (`completed/2`); all 12 checks PASS, including the snapshot-text check (marker `NEXORO-SYNTHETIC-INDEX-OK` present in the snapshot, `chars=446`); one execution row `e2b, microvm, cleanup done, two tool calls`; audit shows exactly navigate then snapshot; both results carry the egress policy digest; no key, master key or environment key in results, audit or model input; ledger 9 → 10 (`delta=1`), lock released, cleanup `confirmed_none_running` (1 provider listing, 0 killed), backend holds no live environment. This is also the first live run of the changed `SandboxManager.open` order (audit row written before the provider call, row closed with `cleanup done`). It did NOT exercise the identity-based recovery (`destroy_task`): a clean run needs none. **Not demonstrated:** no model chose the actions (`model=None`, scripted steps), and the repositories are in memory, not the production worker, API or PostgreSQL (the evidence file's own `scope` says so). **2026-11-29 OFFLINE, Step B implementation (no real model; E12):** the model-driven loop is proven through the production path with a model double behind the real `ModelGateway`: `tests/test_browser_agent_loop.py` (18 passed), `tests/test_browser_agent_live_offline.py` (10 passed: the same harness code for both live variants, the real NVIDIA adapter over a mocked wire, and the E2B harness over the fake provider SDK), `tests/live/test_browser_agent_live.py` (2 paid tests, correctly SKIPPED). Regression groups sharing the runner: 588 passed (browser, task runner, tasks, orchestration, delegation, escalation, sandbox, E2B, gateway, approvals, live-gate groups) and 18 passed on PostgreSQL (`test_pg_delegation`, `test_pg_nim_mocked`). Ruff, format and mypy clean (465 files). One production change: `ModelStepSpec.max_repeats` (optional, default off) and its guard in `TaskRunner._model_step` (`repeated_action`). **2026-11-29 LIVE, gate B1 (real NVIDIA NIM `nvidia/nemotron-3.5-lightning-30b-a3b`, in-process pages, no E2B) — FAILED one check** (evidence `docs/evidence/b1-nim-inprocess-20261129-195957/nexoro-agent-live-in-process-b1c923a30466.json`, `pytest-output.txt`; 14:29:57–14:30:31 UTC; E13): `1 failed in 23.99s`; 9 of 10 checks PASS. The model independently chose `browser_navigate` (the URL taken from the goal) and then `browser_click` on ref `e2`, which was the 'Next page' link in the observation it had just been shown; it then answered. 3 model calls (cap 6), 3 browser-visible turns, 2 actions, 6.3 s, 3398 input and 459 output tokens, no credential in any record, sandbox cleaned up. **Failed check 7:** the answer was `Nexoro Synthetic Second` (the page TITLE, which also appears only after the click) instead of the heading `NEXORO-SYNTHETIC-SECOND-OK`. Cause: the goal asked for 'the exact heading text', while the observation offers a `title` field and a `text` field and no field called heading; the model read 'heading' as the title. That is an ambiguity in the test's goal wording, not misbehaviour by the loop, but the run is recorded as a failure and no retry was made. **2026-11-29 LIVE, gate B1 rerun with the corrected goal — PASSED** (evidence `docs/evidence/b1-rerun-nim-inprocess-20261129-200450/nexoro-agent-live-in-process-5055d7997c51.json`, `pytest-output.txt`; 14:34:50–14:35:10 UTC; E14): `1 passed in 15.92s`; all 10 checks PASS. Real NIM `nvidia/nemotron-3.5-lightning-30b-a3b`, in-process pages (real `BrowserDriver` over a dictionary of pages), in-memory repositories, no E2B. The model chose `browser_navigate` (URL from the goal), then `browser_click` on ref `e2` ('Next page' in the observation it had just been shown), then answered `NEXORO-SYNTHETIC-SECOND-OK`, which appeared in no observation or text before the click (flags per turn: False, False, True). 3 model calls (cap 6), 2 actions (cap 8), 8.1 s, 3431 input and 549 output tokens, five browser tools offered each turn, no credential or page text in the evidence, sandbox cleaned up; ledger still 10, no lock. This is model-loop evidence for the in-process pages only; it is the second live sample (the first failed only because of the goal wording). **2026-11-29 evidence review and harness tightening (offline; E16):** the corrected B1 run was re-read from its folder. Goal in force: the corrected wording (the world file was edited at 20:03:41 local, before the 20:04:50 run, and check 1 asserts the first user turn equals `goal_for(HOME)`); the expected identifier is not in the goal; B1 ran with limits 6 turns, 8 actions, 180 s, repeat limit 2; the answer saved is exactly `NEXORO-SYNTHETIC-SECOND-OK`, equal to the model's own last reply; no E2B (key absent from the session, ledger 10 before and after). Two weaknesses were found in the harness and fixed: check 7 tested `HIDDEN in answer` (substring); it now requires the trimmed answer to EQUAL the identifier and to equal the model's own last reply, with the identifier first visible after the click. The evidence kept only flags and URLs; it now also keeps a bounded view of each observation (title, first 300 characters of text, link names), the worker's execution rows, the tool audit and the E2B sandbox ids (the goal and the system prompt are still never stored). The corrected B1 JSON predates that richer format (flags and URLs only); it was not rerun for paperwork. **2026-11-29 LIVE, gate B2 — PASSED (E17):** real NVIDIA NIM `nvidia/nemotron-3.5-lightning-30b-a3b` and ONE real E2B sandbox against the owner's synthetic site, the same corrected goal, tools and limits as B1 (evidence `docs/evidence/b2-nim-e2b-20261129-205934/nexoro-agent-live-e2b-a2d78cb296e3.json` and `pytest-output.txt`; started 15:29:43 UTC; `1 passed in 36.02s`; all 14 checks PASS). The model chose `browser_navigate` (URL taken from the goal), was shown the real page (14 links), chose `browser_click` on `e1`, the 'Next page' link in THAT observation (it was `e2` on the in-process fixture, so the choice came from the observation), was shown the second page (`NEXORO-SYNTHETIC-SECOND-OK` plus the link text `Home`; title `Nexoro Synthetic Second`), and answered exactly `NEXORO-SYNTHETIC-SECOND-OK`, equal to its own last reply (exact-equality check, hidden-fact flag False, False, True). 3 model calls (cap 6), 2 browser actions (cap 8), 29 s (limit 180 s), 4172 input and 557 output tokens, five browser tools offered each turn. Worker records: one execution row `e2b`, `microvm`, `completed`, cleanup `done`, 2 tool calls; tool audit navigate then click, both succeeded; sandbox id `i7fbmkrq1jy22sktsfffv`; provider list after cleanup `confirmed_none_running`; ledger 10 → 11 (`delta=1`), lock released; no credential in results, audit or model traffic; the goal and system prompt are not in the evidence. Cross-sandbox credential isolation is covered by the 2026-11-24 run (S3-T15). Verified against the recorded criteria on 2026-11-29; B1 (E14) is the in-process baseline and the first B1 run (E13) the wording failure.
- **Verification:** run the live worker test.
- **Notes:** Stays open after Step A (2026-11-29): criterion 1 (a real model asks for the browser actions) is unmet; criterion 2 is met only for the in-memory stack and its sandbox (evidence file and destroyed sandbox), not for persisted PostgreSQL records. Step B needs a live test that does not exist yet (a real model driving `browser_navigate`/`browser_snapshot` tool calls; the offline scripted-model path exists in `tests/test_browser_environment.py`). Step A (scripted steps, no model) is ready to rerun: one sandbox, ledger 9 of 11, limit raised (commit `aded2cb`). Step B (a real NIM model chooses the actions) is untouched and is what this task requires. **Not proven by this work:** real model decision-making (only a reactive double and a mocked wire); a real browser (Chromium) or real E2B for the model loop; PostgreSQL durability of the browser task (in-memory repositories); general internet browsing; multi-page research at scale; login or authenticated browsing; retry-after-provider-failure; concurrency; cost efficiency; provider-side termination after a timeout in the model loop (shown for the backend in the 2026-11-24 run only); a per-action timeout of 30 s (the E2B backend's own bound is 40 s, `E2BSettings.action_timeout`); deterministic sampling (the NVIDIA adapter allows only `chat_template_kwargs`, `reasoning_budget` and `tool_choice`, so no seed or temperature is sent); monetary cost (no price table exists, only provider-reported token counts). Unknown or ungranted tool names are refused and fed back to the model (existing behaviour, unchanged) rather than ending the task at once; a model that keeps doing it is stopped by the turn limit. After B1: the real model did choose the actions from observations and the loop, tool path and cleanup worked, but the final answer did not meet criterion 7. **Goal corrected offline 2026-11-29** (cause confirmed as wording: the uppercase identifier was present in the `text` field and the title was a separate field): the goal now asks for 'the identifier written in capital letters in the main content of the page you land on, not the page title' and no longer uses the word 'heading'. Offline tests lock that in (`test_the_goal_asks_for_the_main_content_not_the_title_and_the_title_cannot_pass`, `test_an_answer_that_is_the_page_title_fails_the_fact_check`; 30 passed, 2 skipped). B1 must be rerun with fresh approval before B2. After the B1 rerun: a real model has now selected browser actions from observations through the production worker loop and reached the correct answer once; S3-T17 still needs B2 (the same loop on one real E2B sandbox) and stays IMPLEMENTED — UNVERIFIED until then. Also not proven: that the E2B variant works with a real model (B2 is prepared, not run); that a real Chromium observation (which carries link text such as 'Home' in the page text and about a dozen extra links on the index page) leads the model to the same answer; stability across repeated runs (two live samples, one wording failure and one pass). **VERIFIED 2026-11-29 for a bounded synthetic task:** a real model, a real browser in a real E2B microVM, the production worker loop. 'Persisted' here means the worker's execution row, tool audit and task result in its repositories plus the evidence file; those repositories were IN MEMORY, so PostgreSQL durability of a browser task is NOT proven. Still not proven: general internet browsing, multi-page research, login or authenticated browsing, retry after a provider failure, concurrency, cost efficiency, repeatability beyond three live samples (one wording failure, two passes), and provider-side termination after a timeout inside the model loop (shown for the backend on 2026-11-24). The E2B provision limit is now exhausted (11 of 11).

### S3-T18 — Sandbox cleanup and termination
- **Status:** VERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [x] A stuck or timed-out sandbox is killed by Nexoro and by the provider.
- **Evidence required:** live run.
- **Current evidence:** Restored 2026-11-29. Live, in the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (12:35–12:40 local; run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9; NOT rerun today): the `runaway page` stage PASSED (a page that never yields cannot hold the daemon past its limit), `provider kill at timeout` PASSED (sandbox no longer running after its recorded end, and we did not destroy it: killed by the provider), and both sandboxes were destroyed through Nexoro's `E2BBackend.destroy` and `confirmed gone running=0` (killed by Nexoro). Offline: `tests/test_crash_recovery.py` (17 tests, passed 2026-11-29, E8). Limitation, stated plainly: the later edits to `e2b_backend.py`, `service.py`, `backend.py`, `repository.py`, `postgres.py` and `connectors/browser.py` cannot be diffed from git (all were first committed together on 2026-11-27, no earlier version exists, and every bytecode cache was recompiled after the edits). Their content was reconstructed from this project's own session transcript, which records the patch scripts: docstrings only in `e2b_backend.py` and `browser.py`; two new methods in `e2b_backend.py` (`list_running`, `destroy_task`) that the live harness never calls; the rest is in `service.py` and the repositories, which the live harness never imports. A full-suite run recorded in the same transcript after those edits (2026-11-24 about 14:52 local): 4939 passed, 185 skipped, Ruff and mypy clean. Ruff's auto-format also ran after the edits (whitespace only, not provable).
- **Verification:** check 11 of the validation plan.
- **Notes:** Live gap, not part of this criterion: the crash-recovery path that finds a dead worker's sandbox by task identity (`E2BBackend.destroy_task` through `E2BSdk.list_running`) is covered offline and on PostgreSQL only; the harness's own copy of the same `Sandbox.list` call shape passed live. Correction 2026-11-29: S3-T17 Step A did not exercise it either, because a clean run needs no recovery; it stays covered offline and on PostgreSQL only.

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
- **Status:** VERIFIED
- **Dependencies:** S4-T10, S6-T13
- **Completion criteria:**
  - [x] An owner can run the lookup and confirm a candidate from the product.
- **Evidence required:** HTTP test.
- **Current evidence:** **2026-12-02 (E33, `docs/evidence/s4-t11-owner-reconciliation-2026-12-02.md`):** owner-only routes `GET /drafts-unresolved`, `POST /drafts/{event_id}/lookup` and `/confirm`, a section on the replies page, and migration `dl2_0001` (who confirmed, when). 10 HTTP cases and 5 PostgreSQL tests pass; the focused run of 144 tests and the catalog golden pass; frontend 64 tests, type, lint and format checks pass.
- **Verification:** VERIFIED 2026-12-02 on its stated evidence (HTTP tests), **offline: Agent Identity doubled, throwaway databases**.
- **Notes:** found still needed (an unknown draft outcome had no product exit; S6-T13 covers reply proposals, not the draft ledger). **Not done or not proven:** `dl2_0001` is NOT applied to the dev database (confirming there fails closed until it is); 2026-12-07: the screen WAS run in a browser on the local stack (throwaway PostgreSQL, scripted model, an in-memory Agent Identity stand-in, one seeded unresolved draft): listed, Check mailbox found one candidate, Record this draft recorded it, the list was empty after reload (no screenshot or log file was saved); no live mailbox lookup; `not_found` and `ambiguous` stay unresolved; pre-ledger drafts are not listed.

### S4-T12 — Real-model email draft end to end
- **Status:** VERIFIED
- **Dependencies:** S4-T01..T10, S2-T02
- **Completion criteria:**
  - [x] The owner sends ONE new test email to the Research Agent's mailbox (human action). *(The owner sent the same text twice: a first email with an empty subject and the ORCHID-4471 email; see Notes.)*
  - [x] One sync stores exactly one new event and one pending, unassigned draft task. *(Per email: the single sync stored each of the two new emails once, with one pending, unassigned task each, and recognised the older event as a duplicate; no duplicate ingestion.)*
  - [x] The owner assigns it to the intended agent; the worker runs it with the real NIM alias of the agent's tier.
  - [x] The draft is model-written with no invented facts; recipient and reply target equal the stored sender and message id.
  - [x] Exactly one unsent provider draft exists in the correct thread; the ledger row is `created`.
  - [x] Re-running replays the stored draft with no second create request (shown live for THIS draft by S4-T12a, E22).
  - [x] Task, execution, usage and ledger rows agree; nothing was sent.
- **Evidence required:** live run with a real model and Agent Identity.
- **Current evidence:** **LIVE, 2026-11-30 (`docs/evidence/s4-t12-2026-11-30-042033.md` and `.json` (E21); guard logs `s4-t12-guard-20261129.jsonl` and `s4-t12-guard-20261130.jsonl`):** a fresh task `478c9d61…` (key `email-draft:657ee68c…:r2`, a copy of the spent task, one attempt) for the original ORCHID-4471 event `657ee68c…` was assigned only to the Research Agent and completed on attempt 1. Two real NVIDIA calls (`nvidia/nemotron-3.5-lightning-30b-a3b`, alias `nano`): call 1 (turn 0, 1,168 in / 706 out, 5.7 s) asked for `create_draft`; the stack then sent exactly one `POST …/mail/drafts` (201, 1.5 s); call 2 (turn 1, 1,467 in / 274 out, 2.2 s) wrote the closing summary from the tool result. 980 output tokens against a 3,000 ceiling. Draft `01a22a7e-301d-7122-b459-24c9c1ae4874` in thread `01a22874-4f7c-77d5-aa2c-9b4dc9ffb335`; ledger row `595d13ab…` is `created` (source `created`, task `478c9d61…`). A provider read-back (one thread read, `mark_read=false`) returned the draft: outbound, status `draft`, the only draft in the thread, recipient exactly the stored sender, subject "Re: Project enquiry — ORCHID-4471", a 97-word body that answers the question (lists the information needed before a proposal), cites ORCHID-4471 and invents no facts (it opens "Dear," without a name); the body read back equals the text sent (SHA-256), and the reply target sent equals the stored message id. One `mail.sent` events read: 0 events. No send execution, no non-draft outbound message. The listing, the sync's thread read and the verification read all showed the test message unread (`is_read: false`). Usage: four rows on the task (see S2-T06), matching the provider-reported tokens. The stray email's task `fc8a136b…` stayed pending and unassigned. Counts before/after: tasks 8→9, events 3→3, ledger rows 1→2, usage 26→32, executions 2→3, sends 0. 33 of 33 checks PASS. Earlier the same day a first attempt failed: the first NVIDIA inference timed out at 91 s (adapter read timeout, E21), the guard halted the task, and nothing was drafted or sent. **Replay, 2026-11-30 (S4-T12a, E22):** a second task for the same email replayed draft `01a22a7e…` with 0 NVIDIA, 0 mailbox and 0 draft requests, the ledger row unchanged, nothing sent (13 of 13 checks).
- **Verification:** the live run above and S4-T12a.
- **Notes:** the owner sent the same text twice (event `277a0a2a…`, empty subject, received 23:23:17; event `657ee68c…`, ORCHID-4471 subject, received 23:27:20): two distinct provider messages and threads with identical bodies, not duplicate ingestion. The first stays pending, unassigned and untouched. The task that ran is a copy under a new key because the original task's key was spent by the timeout failure. **Not proven:** multi-message threading and reply headers beyond this case (the provider read-back did not return a reply-target field, so the reply target is evidenced from the request as sent); recovery from a real provider outage; slow-provider recovery; high-volume sync; whether the sync's listing request changes read state (observed unchanged); the provider-side draft permission beyond these two drafts. Quality note, not a criterion: the draft salutation is "Dear," because the model did not know the sender's name.


### S4-T12a — Replay of the created draft (no second create request)
- **Status:** VERIFIED
- **Dependencies:** S4-T12, S4-T09
- **Completion criteria:**
  - [x] A second task for the same inbound email (event `657ee68c…`) runs on the scripted dev model and its `create_draft` execution succeeds as a replay returning draft `01a22a7e-301d-7122-b459-24c9c1ae4874`.
  - [x] Ledger row `595d13ab…` is unchanged (state `created`, draft id, thread, task, `updated_at`) and still names the original task; no new draft row exists.
  - [x] Zero NVIDIA requests, zero mailbox requests and zero draft POSTs (the guard runs with limits 0 and 0 and refuses any attempt); nothing is sent; the original and the stray tasks are untouched.
- **Evidence required:** before and after PostgreSQL state and the guard log from one live replay run.
- **Current evidence:** **LIVE, 2026-11-30 (`docs/evidence/s4-t12a-2026-11-30-044138.md` and `.json` (E22); guard log `s4-t12a-guard-20261130.jsonl`; the first evaluation `s4-t12a-2026-11-30.*` is kept):** one run on the scripted dev stack with the guard limits at 0 reads and 0 draft POSTs and no NVIDIA key in the process. A second task for the ORCHID-4471 email (`email-draft:657ee68c…:r3`, a copy of the spent task, one attempt) was assigned to the Research Agent and completed on attempt 1; its one `create_draft` execution succeeded as a replay (146 output bytes) and returned draft `01a22a7e-301d-7122-b459-24c9c1ae4874`. Ledger row `595d13ab…` was identical before and after (state `created`, draft id, thread, `updated_at` 08:57:22) and still names the original task `478c9d61…`; draft rows stayed at 2. The guard recorded no request and no trip; the NVIDIA usage rows stayed at 4 (the new model rows are provider `scripted`); 0 sends; no uncertain or creating row; one new task, no new event; the original task and the stray task `fc8a136b…` untouched. 13 of 13 checks PASS. The first evaluation showed one false failure (the checker counted the tool-execution usage row, provider `agentidentity`, as a model provider); it was fixed and the saved evidence re-evaluated, with no second run. Prepared with `backend/tools/s4_t12a_replay.py`, the zero-limit guard and 23 offline tests (`tests/test_s4_t12_live_offline.py`); the mechanism (ledger `UNIQUE (tenant_id, event_id)`, replay in `DraftJournal.open`) is covered by `tests/test_draft_ledger.py` and `tests/test_draft_guard.py`.
- **Verification:** the live run above.
- **Notes:** none. **Not proven:** replay after a real crash between the provider's answer and the ledger write (covered offline, S4-T09); replay against another provider; concurrency of two replaying tasks live.
### S4-T13 — Draft review and approved send
- **Status:** VERIFIED
- **Dependencies:** S4-T12, S3-T12
- **Completion criteria:**
  - [x] A human approves a reviewed draft and exactly one send happens; rejection sends nothing.
  - [x] `can_send` stays false until deliberately enabled.
- **Evidence required:** local PostgreSQL then live.
- **Current evidence:** **LIVE, 2026-11-30 (`docs/evidence/s4-t13-live-record-2026-11-30.md` (E25); driver evidence `s4-t13-live-2026-11-30-163134.md`, 9 of 9 checks PASS; guard log `s4-t13-guard-20261130.jsonl`):** on the local stack with the real Agent Identity provider and the real NVIDIA model, under a guard fixed to one mailbox, one recipient, at most 2 drafts and exactly 1 send. Draft A (`8d3775fb-...`) was rejected by the owner: proposal and approval `rejected`, its send task failed `approval_rejected` and never executed, 0 send requests. Draft B (`842d0f76-...`) was revised once with the owner's own wording (`9f9b9dc2-...`, digest `ad083573...adf6fb`); the original's approval was rejected as superseded. The driver wrote the guard authorization for exactly that proposal and digest; the owner then approved it in the review screen (approval consumed 21:59:04 IST); the guard claimed the single send and one `POST /mail/send` returned 202 with provider message id `01a22d49-e400-78fd-a070-2bfe7cf660e9`; exactly one succeeded send execution; the content hash the guard logged equals the approved hash; the owner confirmed receiving the email; `can_send` was closed again. Offline and local PostgreSQL before the live run: 150 tests, including 6 on the real production API, worker, guard and driver; the draft-review pages exist. 4 model calls (1,547 output tokens), 2 provider drafts, 1 send.
- **Verification:** the live run above.
- **Notes:** verified 2026-11-30. **Not proven / limitations:** the provider's `mail.sent` event and a read-back of the sent message were not checked, so delivery rests on the owner's confirmation and Nexoro records only provider acceptance (202 and a message id); the provider-side `idempotency-key` behaviour is unproven; the revision made no provider draft (the email was sent through the send API; the original draft stays unsent in the mailbox); `POST /replies/{id}/revise` returned 503 on the production app because the service identity was not wired (the live revision was made by calling `ReplyService.revise` as the owner; fixed 2026-12-01, E27); one local dev stack, one tenant, one recipient, dev authentication, no database role enforcement (S1-T15); the collector gap for owner-planned (`api` origin) draft tasks was found live and fixed with tests. `can_send` must be enabled before a draft is collected (a proposal made while sending is off is blocked for good), so the send window opens before the drafts; nothing can send without the owner's approval and the guard.

### S4-T14 — Gmail OAuth and inbound
- **Status:** VERIFIED — local-mock scope
- **Dependencies:** S4-T05
- **Completion criteria:**
  - [x] Against a local Google mock: the connector's authorisation and token handling work, and mail is pulled into events and tasks. (Scope set by the owner on 2026-12-02. The original criterion, "a user authorises Gmail; mail is pulled into events" with a live run, was NOT demonstrated live.)
- **Evidence required:** local-mock tests on PostgreSQL (owner's scope, 2026-12-02; originally: live run).
- **Current evidence:** connector, routes and `tests/live/test_gmail_live.py` exist; E1 lists Gmail as outside closure. **2026-12-02 (E31, `docs/evidence/milestone3-s4-t14-tier1-mock-2026-12-02.md`), LOCAL MOCK ONLY:** `tests/test_pg_gmail_mock.py` (6 passed, PostgreSQL 17; Google doubled at the HTTP boundary) runs consent-flow token handling, watch baseline, the worker's reconcile pull, parsing, one event and one task, a duplicate pull adding nothing, revoked and ungranted denial, an unassigned mailbox creating no task, and tenant isolation. 65 related tests pass. No application code changed. It proves nothing about real Google consent, API behaviour or Pub/Sub.
- **Verification:** VERIFIED 2026-12-02, **local-mock scope**, by the owner's decision: E31. The existing `FakeGmail` double exercised the connector through its `transport` argument, and the PostgreSQL tests verified the pull-to-task behaviour. **Live Google integration is not verified.**
- **Notes:** untested, not blockers for this scope: real OAuth, live Gmail API behaviour, Pub/Sub (including `users.watch` and push), the production inbound-worker builder, model execution of the created task. The real-Gmail packet (`docs/evidence/milestone3-s4-t14-approval-packet-2026-12-01.md`) stays available.

### S4-T15 — AgentMail
- **Status:** VERIFIED — local-mock scope
- **Dependencies:** S4-T05
- **Completion criteria:**
  - [x] Against a local AgentMail mock: an inbound delivery is processed and an approved reply is correctly formed and handled, with the same guards. (Scope set by the owner on 2026-12-02 for both halves. Receiving and sending with a real AgentMail inbox was NOT demonstrated.)
- **Evidence required:** local-mock tests on PostgreSQL (owner's scope, 2026-12-02; originally: live run).
- **Current evidence:** connector, PostgreSQL tests and a live test file exist; no recorded live run. **2026-12-02 (E32, `docs/evidence/milestone3-s4-t15-mock-2026-12-02.md`), LOCAL MOCK ONLY:** `tests/test_pg_agentmail_mock.py` (6 passed): delivery to one task, owner-approved reply sent once to the mock, duplicate, ungranted, revoked and cross-tenant refusals, and a guard that makes a real provider call fail. 50 related tests pass. No application code changed.
- **Verification:** VERIFIED 2026-12-02, **local-mock scope**, by the owner's decision: E32. **Live AgentMail delivery and provider behaviour are not verified.**
- **Notes:** untested, not blockers for this scope: live delivery and sending, real response shapes, errors and quotas, AgentMail's own webhook signature and registration, inbox provisioning, deployed webhook route and worker composition, a real model writing the reply.

### S4-T16 — Agent-facing browser connector
- **Status:** VERIFIED
- **Dependencies:** S3-T15, S3-T11
- **Completion criteria:**
  - [x] An agent with the browser skill performs a permitted browse task through the tool path.
- **Evidence required:** live run.
- **Current evidence:** `app/connectors/browser.py` and tests exist. S3-T17 (VERIFIED) shows a real NIM model choosing `browser_navigate` and `browser_click` from observations through the worker loop on one real E2B sandbox (B2, E17), but that loop offered ONLY browser tools and its repositories were in memory. **2026-12-01 (E30, `docs/evidence/milestone3-2026-12-01.md`; offline and PostgreSQL 17, no model, no E2B):** `tests/test_agent_tool_selection.py` (6 passed): the model is offered the five browser tools plus a second registered tool; one task dispatches the browser tool and then the other tool the model chose from what the browser showed; a second scenario selecting only the other tool never touches the browser (dispatch follows the model's choice); an unregistered tool is refused with no execution row and no further sandbox; a registered tool outside the task scope is denied. `tests/test_pg_agent_tools.py` (3 passed): the model-driven task, its tool calls, observations-derived arguments, final text and two `tool_executions` rows are persisted in PostgreSQL and read back; the discrimination scenario on PostgreSQL; another tenant cannot read the task or executions and cannot name the connection. Regression: browser environment, browser agent loop and live-offline tests pass (timeout and cancellation cleanup, repeat limit, hostile page content). **Lead to specialist delegation (follow-up, E30 section 5):** the tests above did not cover it, so `tests/test_delegated_browser.py` (3 passed) and `tests/test_pg_delegated_browser.py` (1 passed, PostgreSQL, two tenants) now run a natural-language goal through intake to the Lead, the Lead's model choosing the browser specialist from its roster (a tool-less decoy is also listed), the specialist's model calling `browser_navigate` then `browser_click` through the tool interface, the worker dispatching them, the observations returning, the specialist answering from the second page, and the Lead's consolidation holding that actual result; tasks, delegation record, tool calls, execution rows and sandbox executions persisted and read back from PostgreSQL; tenant B's path is separate and sees none of it; a delegated child can equally pick the other registered tool. 87 related tests pass; ruff and mypy clean. No application code changed. **Production composition (E30 section 8):** `tests/test_pg_production_browser.py` (1 passed) runs the same path through the real `build_runtime` on PostgreSQL with two tenants: the gateway, delegation policy, dispatcher, executor, PostgreSQL repositories, sandbox manager and repository and `E2BBackend` are production code; only the model provider, the provider SDK (a fake that runs the real `BrowserDriver` over pages) and the DNS resolver are doubled. It shows the Lead's task, one delegation to the browser specialist, two persisted browser executions, the Lead's consolidation holding the result, three `e2b` sandbox executions per tenant, six sandboxes created and killed, and no cross-tenant visibility. No composition gap was found (the browser connector exists only with the E2B backend, by design).
- **Verification:** VERIFIED 2026-12-01 on the owner's decision (Option A, recorded in chat): the real-model, real-E2B evidence of S3-T17 (E14, E17) together with the scripted-model delegation, discrimination, PostgreSQL and production-composition evidence (E30) are accepted as sufficient. No new live run was made.
- **Notes:** Evidence by kind: REAL model + real E2B = S3-T17 (E14, E17; one agent, no delegation, in-memory repositories); SCRIPTED model + fake provider SDK = delegation, discrimination, PostgreSQL persistence, tenant isolation, production composition (E30). They are not combined in any single run. Sufficient for VERIFIED only if the owner accepts their union (Option A); otherwise one live production-stack run (Option B). S3-T16 is independent and stays open: accepting its uncertainties is a decision, not a passed isolation check. **VERIFIED on the union of two kinds of evidence, by the owner's acceptance; no single run combined them.** Missing proof: a model-driven browser task persisted by the real PostgreSQL stack and inspected as a customer. Blockers: D2 (no E2B provision left), S3-T16 still open, approval for E2B and paid model calls. Not proven: a real model doing the Lead delegation with a browser task (the delegation proofs use a model double), a real E2B sandbox under the delegated production hierarchy, the customer task-detail screen over a delegated browser task, concurrent browser tasks, the discrimination test uses a read-only test tool rather than a second real connector.

### S4-T17 — Computer-use connector
- **Status:** VERIFIED (owner, 2026-12-31; scope below)
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [x] The model receives screen images and Nexoro validates and performs mouse and keyboard actions.
- **Evidence required:** live run.
- **Current evidence:** `app/connectors/computer.py`, `tests/test_computer_environment.py`. **Offline only, 2026-12-05 (E38):** the screen image reaches a scripted model as vision input (both adapters' request shapes checked against a mock transport) and clicks are validated against that screen. Not shown: a real vision model, a real desktop or screen, real input events, a viewable screenshot for the customer. **2026-12-05 (E39), offline:** click and type require an owner's approval bound to the action and screen hash. **2026-12-05 (E40), offline:** the session is preserved across the approval pause within one worker process. **2026-12-30, offline** (`docs/evidence/s4-t17-screen-view-offline-2026-12-30.md`): the owner sees the waiting screen and approves; click and text are built into the desktop driver. **2026-12-30, E2B** (`docs/evidence/s4-t17-desktop-image-2026-12-30.md`): the new desktop image is built; its build proves on the real screen that picture and page line up and that a click lands. **2026-12-31, live** (`docs/evidence/s4-t17-model-check-2026-12-31.md`, `docs/evidence/s4-t17-live-20261231-run-625d32d07608/`): 9 of 9 checks. A real model (Google `gemini-3.5-flash-lite`) read a real E2B desktop, asked to click, the owner approved, exactly that click ran once, and the model read the new page. Not shown: typing asked for by a real model; the hosted worker and database.
- **Verification:** live computer-use task.
- **Notes:** depends on S7-T01. Verified on the owner's decision: one real machine, a made-up page, records in memory, a real model that clicked. For the keyboard the evidence is in two parts: a person typed on a real machine (S7-T06), and a model's request to type was tested offline. Typing asked for by a real model followed on 2027-01-01 (S7-T04, live). Not part of this verification: staging, the hosted worker or real database, Google as a provider in the product (its click scale and signatures are handled only in the test).

### S4-T18 — Integration permission management
- **Status:** VERIFIED
- **Dependencies:** S4-T01
- **Completion criteria:**
  - [x] Grants, expiry, rotation and revocation are enforced; a revoked connection stops working at once.
- **Evidence required:** PostgreSQL tests plus a live check.
- **Current evidence:** routes (`revoke`, `rotate`, `expire`, `grants`) and offline tests exist. **2026-12-01 (E28, `docs/evidence/milestone2-2026-12-01.md`; `backend/tests/test_pg_connection_permissions.py`, 10 passed on a real PostgreSQL 17):** through the REAL executor, connection service and task service over PostgreSQL with disposable tenants, agents, a sealed fake credential and a recording provider double: revoke then the next call `DENIED connection_unusable` with no further provider request, the credential row gone, exactly one `revoked` event and a persisted denied `tool_executions` row; ungrant stops the very next call; another agent and another tenant cannot use the connection or its grant (a foreign tenant cannot even name it); a new grant on a revoked connection is refused; rotation re-seals a new version (compare-and-set, the old version can no longer be written, the executor sends the new token) and a failed rotation changes nothing; a task queued before the revocation is denied when dispatched through the real worker path with no provider request; and two deterministic revocation races (before the credential read: `FAILED credential_unavailable`, no request; after it: the call already underway completes and is recorded as a success, every later call is denied). Expiry on PostgreSQL was already proven (`test_pg_connections.py`) and inbound delivery to a revoked connection (`test_pg_agentmail.py`). Focused quality gate: 113 tests passed; no application code changed; mutation check (credential wipe removed) fails 4 of the 10. In-flight provider calls are not retroactively cancelled: no new call crosses the provider boundary after revocation takes effect; a call already underway may complete.
- **Verification:** the PostgreSQL tests above and the live check below. **LIVE, 2026-12-01 (E29, owner-approved):** the owner connected a separate DISPOSABLE Agent Identity organisation key (through a hidden prompt in their own terminal; it never entered the conversation) as a NEW connection `d554f320-...` in the throwaway cluster's demo tenant, under a provider limiter that allows exactly one `GET /me`: the limiter log shows 1 request, allowed. The connection was granted to an agent, revoked locally (a no-op at Agent Identity: no provider call; credential rows 0; events `[created, granted, revoked]`), then a queued task needing it was dispatched by the worker: `failed connection_unusable`, a `denied / connection_unusable` execution row, no further provider request. The real connection lives in the real dev database, which was never started. (The earlier wording, "revoke the Agent Identity connection", was replaced: the real connection is never revoked.)
- **Notes:** verified 2026-12-01. **Not proven / limitations:** in-flight provider calls are not retroactively cancelled (no new provider call crosses the provider boundary after revocation takes effect; a call already underway may complete); grants, task scope and the approval gate are checked once before the credential read, so a grant removed after that check is not re-read before the call; the live check used one disposable key, one local stack with a scripted model and one tenant; the disposable key itself stays valid at the provider until the owner revokes it there.

### S4-T19a — Inbound phone
- **Status:** MOCK-VERIFIED
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] An agent has a provider number that declines by default; signed call events create call records and Lead-routed tasks; number operations are owner-only.
- **Evidence required:** live run.
- **Current evidence:** **Offline only, 2026-12-04 (E37, `docs/evidence/s4-t19-phone-offline-2026-12-04.md`):** mock Agent Identity and real PostgreSQL 17 throwaway clusters. No provider call, number or phone call.
- **Verification:** live inbound call.
- **Notes:** split from S4-T19 on 2026-12-04. Market: US/Canada; provider: Agent Identity. The criterion above is NOT met: it needs a live run, a separately approved live packet, `ck1_0001` and `ph1_0001` on the target database, and a transcript retention rule. Uncommitted.

### S4-T19b — Controlled outbound phone
- **Status:** BLOCKED
- **Dependencies:** S4-T19a
- **Completion criteria:**
  - [ ] An approved outbound call goes only to the approved destination for the approved purpose, with the owner approving every call.
- **Evidence required:** live run.
- **Current evidence:** none.
- **Verification:** live call.
- **Notes:** blocked while the outbound path over Nexoro's own WebSocket voice server and the required permissions are unverified. This is not a finding that controlled outbound is impossible. A scripted call must also bind the approval to the exact script.

### S4-T20 — Social integrations
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [ ] One officially supported platform is connected through delegated access with audit.
- **Evidence required:** live run.
- **Current evidence:** **Offline only, 2026-12-04 (E36, `docs/evidence/s4-t20-slack-offline-2026-12-04.md`):** a Slack adapter for the CLIENT'S OWN Slack app (direct messages and mentions in; one approval-gated send tool out), built on the shared channel foundation; verified with a mock Slack and a real PostgreSQL 17 throwaway cluster. No Slack app, workspace or Slack API call.
- **Verification:** one post or message.
- **Notes:** platform: Slack, one app per client (owner decision 2026-12-04). The criterion above is NOT met: it needs a live run. Needs a real client app, a public HTTPS endpoint, the `ck1_0001` migration on the target database and owner approval for each. Uncommitted.

### S4-T21 — Automatic inbound sync and planner pass
- **Status:** VERIFIED
- **Dependencies:** S4-T06
- **Completion criteria:**
  - [x] New mail is pulled and planned on a schedule without a manual sync call.
  - [x] The schedule never runs two syncs at once.
- **Evidence required:** local PostgreSQL run.
- **Current evidence:** **LIVE, 2026-11-30 (`docs/evidence/s4-t21-live-2026-11-30.md` (E24; guard log `s4-t21-guard-20261130-run5.jsonl`)):** one genuinely new inbound email (provider message `01a22be3-76f9-791b-98e6-772aa5b6d68e`, thread `01a22be3-76f0-…`, from the owner, received 2026-11-30T09:57:37Z; not one of the three stored messages) became, with NO manual sync call, exactly one `channel_events` row `9061f03c-9b14-4776-920d-7f3388a420f2` (routed) and exactly one task `57b0f612-e76a-412f-9bdf-8d784409376a`: origin `connector`, status `pending`, agent, skill and versions NULL, tool scope exactly `{agentidentity.create_draft}`, idempotency key `email-draft:9061f03c-…`, attempts 0, not claimed, created by the viewer-only service identity; its only task event is `task.created`. One dev-stack process, `NEXORO_MAILBOX_PULL_SECONDS=8` only in that process, the existing viewer service user, guard at 12 reads / 0 draft POSTs / 0 model calls, no NVIDIA key. Two scheduled pulls (`pulled=1 planned=1`, then `pulled=1 planned=0`): 12 GETs (2 x listing, events, 4 thread reads), 0 POSTs, 0 trips. The second pull created no duplicate; the three older events are unchanged. Counts before to after: tasks 13 to 14, events 3 to 4, drafts 2 to 2, usage 49 to 49 (NVIDIA 12 to 12), tool executions 4 to 4, users 3 to 3. No draft, send, model call or E2B; the task was not assigned, claimed or run. Runtime stopped, interval and webhook targets unset. Earlier the same day three live runs found no new mail (the test email had not reached the provider: confirmed with an unfiltered events read). Also built and tested OFFLINE and on a throwaway PostgreSQL 17 (see below); off by default. `app/comms/automation.py` (`MailboxAutomation`: pulls each active Agent Identity mailbox at most once per interval and never twice at once, then runs one planner pass that respects each event's backoff), hooked into `InboundWorker` (`mailbox=`), enabled only by `NEXORO_MAILBOX_PULL_SECONDS` (unset or blank = OFF; 5 to 3600 seconds; refused at startup naming the variable otherwise; needs `NEXORO_WEBHOOK_TARGETS`). The worker's identity stays VIEWER-only; it has three narrow, service-only paths and nothing else: `ChannelService.pull_for_service` (an active Agent Identity channel of the identity's own tenant; another tenant's looks absent, a router channel is refused), `TaskService.create_pending_for_connector` (an agent-less PENDING task, origin `connector`, tool scope exactly `agentidentity.create_draft`, idempotent by key, nothing can claim it until a person assigns it) and the read-only `ToolExecutor.agent_tools_for_service` (the planner's availability check: the same answer as `agent_tools`, ids and reasons only, writes nothing, a due expiry is treated as not live and NOT persisted, grants no authority). If the planner is denied a read it stops closed: the event is left exactly as stored (never blocked, never dead) and the step reports `refused`. Tests (all offline or on a throwaway PostgreSQL 17): `tests/test_service_paths.py`, `tests/test_mailbox_automation.py`, `tests/test_pg_service_paths.py` (a real viewer membership pulls with the sealed credential, plans one pending task, cross-tenant and bad-principal cases refused; the viewer's actual database permissions are recorded, see S1-T15).
- **Verification:** the live run above (a pending task appeared with no manual action).
- **Notes:** verified 2026-11-30. **Not proven / limitations:** the no-overlap guarantee is proven offline (two overlapping steps pull once) and live only as sequential pulls 8 s apart; the guard and schedule are in this process's memory (one worker process per deployment; a second could repeat a provider read, never an event or task); the live run covered one email, one mailbox and one tenant; the scheduler needs a viewer service user and `NEXORO_WEBHOOK_TARGETS`, and `tools/dev_stack.py` passes those variables only when set;  the no-overlap guard and the pull schedule are in this process's memory (one worker process per deployment; a second process could repeat a provider read, never an event or a task); a pull of a connection whose expiry is due goes through the existing credential refresh, which can persist that expiry; the database does not enforce roles (S1-T15), so 'viewer-only' rests on the service layer.

---

# STAGE 5 — Master Studio

### S5-T01 — Studio access and shell
- **Status:** VERIFIED
- **Dependencies:** S1-T04
- **Completion criteria:**
  - [x] Only Nexoro staff reach Studio; clients are refused server-side.
- **Evidence required:** HTTP test plus browser check.
- **Current evidence:** `docs/evidence/S5-T01.md`, 2026-12-06: on a throwaway real PostgreSQL stack, staff token 200, both client owners 403, no or unknown token 401, header and query admin claims no effect, staff has no standing in a workspace; in a local browser the `/studio` shell shows for staff, a refusal for a client and a redirect to sign-in with no session. Offline: `test_rbac_admin.py`, `test_integration_auth_rbac.py`.
- **Verification:** staff and client tokens (done).
- **Notes:** local scope: stand-in sign-in, no real Supabase staff account, no staff MFA. The shell had no staff action at this point; the S4 admin functions now provide one (S5-T02).

### S5-T02 — Client (tenant) creation
- **Status:** VERIFIED
- **Dependencies:** S5-T01
- **Completion criteria:**
  - [x] Staff create a tenant with its owner, status and limits from Studio.
- **Evidence required:** end-to-end run.
- **Current evidence:** `docs/evidence/S5-T02.md`, 2026-12-06: migration `ad1_0001` (`nexoro_admin.create_tenant`, audited, signed one-use claim) on throwaway PostgreSQL: 7 database tests, 8 of 8 HTTP checks, and a local browser run where staff created a client and its new owner then signed in to that workspace.
- **Verification:** create a client and log in as its owner (done).
- **Notes:** local scope. `ad1_0001` is not applied to the development database (needs separate approval). The owner's user id is typed; no invitation or name. DS-14 resolved by the S4 admin functions.

### S5-T03 — Workspace provisioning
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in; `ad5_0001` not on the dev database)
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [x] A new client gets a default workspace with a Lead Agent.
- **Evidence required:** end-to-end run.
- **Current evidence:** `docs/evidence/S5-T03.md`, 2026-12-06: `create_tenant` now also creates the Lead Agent (published version 1) in the same transaction; 12 database tests, 8 of 8 HTTP checks, and a browser run (Studio creates a client, its owner sees the Lead Agent in the Team view).
- **Verification:** provision a fresh client.
- **Notes:** earlier clients are not backfilled. Execution for a new client needs its tenant and a worker identity in `NEXORO_DISPATCH_TARGETS` (explicit allow-list; registry discovery blocked): open decision, not part of this criterion.

### S5-T04 — Agent and team provisioning
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in; `ad6_0001` not on the dev database)
- **Dependencies:** S5-T03, S1-T08
- **Completion criteria:**
  - [x] Staff add specialists and set the Lead relationship from Studio.
- **Evidence required:** end-to-end run.
- **Current evidence:** `docs/evidence/S5-T04.md`, 2026-12-06: `nexoro_admin.add_specialist` creates a published specialist under the client's single Lead in one transaction with one audit row; 21 database tests, 12 of 12 HTTP checks, and a browser run (Studio adds a specialist, the owner sees it reporting to the Lead).
- **Verification:** add a specialist (done).
- **Notes:** local scope. The Lead is found by the database, never named by the caller. No editing, retiring or re-parenting of existing agents; a client with no Lead is refused.

### S5-T05 — Specialist configuration and versions
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in, scripted model; `ad7_0001` not on the dev database)
- **Dependencies:** S5-T04
- **Completion criteria:**
  - [x] Instructions, tier and limits are edited and published as a new version.
- **Evidence required:** UI run.
- **Current evidence:** `docs/evidence/S5-T05.md`, 2026-12-06: `nexoro_admin.configure_agent` publishes the next version and sets or clears the agent's token limit in one transaction with one audit row; 21 database tests, 15 of 15 stack checks (a task created afterwards is pinned to the new version and runs; a limit of 1 stops it with `token_budget_exhausted`; clearing it lets it run), and a Studio browser run.
- **Verification:** publish and run a task on it (done).
- **Notes:** local scope. "Limits" is the per-agent token limit. No editing of name, role or Lead, no rollback or version list in Studio; no real model call.

### S5-T06 — Skill assignment
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in; `ad8_0001` not on the dev database)
- **Dependencies:** S5-T04, S1-T09
- **Completion criteria:**
  - [x] Skills are assigned and removed from Studio.
- **Evidence required:** UI run.
- **Current evidence:** `docs/evidence/S5-T06.md`, 2026-12-06: `nexoro_admin.assign_skill` and `unassign_skill` give an agent one pinned skill version of its own client (and take it away) with one audit row each; database tests (88 passed with the migration pins), 14 of 14 stack checks, and a Studio browser run (assigning shows the granted tools `web.search, db.read`; the owner's list shows them; removing empties it).
- **Verification:** assign a skill and see the tool appear (done).
- **Notes:** local scope. Skills are made by the client; staff assign and remove only. Ids are typed (staff cannot list a client's data). No in-place version change.

### S5-T07 — Integration configuration
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in and mail provider; `ad9_0001` not on the dev database)
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [x] Staff create connections and mailbox channels for a client from Studio.
- **Evidence required:** UI run.
- **Current evidence:** `docs/evidence/S5-T07.md`, 2026-12-06: staff `create_connection`, `read_credential` and `create_channel` functions (one audit row each, key never returned or audited); 7 database tests, 16 of 16 stack checks, and a Studio browser run (client created, mailbox account connected with a key, a shared and a dedicated mailbox created; the owner sees them and the key appears nowhere).
- **Verification:** provision a mailbox from the UI (done).
- **Notes:** local scope. Staff enter the API key (owner decision). API-key plain mail providers only; no OAuth or agentidentity. Ids are typed. The stand-in is not live AgentMail. One unrelated `test_pg_agentmail` revoke test fails, untouched code.

### S5-T08 — Permission configuration
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in and mail provider; `ad10_0001` not on the dev database)
- **Dependencies:** S5-T04
- **Completion criteria:**
  - [x] Channel assignments, grants and approval requirements are set from Studio.
- **Evidence required:** UI run.
- **Current evidence:** `docs/evidence/S5-T08.md`, 2026-12-06: staff `set_channel_access`, `remove_channel_access`, `grant_connection` and `ungrant_connection` (one audit row each); 7 database tests including the real executor (no grant: refused `connection_not_granted`; staff grant: succeeds; staff ungrant: refused again, no provider request), 22 of 22 stack checks, and a Studio browser run.
- **Verification:** change a grant and see a call refused (done, on the real executor).
- **Notes:** local scope. Owner decision: "approval requirements" means send permission (`can_send`); a person's approval of sensitive actions is fixed by tool risk and cannot be turned off from Studio. Ids are typed. The refused call is shown in a database test, not through an agent run.

### S5-T09 — Entitlements
- **Status:** VERIFIED (local scope: throwaway PostgreSQL, stand-in sign-in and mail provider; `ad11_0001` not on the dev database)
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [x] Features and limits per client are set and enforced by the API.
- **Evidence required:** end-to-end run.
- **Current evidence:** `docs/evidence/S5-T09.md`, 2026-12-06: `nexoro_admin.set_entitlements` (mailboxes on or off, most active agents) with `nexoro.tenant_entitlements` (the application role can only read); enforced in the client's own agent and mailbox creation inside the same transaction; 9 database tests (including two creations at once at limit 1), 17 of 17 stack checks, and a Studio browser run (mailboxes off: owner refused 403 `mailboxes_not_enabled`; limit 1: refused 403 `agent_limit_reached`; turned back on: both succeed).
- **Verification:** disable a feature and see it refused (done).
- **Notes:** local scope. Owner decision: the feature set is mailboxes and agents only. Staff's own actions are not held to the plan; no read-back endpoint yet. S8-T03 builds on this.

### S5-T10 — Agent and task monitoring
- **Status:** VERIFIED (local scope: throwaway PostgreSQL and stack, stand-in sign-in; `ad12_0001` not on the dev database)
- **Dependencies:** S5-T01
- **Completion criteria:**
  - [x] Staff see agents, queues, task traces, errors and usage across a client.
- **Evidence required:** UI run.
- **Current evidence:** `docs/evidence/S5-T10.md`, 2026-12-06: audited staff read functions `monitor_tenant` and `monitor_task` (metadata only; the staff role has no right to titles, inputs, outputs, error messages or event data); 6 database tests; stack check 14 of 14; Studio browser run showing the overview and a failed task's trace (`model_not_allowed`, its failing step and events) with none of the client's words.
- **Verification:** inspect a failed task from Studio (done).
- **Notes:** local scope. Owner decision: metadata only. Ids are typed; the newest 100 tasks at most; usage is totals. One unrelated `test_pg_agentmail` revoke failure untouched; full suite not run.

### S5-T11 — Emergency controls
- **Status:** VERIFIED (throwaway databases and stack only: all three scopes in Studio and over HTTP, audit reasons, no retry after resume; the dev database is untouched)
- **Dependencies:** S5-T10 (not verified: T11 was verified on its own completion criterion, not on top of a Studio monitoring view)
- **Completion criteria:**
  - [x] Staff stop one agent, one tenant or all execution; running work halts and new claims are refused.
- **Evidence required:** end-to-end run.
- **Current evidence:** per-task cancel; `docs/evidence/S5-T11-slice1.md` (tenant stop) `docs/evidence/S5-T11-slice2.md` (agent stop) and `docs/evidence/S5-T11-slice3.md` (global stop, inbound gate) and `docs/evidence/S5-T11-slice4.md` (end-to-end run, Studio control), throwaway databases only.
- **Verification:** stop a tenant mid-task.
- **Notes:** all slices are code and throwaway-database tests plus a throwaway-stack run (`docs/evidence/S5-T11-slice4.md`). Migrations `ad2_0001`, `ad3_0001` and `ad4_0001` are not applied to the dev database. A provider call already in flight is not interrupted; no client-visible stopped state. 12 unrelated backend tests fail in the working tree (not T11). Nothing committed.

---

# STAGE 6 — Client Application

### S6-T01 — Client authentication
- **Status:** VERIFIED
- **Dependencies:** S1-T03
- **Completion criteria:**
  - [x] A client logs in, sees only its tenant, and is logged out on expiry.
- **Evidence required:** browser run.
- **Current evidence:** E42: a real account signed in to a locally seeded workspace. E47 (`docs/evidence/S6-T01.md`), 2026-12-05: with disposable test accounts, sign-in, forced expiry logout and cross-tenant refusal shown in a local browser; two logout faults found and fixed.
- **Verification:** browser run with a real user.
- **Notes:** local scope. 2026-12-05: two real accounts on a local production build passed sign-in, isolation, forced expiry logout, live provider logout (204) and failed-logout warning (`docs/evidence/S6-T01.md`, "Run 2 result"). Not shown: natural expiry, refusal of a logged-out refresh token, hosted onboarding.

### S6-T02 — Dashboard
- **Status:** VERIFIED
- **Dependencies:** S6-T01
- **Completion criteria:**
  - [x] Shows workforce status, active and recent tasks, notifications.
- **Evidence required:** browser run.
- **Current evidence:** E49 (`docs/evidence/S6-T02.md`), 2026-12-05: team status, active and recent tasks, and in-app notifications (approval needed, result ready, request failed) in a local browser with the scripted model; the approval and failure were fixtures.
- **Verification:** browser run.
- **Notes:** notifications are derived from tasks and approvals on each read: no read or dismissed state, no email or push. The owner accepted that form as the dashboard's notifications on 2026-12-05. Local scope, scripted model; the approval and failure shown were fixtures. Loading state and narrow width checked 2026-12-05 (E53). Counts cover the newest 200 task rows.

### S6-T03 — Lead Agent chat
- **Status:** VERIFIED
- **Dependencies:** S1-T13, S3-T08
- **Completion criteria:**
  - [x] A customer message reaches the Lead and the delegated result appears with live progress.
- **Evidence required:** browser run with a real model.
- **Current evidence:** chat page, turn-progress component and turns route exist. **LIVE, 2026-11-30 (`docs/evidence/s6-t03-live-chat-2026-11-30.md` (E23; guard log `s6-t03-guard-20261130.jsonl`)):** one real customer request typed in the chat (signed in with the local dev sign-in as the seeded demo user) reached the Lead Agent through the client route and the real worker, on real NVIDIA NIM (`nvidia/nemotron-3.5-lightning-30b-a3b`) over the local PostgreSQL stack. The page showed live progress (Request received, Lead plans, Research Agent working, Lead writes the final answer, Final answer ready) and ended "Done" with the specialist's output and a consolidated answer (five decisions and a five-line checklist, no invented facts about the user). Three tasks completed on attempt 1: Lead `d949657d…`, the Research Agent delegation `165727ef…` (depth 1) and the Lead consolidation `9aefc3f6…`; the conversation `6fb9af9a…` holds 3 messages. Four real NVIDIA calls (Lead 1,819/398 and 2,150/533 at alias `worker`; Research Agent 669/650 at `nano`; consolidation 2,601/659 at `worker`; 7,239 in and 2,240 out in total, ceiling 16,000), usage rows `measurement=actual`, provider `nvidia`, correct tenant. Guard (12 inferences, 16,000 output tokens, 0 mailbox reads, 0 draft POSTs): no failure, no trip. No mailbox request, no draft, no tool execution, no email sent.
- **Verification:** the live browser run above.
- **Notes:** the chat marked the answer "Partly covered (unverified)": the Lead delegated without calling `plan_work`, so no plan recorded the parts of the request (the product flagged it honestly; see S3-T10). **Not proven:** documents and attachments in this run (S6-T11 is separate); concurrent chats; a specialist using a tool inside a delegated task; plan-first behaviour of the real Lead on every request; other request types; the Studio, approval inbox and task-tracking screens; cost (no price book); distinct model capability per tier (`worker` and `nano` route to the same model, D5). Progress was read as page text, with one screenshot at the end of the answer.

### S6-T04 — Team view
- **Status:** VERIFIED
- **Dependencies:** S6-T01
- **Completion criteria:**
  - [x] Shows the Lead and specialists with status.
- **Evidence required:** browser run.
- **Current evidence:** E43 (`docs/evidence/S6-T04.md`), 2026-12-05: local browser run on the real API with the scripted model; Lead and five specialists with Working, Ready and Disabled. Status fix: no more "Ready" when tasks cannot be read.
- **Verification:** browser run.
- **Notes:** local only; "Waiting for approval" unit-tested only; status read from the newest 100 tasks.

### S6-T05 — Agent detail pages
- **Status:** VERIFIED
- **Dependencies:** S6-T04
- **Completion criteria:**
  - [x] Shows profile, skills, identity and recent work.
- **Evidence required:** browser run.
- **Current evidence:** E44 (`docs/evidence/S6-T05.md`), 2026-12-05: local browser run; profile, skills, identity and recent work shown.
- **Verification:** browser run.
- **Notes:** local only; connected identity state not shown in a browser; stale "no connect button" text on the page (S6-T10).

### S6-T06 — Task tracking
- **Status:** VERIFIED
- **Dependencies:** S6-T02
- **Completion criteria:**
  - [x] Lists tasks with status; a detail view shows steps and trace.
- **Evidence required:** browser run.
- **Current evidence:** **2026-11-30 (`docs/evidence/milestone1-customer-task-history-2026-11-30.md` (E26)):** a task history page (`/app/<tenant>/tasks`) lists the customer's tasks with name, goal, assigned agent, a plain status label (including "Awaiting your approval"), start and finish times, filters and a 5-second refresh, with empty, loading and error states; internal tasks (send tasks, delegated children, consolidation) are hidden from it. A detail page shows the goal, agent, status, times, a plain failure explanation, the written result and specialists' results, the steps, the activity trail (lifecycle and approval events) and the emails the task prepared (following revisions). Browser run against the real local stack and its real data (15 tasks; the S4T13-B draft task with its result, steps, activity and both email versions). Only whitelisted fields are shown (never the task input, tool scope or internal error text). Backend HTTP tests (6) show the owner and a member read it, a viewer gets 403, another tenant's user gets 403 or 404 and learns nothing, and an unauthenticated call is 401; the existing `test_tasks.py` covers foreign-task 404. Frontend: 61 tests (14 for the task view), `tsc`, ESLint and Prettier clean.
- **Verification:** browser run (done) and the HTTP tests.
- **Notes:** pure-logic frontend tests only (no DOM test setup); polling, not push; a delegated task shows its specialists' results but not each specialist's own steps.

### S6-T07 — Approval inbox
- **Status:** VERIFIED
- **Dependencies:** S3-T12
- **Completion criteria:**
  - [x] Pending approvals are listed and approved, rejected or changed with the exact payload shown.
- **Evidence required:** browser run.
- **Current evidence:** E41; E52 (`docs/evidence/S6-T07.md`), 2026-12-05: owner-only decisions enforced by the backend, an email approval bypass closed, inbox context and decision history; local browser with fixture approvals and a fake provider.
- **Verification:** approve one real action: done 2026-12-06 (`docs/evidence/S6-T07-T10-live-run.md`): a real `gmail.send_message` to the throwaway account itself, rejected once, then approved by the owner in the page, executed once, shown used, repeat refused.
- **Notes:** one throwaway Gmail account, scripted agent, local app. Only email and chat replies can be changed (on their review page, fake provider only); other actions are rejected and asked again. Computer actions cannot be approved or executed.

### S6-T08 — Results and history
- **Status:** VERIFIED
- **Dependencies:** S6-T06
- **Completion criteria:**
  - [x] Completed work, outputs and a searchable history are available.
- **Evidence required:** browser run.
- **Current evidence:** E41; E48 (`docs/evidence/S6-T08.md`) and E53 (`docs/evidence/stage6-final-local-pass.md`), 2026-12-05: results and files, and a history that searches, filters and pages through requests older than the newest 100, in a local browser with the scripted model.
- **Verification:** browser run.
- **Notes:** local scope. Search covers title, description and a chat request's full text, not results or files. The late-word search and full Goal display (2026-12-05) are tested offline, not in a browser.

### S6-T09 — Usage display
- **Status:** VERIFIED
- **Dependencies:** S2-T08
- **Completion criteria:**
  - [x] Usage and spend are shown for the tenant.
- **Evidence required:** browser run.
- **Current evidence:** E50 (`docs/evidence/S6-T09.md`), 2026-12-05: the usage page matches the existing usage API in a local browser; empty, failure and tenant-isolation checks passed; a recorded cost (disposable fixture) is shown.
- **Verification:** browser run.
- **Notes:** local scope. Spend appears only where a cost was recorded; no price list is configured, so otherwise the page says cost is unavailable. Cost calculation is not part of this verification.

### S6-T10 — Integration settings
- **Status:** VERIFIED
- **Dependencies:** S4-T18
- **Completion criteria:**
  - [x] A client connects, reauthorises or disconnects permitted integrations.
- **Evidence required:** browser run.
- **Current evidence:** E51 (`docs/evidence/S6-T10.md`), 2026-12-05: an Integrations page connects, reconnects and disconnects key-based accounts against a fake provider in a local browser; the OAuth connect, callback, reconnect and disconnect lifecycle against a fake Google. Provider revocation is recorded as confirmed or unconfirmed.
- **Verification:** browser run, plus the live Gmail checklist run 2026-12-06 (`docs/evidence/S6-T07-T10-live-run.md`).
- **Notes:** live with one throwaway Google account and the existing OAuth client in testing mode: connect, a live read, refused renewal shown on the page and to the agent, same-account reconnect, disconnect confirmed by Google's revoke call, no callback code in local logs. NOT exercised live (offline only): a different-account reconnect refusal, shared-account disconnect, refused refresh while sending a reply, hosting or proxy logs; the cancel-at-Google path was not run. A setup failure (Google `access_denied`, then a failed identity lookup until the Gmail API was enabled) was fixed outside the product.

### S6-T11 — File uploads and attachments
- **Status:** VERIFIED
- **Dependencies:** S1-T12
- **Completion criteria:**
  - [x] A file attached in chat reaches the agent and is listed in the conversation.
- **Evidence required:** browser run.
- **Current evidence:** E45 (`docs/evidence/S6-T11.md`), 2026-12-05: a harmless text file attached through the chat control was stored, listed under the message, reached the specialist's model context and appeared in its findings and report. Local, SCRIPTED model.
- **Verification:** browser run with a real file.
- **Notes:** scripted only: attachment use by a live model is not tested; OS file picker not exercised; one text file (PDF upload covered by backend tests).

### S6-T12 — Generated artifact access
- **Status:** VERIFIED
- **Dependencies:** S6-T11
- **Completion criteria:**
  - [x] Files an agent produces can be opened or downloaded by the right tenant only.
- **Evidence required:** browser run.
- **Current evidence:** E46 (`docs/evidence/S6-T12.md`), 2026-12-05: owner download in the browser returned the exact bytes; a second test tenant got 404 and unauthenticated calls 401, with no file bytes.
- **Verification:** browser run.
- **Notes:** local storage and two disposable tenants only.

### S6-T13 — Email draft review screen
- **Status:** VERIFIED
- **Dependencies:** S4-T12, S4-T13
- **Completion criteria:**
  - [x] A customer sees the inbound email and the draft, and approves or rejects it.
- **Evidence required:** browser run.
- **Current evidence:** the screens (`/app/<tenant>/replies` and `/replies/<id>`) show the exact recipient, subject and body, the email it answers, the version, a plain state (pending, approved/sending, sent, rejected, expired, superseded, failed, uncertain; provider acceptance is never called delivery), edit or renew, the manual resolve for an uncertain send, and now an audit history (who prepared it, the task behind it, every decision with the version and who, provider acceptance and message id). In the live S4-T13 run (E25, 2026-11-30) the owner used this screen in the browser to reject Draft A and to approve the revised Draft B, and the single send followed. 2026-11-30 (E26): the screen and its history were checked in the browser against the real stack for a rejected proposal (`8d3775fb-...`) and a sent one (`9f9b9dc2-...`); 6 backend HTTP tests cover approve (member 403, wrong digest 409, double click sends once, content equals the approved text), reject (final, nothing sent) and another tenant's user (denied).
- **Verification:** the owner's live approve and reject in the browser (E25) and the browser check of the history (E26).
- **Notes:** the "edit" button calls `POST /replies/{id}/revise`; it returned 503 on the production app until the platform identity was wired (fixed and browser-verified 2026-12-01, E27: it needs `NEXORO_WEBHOOK_TARGETS` in the API's environment, and sending must be permitted for the mailbox because a proposal made while sending is off is blocked); a list shows at most 200 proposals.
---

# STAGE 7 — Agent Desktop Visibility & Human Takeover

### S7-T01 — Per-agent isolated desktop environment
- **Status:** VERIFIED (owner, 2026-12-30; scope below)
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [x] Each agent gets its own graphical desktop bound to it alone, with ownership, health check, reset and shutdown; two agents never share one.
- **Evidence required:** live run with two agents.
- **Current evidence:** `docs/evidence/S7-T01.md`: on 2026-12-30 the desktop image was built at E2B and two agents used their own real desktops at the same time (11 of 11 checks, three pictures). **Offline 2026-12-09 (design `docs/S7-T01_DESKTOP_DESIGN.md`, D1-D5 approved):** migration `dk1_0001` (`agent_desktops`: one live desktop per agent by a partial unique index, only the agent's own task attachable by a composite key, forced RLS, frozen closed rows, no delete) and `app/sandbox/desktop.py` (ensure, attach with queueing, release with reset, health check with replacement, shutdown, tenant shutdown, platform cap) with a fake backend and a PostgreSQL repository. Tests: `tests/test_desktop_manager.py` (8), `tests/test_pg_desktops.py` (5, real PostgreSQL 17), plus revision/catalog tests (110 passed in the focused run). **Offline 2026-12-30 ("As built" in the design):** the worker gives a task with a `computer.*` tool a new machine recorded as its agent's desktop, destroyed after the task; a second task of the agent waits in the claim; plan limit; ping and replacement; end on agent, tenant and global stop, suspension and a dead worker; the template definition with a virtual screen and a windowed browser. Behind `NEXORO_DESKTOPS`, off. Tests: `tests/test_desktop_manager.py` (14), `tests/test_pg_desktops.py` (8), and the driver, smoke, template and E2B tests; full backend suite 6,634 passed, 50 skipped, and 2 that timed out with three groups running at once and passed when run alone.
- **Verification:** two concurrent agent desktops.
- **Notes:** verified on the owner's decision: two agents, one run, real machines, in-memory records. Not part of this verification: the hosted worker or real database together with a real machine; ending a desktop on a stop, a suspension, missed pings or a dead worker, and one that waits for an approval (tested offline only); click and type (S4-T17). Desktops are off (`NEXORO_DESKTOPS`) on staging.

### S7-T02 — Browser interaction inside the sandbox
- **Status:** VERIFIED
- **Dependencies:** S3-T15
- **Completion criteria:**
  - [x] Navigation, click, type and back run under the allow-list policy with refusals for disallowed actions.
- **Evidence required:** live provider run.
- **Current evidence:** Restored 2026-11-29. Live, in the complete two-sandbox live run of 2026-11-24 07:05–07:10 UTC (12:35–12:40 local; run `11400ae72734`, event log `nexoro-live-events-11400ae72734.jsonl`, E9; NOT rerun today): `root page` (navigation), `interaction` (click, back, type), `redirects and links` and `ip literals` (disallowed hosts, redirects and IP literals refused) PASSED; `browser policy` finished INCONCLUSIVE only through the websocket row, so the download, file and password field, POST and unapproved-action refusals passed (see S3-T15). `app/connectors/browser.py` changed afterwards by docstring only. Limitation, stated plainly: the later edits to `e2b_backend.py`, `service.py`, `backend.py`, `repository.py`, `postgres.py` and `connectors/browser.py` cannot be diffed from git (all were first committed together on 2026-11-27, no earlier version exists, and every bytecode cache was recompiled after the edits). Their content was reconstructed from this project's own session transcript, which records the patch scripts: docstrings only in `e2b_backend.py` and `browser.py`; two new methods in `e2b_backend.py` (`list_running`, `destroy_task`) that the live harness never calls; the rest is in `service.py` and the repositories, which the live harness never imports. A full-suite run recorded in the same transcript after those edits (2026-11-24 about 14:52 local): 4939 passed, 185 skipped, Ruff and mypy clean. Ruff's auto-format also ran after the edits (whitespace only, not provable).
- **Verification:** `tests/live/test_e2b_browser_live.py`.
- **Notes:** Sandbox-level, scripted driver calls; agent-driven use is S3-T17. Not rerun today.

### S7-T03 — Live screen streaming
- **Status:** VERIFIED (owner, 2026-12-31; scope below)
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [x] An authorised user sees the agent's screen live; another tenant cannot.
- **Evidence required:** live run.
- **Current evidence:** `docs/evidence/s7-t03-live-screen-offline-2026-12-30.md` (offline: scripted agent and desktop). A new picture 3 seconds after the last one (about every 5 seconds on a real machine), not video. The live test is written and rehearsed offline: `docs/evidence/s7-t03-live-run-rehearsal-2026-12-31.md`. **Live, 2026-12-31:** one real E2B desktop, two workspaces, all ten checks passed, 1.1 to 2.9 seconds per picture: `docs/evidence/s7-t03-live-20261231-run-2574dbcee81b/`. Repositories in memory; not staging.
- **Verification:** two tenants.
- **Notes:** design `docs/S7-T03_LIVE_SCREEN_DESIGN.md`, D1 to D4 approved by the owner. Clicking a mascot opens the full-screen panel drawn by the owner. Verified on the owner's decision: one run, one real machine, two workspaces, in-memory records. Not part of this verification: the hosted worker, API or real database together with a real machine; the web page with a real machine. Desktops and the screen view are off on staging; turning them on needs its own approval.

### S7-T04 — Observation (screen capture for the model)
- **Status:** VERIFIED (owner, 2027-01-01; scope below)
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [x] The model receives screenshots after each action.
- **Evidence required:** live run.
- **Current evidence:** **2026-12-31, live** (`docs/evidence/s4-t17-live-20261231-run-625d32d07608/`): a real model received the real screen before its click and again after it, and read the new page from it. It had to ask for each picture (`computer.screenshot`). **2027-01-01, offline** (`docs/evidence/s7-t04-observation-offline-2027-01-01.md`): the picture now follows each click and text by itself, and an agent may act several times in a step, each time with its own approval. **2027-01-01, live** (`docs/evidence/s7-t04-live-20270101-run-1cec2f5d9d35/`): on one real machine a real model clicked a field and typed a word in it, each with the owner's approval, and got the new picture after both without asking (10 of 10 checks).
- **Verification:** live computer-use task.
- **Notes:** design `docs/S7-T04_OBSERVATION_DESIGN.md`, D1 to D4 approved by the owner on 2027-01-01. Verified on the owner's decision: one real machine, a made-up page, records in memory. Not part of this verification: staging, the hosted worker or real database, Google as a provider in the product.

### S7-T05 — Evidence capture
- **Status:** VERIFIED (owner, 2027-01-01; scope below)
- **Dependencies:** S7-T04
- **Completion criteria:**
  - [x] Screenshots and action logs are stored per task for later review.
- **Evidence required:** run plus stored artefacts.
- **Current evidence:** built and tested offline (scripted agent and desktop, real PostgreSQL 17 locally, tried in the browser): `docs/evidence/s7-t05-evidence-offline-2027-01-01.md`. Live with one E2B desktop (2027-01-01): `docs/evidence/s7-t05-live-20270101-run-8f0e2ac116e8/`, 10 of 10 checks passed on the third try; the three pictures were loaded after the machine was deleted.
- **Verification:** open a past task's evidence.
- **Notes:** options `docs/S7-T05_EVIDENCE_OPTIONS.md`, D1 to D7 approved by the owner on 2027-01-01. Off by default. Verified on the owner's decision: one real machine, a scripted agent, records in memory. Not part of this verification: the cause of the first try's failure (the agent's first step failed, no error code was kept; the same step worked in both later tries), staging, the hosted worker and real data. Later, with its own approval: the migration `ev2_0001` on staging.

### S7-T06 — Human takeover
- **Status:** VERIFIED (owner, 2026-12-31; scope below)
- **Dependencies:** S7-T03
- **Completion criteria:**
  - [x] An authorised human takes control and hands it back explicitly; the agent cannot act meanwhile.
- **Evidence required:** live run.
- **Current evidence:** built and tested offline (scripted agent and desktop, real PostgreSQL 17 locally): `docs/evidence/s7-t06-takeover-offline-2026-12-31.md`. One live run, all checks passed, but one defect found (Enter reported as failed) and fixed offline: `docs/evidence/s7-t06-live-20261231-run-6cf2d37c88b4/README.md`. The image with the fix is built. A second live run failed (3 of 9 checks): `docs/evidence/s7-t06-live-20261231-run-afb9f2a5ee6e/README.md`. The third passed all 9: `docs/evidence/s7-t06-live-20261231-run-085be569e5db/README.md`.
- **Verification:** takeover mid-task.
- **Notes:** design `docs/S7-T06_TAKEOVER_DESIGN.md`, D1 to D5 approved by the owner on 2026-12-31. Next, with its own approval: staging (migration `tk1_0001`). Verified on the owner's decision: one real machine per run, local web app, records in memory, scripted agent; the builder did the steps of the passing run with the owner's agreement. Not part of this verification: staging, the hosted worker or real database together with a real machine, a real model, the end after 15 minutes without a hand-back on a real machine.

### S7-T07 — Pause and resume
- **Status:** VERIFIED (owner, 2026-12-31; scope below)
- **Dependencies:** S7-T01
- **Completion criteria:**
  - [x] A session pauses and resumes without losing state.
- **Evidence required:** live run.
- **Current evidence:** built and tested offline together with S7-T06: `docs/evidence/s7-t06-takeover-offline-2026-12-31.md`. One live run, all checks passed, but one defect found (Enter reported as failed) and fixed offline: `docs/evidence/s7-t06-live-20261231-run-6cf2d37c88b4/README.md`. The image with the fix is built. A second live run failed (3 of 9 checks): `docs/evidence/s7-t06-live-20261231-run-afb9f2a5ee6e/README.md`. The third passed all 9: `docs/evidence/s7-t06-live-20261231-run-085be569e5db/README.md`.
- **Verification:** pause mid-task.
- **Notes:** only tasks with a desktop can be paused; design as S7-T06. Verified on the owner's decision: one real machine per run, local web app, records in memory, scripted agent; the builder did the steps of the passing run with the owner's agreement. Not part of this verification: staging, the hosted worker or real database together with a real machine, a real model.

### S7-T08 — Execution controls
- **Status:** VERIFIED (owner, 2027-01-01; scope below)
- **Dependencies:** S7-T07
- **Completion criteria:**
  - [x] Stop, time limit and emergency stop apply to a session and are enforced server-side.
- **Evidence required:** live run.
- **Current evidence:** built and tested offline (scripted agent and desktop, real PostgreSQL 17 locally, Stop button tried in the browser): `docs/evidence/s7-t08-controls-offline-2027-01-01.md`. Live with three E2B desktops (2027-01-01): `docs/evidence/s7-t08-live-20270101-run-ab6ab4b6711b/`, 9 of 10 checks passed; the tenth measured from the wrong moment (test corrected, the machine was gone about 3.2 s after its limit by calculation).
- **Verification:** stop a running session.
- **Notes:** design `docs/S7-T08_EXECUTION_CONTROLS_DESIGN.md`, D1 to D5 approved by the owner on 2027-01-01. Verified on the owner's decision: three real machines, a scripted agent, records in memory; the time limit was shortened to 90 s and its 3.2 s are calculated, not measured directly. Not part of this verification: the corrected test on a real machine, staging, the hosted worker or real database.

### S7-T09 — Human-versus-agent action attribution
- **Status:** VERIFIED (owner, 2026-12-31; scope below)
- **Dependencies:** S7-T06
- **Completion criteria:**
  - [x] Every action in a session records who performed it.
- **Evidence required:** audit rows.
- **Current evidence:** offline: every action of a person is stored with that person's id in the task history: `docs/evidence/s7-t06-takeover-offline-2026-12-31.md`. One live run, all checks passed, but one defect found (Enter reported as failed) and fixed offline: `docs/evidence/s7-t06-live-20261231-run-6cf2d37c88b4/README.md`. The image with the fix is built. A second live run failed (3 of 9 checks): `docs/evidence/s7-t06-live-20261231-run-afb9f2a5ee6e/README.md`. The third passed all 9: `docs/evidence/s7-t06-live-20261231-run-085be569e5db/README.md`.
- **Verification:** inspect a session with a takeover.
- **Notes:** the client's page says "a person", without a name; design as S7-T06. Verified on the owner's decision: one real machine per run, local web app, records in memory, scripted agent; the builder did the steps of the passing run with the owner's agreement. Not part of this verification: staging, the hosted worker or real database together with a real machine, a real model. The record names the account, not whose hand it was.

---

# STAGE 8 — Commercial Readiness & Product Integration

### S8-T01 — Plans and subscriptions model
- **Status:** VERIFIED (owner, 2027-01-02)
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [x] Plans and a tenant's subscription state are stored and drive status.
- **Evidence required:** end-to-end run.
- **Current evidence:** **Offline 2026-12-09 (design `docs/S8-T01_PLANS_DESIGN.md`, D1-D5 approved):** migration `pl1_0001` (`plans`, `subscriptions`, `tenant_entitlements.max_desktops`; staff functions `set_plan`, `set_subscription`, `enforce_grace`, each with a signed one-use claim, an active platform admin and an audit row; a plan's limits are copied into the entitlements; `canceled` suspends the workspace and ends running tasks, a return to active resumes it, `past_due` records when its grace ends). API: `PUT /plans/{code}`, `PUT /tenants/{id}/subscription`, `POST /tenants/{id}/subscription/enforce-grace`. `tests/test_pg_plans.py` (5, real PostgreSQL 17): plan stored and audited, limits copied and the API refuses past them, a plan change does not move existing clients until reapplied, cancel/resume, grace, authorisation and tenant isolation.
- **Verification:** change a plan.
- **Notes:** owner decision 2027-01-01: Nexoro is sold by contract and payment happens outside it. An admin sets a client's contract to active or ended by hand; past due, grace and the timer were removed. Studio shows the present plan and the plan list, and a suspension by hand survives a change of the contract (`docs/evidence/s8-t01-contract-offline-2027-01-01.md`, played through locally). On staging since 2027-01-02 and tried in the browser: ending the contract closes the client, active opens it, and a suspension by hand stays (`docs/S8-T01_STAGING_STEPS.md`, results). The limits belong to S8-T03.

### S8-T02 — Billing and payments
- **Status:** NOT NEEDED
- **Dependencies:** S8-T01
- **Completion criteria:**
  - [ ] A payment provider charges a subscription and updates state through verified webhooks.
- **Evidence required:** provider test mode run.
- **Current evidence:** none.
- **Verification:** test-mode charge.
- **Notes:** owner decision 2027-01-01: clients pay under a contract, outside Nexoro (`docs/DECISIONS.md`). Nothing was built. Reopen it only if Nexoro should charge clients itself.

### S8-T03 — Entitlement enforcement
- **Status:** IN PROGRESS
- **Dependencies:** S5-T09, S8-T01
- **Completion criteria:**
  - [ ] Limits and features follow the plan and are enforced by the API and workers.
- **Evidence required:** end-to-end run.
- **Current evidence:** **Offline 2026-12-09 (design `docs/S8-T03_ENFORCEMENT_DESIGN.md`, D1-D5 approved):** one shared reader (`app.entitlements.current`); the worker's claim reads the plan every time: a client at `max_concurrent_tasks` has its next task wait (queued, with a per-client lock so two workers cannot both take the last place), and after a downgrade the tasks of agents beyond `max_agents` (oldest kept) fail with `agent_limit_reached`, steps cancelled and an event written; a mailbox tool call is denied with `mailboxes_not_enabled` (before any provider call) when the plan has no mailboxes. `max_concurrent_tasks` was added to `pl1_0001` (amended, not a new revision: applied only to throwaway databases). Tests: `tests/test_pg_plans.py` (8, real PostgreSQL 17), `tests/test_entitlement_enforcement.py`.
- **Verification:** exceed a limit.
- **Notes:** NOT VERIFIED end to end: no hosted worker; inbound mail is still stored when mailboxes are off (the agent just cannot act on it); the desktop limit is enforced by the claim and by the desktop record, tested offline only (S7-T01); over-limit running tasks finish normally; the token budget stays separate from plans (D5).

### S8-T04 — Hosted deployment
- **Status:** VERIFIED (owner, 2026-12-25; scope below)
- **Dependencies:** S1-T06
- **Completion criteria:**
  - [x] API, worker and frontend run hosted with managed secrets; a smoke workflow passes.
- **Evidence required:** hosted run.
- **Current evidence:** a staging smoke tool and staging workflow test exist; no recorded hosted run. 2026-12-07 (commit `32fb746`): offline artifacts prepared and NOT applied: `backend/Dockerfile`, `backend/.dockerignore`, `render.yaml` (API and worker, Singapore, `starter` placeholder, every secret `sync: false`), `docs/S8-T04_DEPLOYMENT_GUIDE.md`, and 5 offline tests (`tests/test_deploy_artifacts.py`). The image has never been built (no Docker here); the five hosting decisions were APPROVED by the owner on 2026-12-07 (public reachability for staging only with synthetic data; Render `starter` for the API, worker and frontend; Singapore, latency to be measured; the frontend on Render as `nexoro-staging-web`; no model provider for the first run), recorded in `docs/DECISIONS.md` (commit `564b766`). **2026-12-25:** the three Render services are deployed; migrations through `pl1_0001`, a per-environment hook policy, the first platform admin and the demo tenant are on staging; the hosted read-only `check` passed and latency was measured (`docs/evidence/S8-T04.md`). The hosted `tenant-data` isolation check passed (own tenant 200, other tenant refused, no token 401). Viewer-write refusal is not run on staging (decision B2: verified at throwaway scope only). The `task` smoke workflow then completed on the hosted worker with a real model answer (NVIDIA NIM, one approved call; details and the failed attempts in `docs/evidence/S8-T04.md`). Still open: the owner's VERIFIED decision, removing the model key from the worker, and the push of the local commits.
- **Verification:** hosted smoke run. Done on staging 2026-12-25 (`docs/evidence/S8-T04.md`): read-only `check`, `tenant-data` isolation check and the `task` workflow (hosted worker, real NVIDIA NIM answer). Scope of this VERIFIED: STAGING only, synthetic data, no production; viewer-write refusal not run on staging (verified at throwaway-PostgreSQL scope, decision B2); worker clean start owner-reported; outputs owner-pasted; no full-bundle secret scan (S8-T06), monitoring (S8-T05) or backup and recovery (S8-T08).
- **Notes:** do this only when it blocks a product milestone.

### S8-T05 — Production monitoring and alerting
- **Status:** VERIFIED (owner, 2026-12-26; scope below)
- **Dependencies:** S8-T04
- **Completion criteria:**
  - [x] Failures, queue depth and worker health raise alerts.
- **Evidence required:** a triggered alert.
- **Current evidence:** `docs/evidence/S8-T05.md`: each of the three alerts forced on hosted staging (2026-12-26) through Healthchecks.io.
- **Verification:** force a failure.
- **Notes:** staging only. The API and website are not watched yet (they sleep on the free plan); add them for production. Commercial use of the free Healthchecks.io plan is to be confirmed before the first paying client.

### S8-T06 — Security hardening
- **Status:** IN PROGRESS
- **Dependencies:** S1-T07
- **Completion criteria:**
  - [ ] Hardening items and accepted uncertainties are closed; secret scanning passes; no key reaches client code.
- **Evidence required:** review and scan results.
- **Current evidence:** E1: SCRAM enforcement, DDL-hook gate, secret-scan fixes, accepted uncertainties listed. No independent human review. 2026-12-07 (`docs/evidence/S8-T06.md`, commit `a8ae72b`): secret scan of the whole git history (62 commits, all refs) PASS apart from the pinned synthetic test password; no server-only name or key shape in the client bundle of one local build; frontend reads only `NEXT_PUBLIC_*`; `npm audit --omit=dev` 0 vulnerabilities. Still open: Python dependency audit (no tool installed), CI or pre-commit scanning (M5), mandatory work M1 to M4 and M6, RR-1, RR-2 residuals, RR-4, the hosted bundle inspection, and the independent human review.
- **Verification:** the closure list.
- **Notes:** none.

### S8-T07 — Customer onboarding
- **Status:** VERIFIED
- **Dependencies:** S5-T03, S6-T01
- **Completion criteria:**
  - [x] A new client goes from invite to a first completed task without staff running scripts.
- **Evidence required:** end-to-end run.
- **Current evidence:** `docs/evidence/S8-T07.md`: offline run on throwaway PostgreSQL, and a hosted staging run on 2026-12-25 (staging only, synthetic data, Supabase's built-in email sender, a team address): Studio created a client, the invitation email arrived, the owner set a password on `/accept-invite`, signed in, and two Lead Agent tasks completed on the hosted worker with no staff script. Designs: `docs/S8-T07_ONBOARDING_DESIGN.md`, `docs/S8-T07_DISPATCH_DB_DESIGN.md`.
- **Verification:** onboard a test client.
- **Notes:** verified at staging scope on the owner's decision (2026-12-25). Open, not part of this verification: custom SMTP (the built-in sender delivers only to Supabase team addresses, about 2 an hour), a resend path for invites (gap D), a per-address invite rate limit, the `email_exists` answer on the real endpoint, answer time of about 1 to 2 minutes (not measured), and the model key, removed from the staging worker on 2026-12-25 (add it back for any model test).

### S8-T08 — Product reliability: recovery and load
- **Status:** VERIFIED (owner, 2026-12-26; scope below)
- **Dependencies:** S8-T04
- **Completion criteria:**
  - [x] A backup restores successfully into a new project; the worker handles concurrent tenants.
  - Moved to S8-T10 on 2026-12-26: *automated* backups.
- **Evidence required:** restore and load runs.
- **Current evidence:** `docs/evidence/S8-T08.md`, staging only, synthetic data: a manual backup restored into a new Supabase project with sign-in working (2026-12-26); 5 clients and 20 tasks on one hosted worker passed (run A); the safe copy of the credential key opens the stored credential. Two workers at once passed on a local PostgreSQL only.
- **Verification:** restore drill.
- **Notes:** verified at staging scope on the owner's decision: MANUAL backup, ONE hosted worker, synthetic data. Not part of this verification: automated backups (S8-T10); two workers on hosted staging (skipped by the owner; do it before a second worker serves real clients); the re-lock tool for changing the credential key (before the first real client). Plan: `docs/S8-T08_PLAN.md`.

### S8-T09 — Complete customer workflows end to end
- **Status:** VERIFIED (owner, 2026-12-26; scope below)
- **Dependencies:** S4-T13, S6-T03, S6-T07, S6-T13, S3-T17
- **Completion criteria:**
  - [x] A customer's goal in chat is delegated, performed (including an email or browser step), approved and shown in history.
  - [x] An inbound email becomes an approved sent reply.
- **Evidence required:** real-model run in a hosted environment.
- **Current evidence:** `docs/evidence/S8-T09.md`: both workflows done on hosted staging with a real model (2026-12-25 and 2026-12-26; one successful run and one email each, to the owner's own address).
- **Verification:** both workflows run with a test customer.
- **Notes:** chat tasks get no tools by design. The owner chose that a person starts the email from the chat answer ("Email this") and approves it; the AI does not send from chat by itself. Rejection, expiry and an uncertain send were not exercised on the hosted stack.

### S8-T10 — Automated backups
- **Status:** NOT STARTED
- **Dependencies:** S8-T08
- **Completion criteria:**
  - [ ] Backups run automatically and one of them restores successfully.
- **Evidence required:** a restore from an automated backup.
- **Current evidence:** none. The restore tool works on a manual backup (S8-T08).
- **Verification:** restore drill.
- **Notes:** split from S8-T08 on 2026-12-26: the owner does not want to pay for it before it is needed. **Required before the first real client.** Options (a paid Supabase plan, or an own scheduled dump): `docs/S8-T08_PLAN.md`, Step 3.

---

# STAGE 9 — Complete Interface

Added on 2027-01-01 by the owner: the base is finished before agents for jobs are added.

### S9-T01 — Front page
- **Status:** IN PROGRESS
- **Dependencies:** S8-T04
- **Completion criteria:**
  - [ ] A visitor understands the product and reaches sign-in on a phone and a computer.
- **Subtasks:**
  - [x] Short page: what Nexoro is, one sign-in button for clients, a small link for staff.
  - [x] Remove the technical health box from the public page.
  - [ ] Links to the privacy text and terms (texts from the lawyer).
- **Before the first client:** yes
- **Current evidence:** built and live on staging 2027-01-01: `docs/S9-T01_FRONT_PAGE_DESIGN.md`. Missing: the lawyer's privacy and terms texts, and a look on a real phone.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T02 — One look and no dead ends
- **Status:** VERIFIED
- **Dependencies:** S6-T02
- **Completion criteria:**
  - [x] The list from step 1 is empty.
- **Subtasks:**
  - [x] Walk through all 15 client pages on phone, tablet and computer; list what differs or breaks.
  - [x] Same empty, loading and error messages everywhere, each with a next step.
  - [ ] Keyboard use, readable contrast, reduced motion.
  - [x] Remove the two "Not available yet" lists as the functions below arrive.
- **Before the first client:** yes
- **Current evidence:** all 15 findings fixed, checked on this computer 2027-01-02: `docs/S9-T02_PAGE_CHECK.md`. Not checked: a real phone, a screen reader, reduced motion (read in the code only).
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T03 — First steps for a new owner
- **Status:** IMPLEMENTED — UNVERIFIED
- **Dependencies:** S9-T05, S10-T01
- **Completion criteria:**
  - [ ] A person who has never seen Nexoro finishes it without help.
- **Subtasks:**
  - [x] A short checklist on the overview: name the workspace, add a document, ask the Lead Agent, approve a first email.
  - [x] Each line ticks itself from real data; the owner can hide it.
- **Before the first client:** yes
- **Current evidence:** built 2027-01-02, played through locally with a scripted model: `docs/S9-T03_FIRST_STEPS_DESIGN.md`. Missing: a person who has never seen Nexoro finishes it alone.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T04 — Chats in order
- **Status:** VERIFIED
- **Dependencies:** S6-T03
- **Completion criteria:**
  - [x] An old chat is found again in a few seconds.
- **Subtasks:**
  - [x] One list of all chats with search.
  - [x] Rename and delete (delete exists in the API only; asks once).
  - [x] Clear names instead of untitled chats.
- **Before the first client:** no
- **Current evidence:** an old chat found among 120 made-up chats locally; the list and renaming tried on staging 2027-01-02: `docs/S9-T04_CHATS_DESIGN.md`. Deleting was not tried on staging.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T05 — Company knowledge page
- **Status:** VERIFIED
- **Dependencies:** S1-T11
- **Completion criteria:**
  - [x] A made-up price list is uploaded, confirmed, and an agent answers from it and names it.
- **Subtasks:**
  - [x] List of documents with their state; open and download.
  - [ ] Upload (**owner decision needed:** uploads are off on staging until files are checked for viruses, or only staff add files).
  - [x] Facts found in a document: approve or reject.
  - [x] Show on an answer which document it came from.
- **Before the first client:** yes
- **Current evidence:** on staging 2027-01-02 a real model answered from a made-up price list and named it: `docs/S9-T05_COMPANY_KNOWLEDGE_DESIGN.md`. Text is added by hand; file uploads stay off until files are checked for viruses.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T06 — What agents remember
- **Status:** VERIFIED
- **Dependencies:** S1-T10
- **Completion criteria:**
  - [x] A wrong note is archived and agents stop using it.
- **Subtasks:**
  - [x] List and search; see where a note came from.
  - [x] Add a note; archive a wrong one.
- **Before the first client:** no
- **Current evidence:** a test shows that an agent is not given a note after it is stopped; browser trial with 120 made-up notes: `docs/S9-T06_NOTES_DESIGN.md`. Not tried on staging or with a real model.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S9-T07 — Client list in Studio
- **Status:** VERIFIED
- **Dependencies:** S5-T02; S10-T01 for names
- **Completion criteria:**
  - [x] A second staff browser shows every client and its state.
- **Subtasks:**
  - [x] Add the database function and its endpoint, each read audited.
  - [x] Turn on the screen that is already built; add the name.
- **Before the first client:** yes
- **Current evidence:** on staging 2027-01-02 Studio listed all 7 clients with their state while only 2 had been opened in that browser: `docs/S10_STAGING_STEPS.md`. Not tried on a second staff computer.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

---

# STAGE 10 — Core Functions

Added on 2027-01-01 by the owner. S10-T10 closes the base; the Inbox Worker and later jobs are in `docs/VISION_ROADMAP.md`.

### S10-T01 — Workspace name
- **Status:** VERIFIED
- **Dependencies:** S5-T02
- **Completion criteria:**
  - [x] The id is no longer needed to recognise a client.
- **Subtasks:**
  - [x] Store a name; the owner and staff can change it, each change audited.
  - [ ] Show it in the menu, the workspace chooser, Studio and invites. A logo comes later.
- **Before the first client:** yes
- **Current evidence:** names shown in Studio and the client's settings on staging 2027-01-02: `docs/S10_STAGING_STEPS.md`, `docs/S10-T01_WORKSPACE_NAME_DESIGN.md`. Open: the name in the invite email (with the own email service); saving it from the client's side was tried only locally.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T02 — Team members
- **Status:** VERIFIED
- **Dependencies:** S8-T07
- **Completion criteria:**
  - [x] An owner adds, changes and removes a made-up colleague without staff.
- **Subtasks:**
  - [x] Design: who may invite whom, the last owner cannot be removed.
  - [x] Members page: people, roles, open invites.
  - [x] Invite, change role, remove; removal ends access at once; all audited.
  - [x] Checks that a member or viewer cannot do any of this.
- **Before the first client:** yes
- **Current evidence:** on staging on 2027-01-02 a client's owner invited a person with a real email, made them a viewer and removed them: `docs/S10-T02_TEAM_MEMBERS_DESIGN.md`. Not tried there: sending again, making someone an owner, an address that already has an account.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T03 — My account
- **Status:** VERIFIED
- **Dependencies:** S8-T07
- **Completion criteria:**
  - [x] Each works with a test account on staging.
- **Subtasks:**
  - [x] Own name, shown on approvals and in the history.
  - [x] Change password while signed in; sign out everywhere.
  - [x] Two-step sign-in for owners (exists for staff).
- **Before the first client:** yes
- **Current evidence:** all tried on staging on 2027-01-02: own name, two-step sign-in, changing the password (a wrong current one is refused), signing out everywhere with a second browser: `docs/S10-T03_MY_ACCOUNT_DESIGN.md`. It needs a Supabase setting that was found off and switched on. Not tried: a lost phone.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T04 — Notifications
- **Status:** IN PROGRESS
- **Dependencies:** S6-T02; an own email service (open from S8-T07) for step 2
- **Completion criteria:**
  - [ ] An owner who is signed out learns of a waiting approval within a few minutes.
- **Subtasks:**
  - [x] Stored notifications with read and unread.
  - [ ] An email when an approval waits or a task fails. No private content in it, only a link. Needs an own email service (custom SMTP, still open from S8-T07).
  - [x] Choose which ones to get.
  - [ ] Phone notification with an approve button (decision V4): its own security design, later.
- **Before the first client:** yes (steps 1 to 3)
- **Current evidence:** read marks and choices are built and on staging 2027-01-02: `docs/S10-T04_NOTIFICATIONS_DESIGN.md`. Missing: the email to a signed-out owner, which needs an own email service and a domain.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T05 — Approval rules
- **Status:** NOT STARTED
- **Dependencies:** S3-T12
- **Completion criteria:**
  - [ ] A rule lets one harmless action run alone and stops a similar one outside the rule.
- **Subtasks:**
  - [ ] Options and limits: which actions may ever run alone. Sending to strangers, paying and deleting always ask.
  - [ ] Owner's page with a few clear choices per agent; "always ask" is the default.
  - [ ] Enforced by the server, every automatic action recorded, one switch back to "ask for everything".
- **Before the first client:** no
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T06 — Repeating work
- **Status:** NOT STARTED
- **Dependencies:** S3-T03
- **Completion criteria:**
  - [ ] A made-up daily report runs three days in a row, once each.
- **Subtasks:**
  - [ ] "Every day, week or month at this time", in the client's time zone.
  - [ ] List, pause, edit, delete; the next run is shown.
  - [ ] No double run after a restart; limits and the token budget apply.
- **Before the first client:** no
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T07 — Answer speed
- **Status:** NOT STARTED
- **Dependencies:** S8-T09
- **Completion criteria:**
  - [ ] The owner accepts a measured time.
- **Subtasks:**
  - [ ] Read the times staging already has.
  - [ ] Compare two models, if the AI is the slow part (own approval, billable).
  - [ ] Measure again on production.
- **Before the first client:** yes
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T08 — Agents' computers on the hosted system
- **Status:** NOT STARTED
- **Dependencies:** S7-T03 to S7-T09
- **Completion criteria:**
  - [ ] An owner watches, takes over and stops an agent on staging.
- **Subtasks:**
  - [ ] Worker as a private service; switch desktops on for staging only.
  - [ ] Test with the hosted worker and database (billable, own approval).
  - [ ] Staff view only with the client's permission (decision V1): design, then build.
- **Before the first client:** no
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T09 — Your data: download and close
- **Status:** NOT STARTED
- **Dependencies:** S8-T07; legal advice
- **Completion criteria:**
  - [ ] A made-up client is downloaded, closed and gone.
- **Subtasks:**
  - [ ] Owner downloads chats, tasks, files and history.
  - [ ] Close a workspace: waiting time, then deletion, with what must be kept by law.
- **Before the first client:** ask the lawyer
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

### S10-T10 — Acceptance of the base
- **Status:** NOT STARTED
- **Dependencies:** the tasks marked for the first client; S8-T06, S8-T10
- **Completion criteria:**
  - [ ] The owner decides that the base is finished, after the full suite and a complete walk with a new made-up client on staging.
- **Subtasks:**
  - [ ] Full test suite; complete walk with a new made-up client on staging, from invite to approved email.
  - [ ] A person who has not seen Nexoro tries it; fix what stops them.
  - [ ] The owner decides that the base is finished.
- **Before the first client:** yes, as the last step
- **Current evidence:** none.
- **Notes:** `docs/STAGES_9_10_PLAN.md`.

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

### 2027-01-02 — Team members work on staging (S10-T02)
- **Affected tasks:** S10-T02 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 109 to 110 of 126.
- **Evidence:** one real invitation, a role change and a removal: `docs/S10-T02_TEAM_MEMBERS_DESIGN.md`.

### 2027-01-02 — My account works on staging (S10-T03)
- **Affected tasks:** S10-T03 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 108 to 109 of 126.
- **Found:** a wrong current password was accepted, because a Supabase setting was off. It is on now and listed with a test in
  `docs/S8-T04_DEPLOYMENT_GUIDE.md` for every new project.

### 2027-01-02 — Statuses of the built base tasks
- **Affected tasks,** on the owner's decision: S9-T02, S9-T04, S9-T05, S9-T06, S9-T07 and S10-T01 move to VERIFIED; S9-T03, S10-T02 and S10-T03 to
  IMPLEMENTED — UNVERIFIED; S9-T01 and S10-T04 to IN PROGRESS. The verified count goes from 102 to 108 of 126.
- **Evidence:** named in each task, with what was not checked.

### 2027-01-02 — Names, members, notifications and chat names are on staging
- **Affected tasks:** S10-T01, S10-T02, S10-T03, S10-T04, S9-T04 and S9-T07: built and on staging. No status changed; the owner decides.
- **Result:** `wn1_0001` to `ch1_0001` applied by the owner one at a time. All five at once had failed with a deadlock and undone itself. The main
  pages were tried in the browser with the admin account, without AI and email.
- **Evidence:** `docs/S10_STAGING_STEPS.md`, which also lists what was not tested. Rule from it: one change per command while the app runs.

### 2027-01-02 — Plans and contracts work on staging (S8-T01)
- **Affected tasks:** S8-T01 moves IN PROGRESS to VERIFIED on the owner's decision; count 101 to 102 of 126. S8-T03 stays IN PROGRESS.
- **Result:** `tk1_0001`, `ev2_0001` and `pl2_0001` applied to staging by the owner (72 statements, one tx). Contract ended, active and a suspension
  by hand were tried in the browser on a demo client, without AI.
- **Evidence:** `docs/S8-T01_STAGING_STEPS.md`. Not tested on staging: the limits on agents, mailboxes and tasks at once.

### 2027-01-01 — Stages 9 and 10 added: the base before the job workers
- **Affected tasks:** 17 new tasks, all NOT STARTED, on the owner's decision (S9-T01 to T07, S10-T01 to T10). The total goes from 109 to 126; the verified count stays 101.
- **Basis:** `docs/STAGES_9_10_PLAN.md`, checked against the code at `914bc9c`. 11 of them are meant to be done before the first client.
- **Not authorised by this:** building any of them, a staging change, switching uploads or desktops on, or a billable model call.

### 2027-01-01 — Contract state instead of payments, and the full backend suite on `914bc9c`: no failure
- **Affected tasks:** S8-T02 moves NOT STARTED to NOT NEEDED on the owner's decision (payment stays outside Nexoro); S8-T01 stays IN PROGRESS; the verified count stays 101 of 109.
- **Result:** 6,860 passed, 0 failed, 39 skipped, with PostgreSQL 17 locally: 316 files in 22 chunks with two workers (about 48 minutes), then the 40 tests of `test_principal_live.py` on a throwaway server.
- **Skipped:** tests that need a real provider, key or database, as in the entry below.

### 2027-01-01 — Full backend suite on `aa9d076`: no failure
- **Affected tasks:** none; the count stays 101 of 109.
- **Result:** 6,854 passed, 0 failed, 39 skipped, with PostgreSQL 17 locally. 316 files in two queues, in chunks of 25 and 10 files (about 61 minutes), not in one process; the 40 tests of `test_principal_live.py` ran afterwards on a throwaway server.
- **Skipped:** tests that need a real provider, key or database (E2B, AI models, Gmail, AgentMail, `--run-db`), and one in `test_conversation_lease_expiry.py` that has no helper for its case.
- **Closes:** "the full backend suite" under "Not done" in the entries since the takeover work (S7-T03 to S7-T09, S4-T17).

### 2027-01-01 — S7-T05 verified: a finished task shows what its agent did
- **Affected tasks:** S7-T05 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 100 to 101 of 109 (Stage 7: 9 of 9).
- **Result:** one real desktop, one approved click; three pictures and the two actions could be seen after the machine was deleted. 10 of 10 checks, on the third try. Try 1 failed at the agent's first step, cause not known; try 2 was stopped before a wrong click (a fault of the test).
- **Evidence:** `docs/evidence/s7-t05-live-20270101-run-8f0e2ac116e8/`. E2B limit raised from 27 to 30 by the owner, one at a time; 30 used.
- **Not done:** the migration and the switch on staging, the full backend suite.

### 2027-01-01 — S7-T05 built offline: pictures and action records of an agent's computer
- **Affected tasks:** S7-T05 moves NOT STARTED to IMPLEMENTED — UNVERIFIED; the count stays 100 of 109.
- **Change:** the task page shows what the agent did and, beside it, pictures of key moments. Owners and members only, 14 days, early deletion by an owner, never in backups, off by default. One migration (`ev2_0001`, not applied) and one setting (`NEXORO_TASK_EVIDENCE`).
- **Evidence:** `docs/evidence/s7-t05-evidence-offline-2027-01-01.md`.
- **Not done:** the live run (own approval), staging, the full backend suite.

### 2027-01-01 — S7-T08 verified: three real desktops ended by Stop, the time limit and the emergency stop
- **Affected tasks:** S7-T08 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 99 to 100 of 109 (Stage 7: 8 of 9).
- **Result:** gone after 5.0 s (Stop), 5.3 s (emergency stop, in the middle of a tool call) and about 3.2 s (time limit, calculated). 9 of 10 checks passed; the tenth was a fault of the test, now corrected and caught by the offline trial.
- **Evidence:** `docs/evidence/s7-t08-live-20270101-run-ab6ab4b6711b/`. E2B limit raised from 24 to 27 by the owner; 27 used.
- **Not done:** the corrected test on a real machine, staging, the full backend suite.

### 2027-01-01 — S7-T08 built offline: stop, time limit, emergency stop
- **Affected tasks:** S7-T08 moves NOT STARTED to IMPLEMENTED — UNVERIFIED; the count stays 99 of 109.
- **Change:** a Stop button for owners and members; the worker deletes a stopped or overdue machine within about 10 seconds, also while it is busy; 25 minutes for one machine in all; a staff stop also binds a person who has taken over. No migration, image, setting or dependency.
- **Evidence:** `docs/evidence/s7-t08-controls-offline-2027-01-01.md`.
- **Not done:** the live run (own approval), staging, the full backend suite.

### 2027-01-01 — S7-T04 verified: a new picture after each action
- **Affected tasks:** S7-T04 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 98 to 99 of 109 (Stage 7: 7 of 9).
- **Change:** after each click or text the model gets the new picture. An approval keeps the conversation, so an agent can click a field and then type in it, each with its own approval; at most 9 actions in a task. No migration, image, setting or dependency.
- **Evidence:** `docs/evidence/s7-t04-observation-offline-2027-01-01.md`.
- **Live run, same day:** 10 of 10 checks (`docs/evidence/s7-t04-live-20270101-run-1cec2f5d9d35/`). Machine limit raised from 23 to 24 with the owner's approval; 24 used.
- **Not done:** staging, the full backend suite.

### 2026-12-31 — S4-T17 verified: a real model clicks on a real desktop after the owner's approval
- **Affected tasks:** S4-T17 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 97 to 98 of 109 (Stage 4: 20 of 23). S7-T04 stays IMPLEMENTED — UNVERIFIED: the model had to ask for each picture itself.
- **Evidence:** 3 of 3 on a saved picture (`docs/evidence/s4-t17-model-check-2026-12-31.md`), then 9 of 9 checks on one real machine (`docs/evidence/s4-t17-live-20261231-run-625d32d07608/`). Model: Google `gemini-3.5-flash-lite`, free tier, made-up page only. Machine limit raised to 23 by the owner, 23 used.
- **Change:** tests and the limit only; no product code.
- **Not done:** typing asked for by a real model; staging; Google as a provider in the product; the full backend suite.

### 2026-12-31 — S7-T06, S7-T07, S7-T09 verified: a person uses an agent's computer
- **Affected tasks:** S7-T06, S7-T07 and S7-T09 move NOT STARTED to VERIFIED on the owner's decision; count 94 to 97 of 109 (Stage 7: 6 of 9).
- **Evidence:** the third live run, 9 of 9 checks on one real machine: `docs/evidence/s7-t06-live-20261231-run-085be569e5db/`. The first run found a defect (fixed) and the second failed; both are recorded in the entry below.
- **Not done:** staging (migration `tk1_0001`, a private worker service, desktops on), each with its own approval.

### 2026-12-31 — S7-T06, S7-T07, S7-T09: pause an agent and use its computer (offline)
- **Affected tasks:** S7-T06, S7-T07 and S7-T09 (statuses unchanged until the owner decides; the count stays 94 of 109).
- **Change:** owners and members pause and continue a working desktop agent; an owner can click, type, press three keys and scroll on its computer and gives it back; the agent goes on with its conversation. Every step is in the task history, without typed text. New migration `tk1_0001`, not applied anywhere but on local test databases. No new dependency or setting.
- **Evidence:** `docs/evidence/s7-t06-takeover-offline-2026-12-31.md`.
- **Afterwards:** the new desktop image was built at E2B and its own check used keys and scroll on the real screen (build `30ac32c8`).
- **Live run:** limit raised to 20 by the owner, 20 used. 8 of 8 checks passed on a real machine; one defect found and fixed offline: `docs/evidence/s7-t06-live-20261231-run-6cf2d37c88b4/README.md`.
- **Image with the fix:** built, build `8a0e400a`; its own check passed.
- **Second live run:** limit raised to 21 by the owner, 21 used. FAILED, 3 of 9 checks: the click and the text never left the web page, and actions took 9 to 10 s. The page now says when a click does not count: `docs/evidence/s7-t06-live-20261231-run-afb9f2a5ee6e/README.md`.
- **Third live run:** limit raised to 22 by the owner, 22 used. 9 of 9 checks passed with the fixes, 2.5 to 3.6 s per action; steps done by the builder with the owner's agreement: `docs/evidence/s7-t06-live-20261231-run-085be569e5db/README.md`.
- **Not done:** staging.

### 2026-12-31 — S7-T03 verified: watching a real desktop
- **Affected tasks:** S7-T03 moves IMPLEMENTED — UNVERIFIED to VERIFIED on the owner's decision; count 93 to 94 of 109 (Stage 7: 3 of 9). D2 updated.
- **Completed work:** a live test for one machine and its offline rehearsal (4 passed); evidence `docs/evidence/s7-t03-live-run-rehearsal-2026-12-31.md`.
- **Owner's approval (2026-12-31):** `MAX_PROVISIONS` raised from 18 to 19, for one live screen run.
- **Live run (2026-12-31, started by the owner):** all ten checks passed on one real machine; ledger 18 to 19; evidence `docs/evidence/s7-t03-live-20261231-run-2574dbcee81b/`.
- **Not done:** staging (desktops are off there).

### 2026-12-30 — S7-T03 watching an agent's screen, and the full-screen agent panel (offline)
- **Affected tasks:** S7-T03 moves NOT STARTED to IMPLEMENTED — UNVERIFIED; the count of verified tasks is unchanged (93 of 109).
- **Change:** owners and members see a new picture of a working desktop about every 3 seconds; nothing is recorded; the agent goes first. The panel follows the owner's drawing: info, screen, chat with any agent, arrows with a slide. No migration, no new dependency or setting.
- **Evidence:** `docs/evidence/s7-t03-live-screen-offline-2026-12-30.md`.
- **Not done:** the live run (one real machine, limit 18 of 18 used), staging.

### 2026-12-30 — S4-T17 the live run is prepared and rehearsed (offline)
- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED).
- **Change:** after an approval the worker performs exactly the approved action itself; the model is no longer asked to name the same pixel again.
- **Evidence:** `docs/evidence/s4-t17-live-run-rehearsal-2026-12-30.md` (scripted model and desktop; no call to E2B or a model).
- **Next, each with its own approval:** the model check without a machine; one more machine in the limit (18 of 18 used); the live run.

### 2026-12-30 — S4-T17 the desktop image is built; browser policy put in force
- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED).
- **Change:** the desktop shows only the page, exactly on the screen; the browser policy is written where the shipped browser reads it (by its source, it was not in force before; not measured) and every build checks both.
- **Evidence:** `docs/evidence/s4-t17-desktop-image-2026-12-30.md`.
- **Not done:** the live run with a vision model; a new build of `nexoro-browser`, which still has the old folder.

### 2026-12-30 — S4-T17 the approver sees the waiting screen (offline)
- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED); no longer parked. Design D1 to D4 approved by the owner.
- **Change:** encrypted screen view from worker to API, owner-only route, approval card with the click marked, click and text in the desktop driver. Off unless two settings are set; no migration, no new dependency.
- **Evidence:** `docs/evidence/s4-t17-screen-view-offline-2026-12-30.md`.
- **Not done:** the desktop image build, a live run with a vision model, staging.

### 2026-12-30 — S7-T01 verified: two agents on their own real desktops
- **Affected tasks:** S7-T01 moves IN PROGRESS to VERIFIED on the owner's decision; count 92 to 93 of 109 (Stage 7: 2 of 9). D2 updated. The Stage 8 summary row, left at 2 of 9, corrected to 5 of 10.
- **Change:** a task with a `computer.*` tool gets a new machine recorded as its agent's desktop; desktop image; off by default; no new migration.
- **Evidence:** `docs/evidence/S7-T01.md`.
- **Not done:** desktops on hosted staging, stops and health failures on a real machine, click and type (S4-T17).

### 2026-12-26 — S8-T08 verified at staging scope; automated backups split off as S8-T10
- **Affected tasks:** S8-T08 moves NOT STARTED to VERIFIED on the owner's decision, with "automated" backups moved to the new S8-T10 (NOT STARTED); count 91 of 108 to 92 of 109 (Stage 8: 5 of 10).
- **Change (commits `9abf228`, `b1341fe`, `7f4b719`):** command-line tools for the restore, the load run and the key check, with tests; no migration, no product code change.
- **Evidence:** `docs/evidence/S8-T08.md`, Parts 3 to 5.
- **Not done:** automated backups (S8-T10), two workers on hosted staging, the re-lock tool.

### 2026-12-26 — S8-T05 verified: failure, worker and queue alerts forced on hosted staging
- **Affected tasks:** S8-T05 moves NOT STARTED to VERIFIED on the owner's decision; count 90 to 91 of 108 (Stage 8: 4 of 9).
- **Change (commit `8f718c0`):** the worker signals Healthchecks.io after each pass; three optional `NEXORO_ALERT_*_URL` settings; no migration.
- **Evidence:** `docs/evidence/S8-T05.md`. Failure and worker emails received; the queue failure signal recorded, its email not yet confirmed.
- **Not done:** API and website uptime; the full backend suite was not run.

### 2026-12-26 — S8-T09 verified: a chat goal delegated, answered and emailed after approval on hosted staging
- **Affected tasks:** S8-T09 moves IN PROGRESS to VERIFIED on the owner's decision; count 89 to 90 of 108 (Stage 8: 3 of 9).
- **Evidence:** `docs/evidence/S8-T09.md`. One successful run per workflow; three earlier chat runs failed on token settings, since corrected.
- **Change:** "Email this" (`d16ec67`), worker logs its token limits (`f3cd1c4`), lighter mailbox list (`35afda5`), task page opens without file storage (`06305ad`).
- **Not done:** rejection, expiry and an uncertain send on the hosted stack; clean-up of the model key on the worker.

### 2026-12-25 — S8-T09 started: inbound email to approved, sent reply done on hosted staging
- **Affected tasks:** S8-T09 moves NOT STARTED to IN PROGRESS, workflow 2 ticked; counts unchanged (89 of 108).
- **Evidence:** `docs/evidence/S8-T09.md`. Workflow 1 (from chat) is open and needs an owner decision.

### 2026-12-08 — S8-T07 worker discovery built and run end to end offline (status stays IN PROGRESS)
- **Affected tasks:** S8-T07 stays IN PROGRESS; counts unchanged (87 of 108).
- **Change:** migration `dp1_0001` (commit `e3f5dfe`), worker source `NEXORO_DISPATCH_SOURCE=database`, both create routes enrol the client, retry route; route-list test fixed (`978ce95`). Owner approved D1-D4.
- **Evidence:** `docs/evidence/S8-T07.md`: on a throwaway PostgreSQL, an invited client's task completes on a worker that was never restarted. Full backend suite 6473 passed.
- **Found and fixed offline:** gap F, a client's model allowance was configuration. Owner chose a platform default: `NEXORO_MODEL_DEFAULT_ALLOWED` (an explicit per-client entry still wins; unset keeps default deny; not set in `render.yaml`). The end-to-end run now grants nothing by hand.
- **Not done:** real Supabase or email, applying `dp1_0001` to any real database, the redirect URL, the criterion itself.

### 2026-12-08 — S8-T07 started: invite by email built offline (status IN PROGRESS)
- **Affected tasks:** S8-T07 moves NOT STARTED to IN PROGRESS; counts unchanged (87 of 108).
- **Decisions (owner):** invitations through Supabase's invite email; the service-role key held by the API only; custom SMTP (owner picks the vendor); worker discovery through a staff-managed table.
- **Change (commit `6aafae4`):** `POST /api/v1/admin/tenants/invite`, `app/admin/invites.py`, `SUPABASE_SERVICE_ROLE_KEY` and `INVITE_REDIRECT_URL` on the API service only, Studio email field, `/accept-invite`.
- **Evidence:** 51 focused backend tests (stand-in Supabase transport) and 172 frontend tests, lint, typecheck, format and build pass. The full backend suite was not re-run.
- **Not proven or done:** no real Supabase call (endpoint and `email_exists` answer unverified); no SMTP set up; no key created; the dispatch-targets table and service-user function are unbuilt; no end-to-end run; per-address invite rate limit skipped.

### 2026-12-07 — S8-T06 security checks run and closure list written (status unchanged)
- **Affected tasks:** S8-T06 stays IN PROGRESS; counts unchanged (87 of 108).
- **Evidence:** `docs/evidence/S8-T06.md` (commit `a8ae72b`): history-wide secret scan, client-bundle check, frontend source and dependency audit (all PASS within their stated limits). Shapes-only scan, not an entropy scan; one local build; Python audit not run.
- **Not done:** the closure list's open lines need owner decisions (close, accept with expiry, or schedule); no independent human review; RG1 and RG2 stay closed.

### 2026-12-25 — S8-T07 VERIFIED on staging (owner decision)
- **Affected tasks:** S8-T07 moves IN PROGRESS to VERIFIED; count 88 to 89 of 108 (Stage 8: 2 of 9).
- **Basis:** `docs/evidence/S8-T07.md`: invite from Studio, email, `/accept-invite`, sign-in and two completed Lead Agent tasks on hosted staging with the built-in email sender; invite key header fix (`92038d5`); model tier configuration for the `worker` tier.
- **Not done (stays open):** custom SMTP and delivery to arbitrary addresses, invite resend, invite rate limit, answer-time measurement, removing the model key from the worker, push of the local commits.

### 2026-12-25 — S8-T04 VERIFIED on staging (owner decision)
- **Affected tasks:** S8-T04 moves IN PROGRESS to VERIFIED; count 87 to 88 of 108 (Stage 8: 1 of 9).
- **Basis:** `docs/evidence/S8-T04.md`: three hosted services, migrations through `pl1_0001`, a per-environment hook policy, the first platform admin (`app.db.seed_admin`) and the demo tenant, the read-only `check`, the `tenant-data` isolation check and one completed `task` run with a real model answer.
- **Not done (stays open):** push of the local commits; removing the model key from the worker; S8-T05, T06 (full-bundle scan), T08; viewer-write refusal on staging (B2).

### 2026-12-07 — S8-T04 hosting choices approved (status unchanged)
- **Affected tasks:** S8-T04 stays IN PROGRESS; counts unchanged (87 of 108).
- **Decisions (owner, all five as recommended):** public reachability for STAGING only with synthetic data; Render `starter` for three services; region Singapore with the latency to Mumbai measured; the frontend on Render; no model provider for the first run. Recorded in `docs/DECISIONS.md`; commit `564b766`.
- **Change:** `render.yaml` gained `nexoro-staging-web` (Node 24, public `NEXT_PUBLIC_*` values only); a test keeps the frontend service free of non-public values and of the local-development sign-in mode.
- **Not authorised or done:** applying the blueprint, entering any secret, any billable model call (one `task` run needs its own approval), production deployment. Unconfirmed: Render's Singapore price, the worker fitting in 512 MB, and Supabase staging accepting Render's connections.

### 2026-12-07 — Branch pushed to a backup remote (status unchanged)
- **Affected tasks:** none; counts unchanged (87 of 108).
- **Change:** `prototype/investor-preview` was pushed by the owner to a private GitHub repository (`origin`, named `Nexoro-backup`), tip `7cc8a2e`. Local and remote are identical (0 ahead, 0 behind). Only that branch is on the remote.
- **Note:** a first attempt to a different GitHub repository failed ("the receiving end does not support this repository's hash algorithm"): that repository used the SHA-256 object format and this project uses SHA-1. Nothing was sent. The tracker and evidence files cite SHA-1 commit ids, so the project was not converted.
- **Not done:** no CI, no branch protection, no deployment; the remote is a backup only.

### 2026-12-07 — S4-T11 screen run in a browser (status unchanged)
- **Affected tasks:** S4-T11 stays VERIFIED; its note no longer says the screen was never run. Counts unchanged (87 of 108).
- **Change:** `tools/dev_stack.py` gained `--fake-mail` and `--demo-unresolved-draft`; `tools/fake_mail.py` gained an Agent Identity stand-in. Local only.
- **Evidence:** run by hand in the built frontend as the seeded owner: the unresolved draft listed, the lookup found one candidate (read-only), the confirm recorded it with 'Nothing was sent', and the section was gone after reload. No console errors.
- **Not proven:** a real Agent Identity lookup on a live mailbox; `dl2_0001` on the dev database; `not_found` and `ambiguous` in the browser.

### 2026-12-07 — S8-T04 offline deployment artifacts prepared (status unchanged)
- **Affected tasks:** S8-T04 stays IN PROGRESS; counts unchanged (87 of 108).
- **Change:** commit `32fb746`: Dockerfile, `.dockerignore`, Render blueprint, deployment guide, 5 offline tests. No secret in any file; the tests tie every variable name to the code.
- **Not done / not proven:** nothing built, applied or deployed; the guide lists the owner's open decisions and the hosted smoke steps. Variables for models, sandboxes and Gmail are listed as add-when-wanted.

### 2026-12-07 — Full test suites green; trigger-tag model and stale tests fixed
- **Affected tasks:** none change status (87 of 108); D6 resolved. Supports S1-T06 and S1-T15 evidence.
- **Change:** `rl1_0001` emits `CREATE TRIGGER` and `DROP TRIGGER`, which the T9 firing-tag model did not cover; both added to `MIGRATION_TAGS_BY_MAJOR[17]` and `DROP_TAGS` (commit `bdb7939`). Fifteen stale test expectations corrected in eight test files (commit `05f8137`); no product code changed.
- **Evidence:** full backend suite 6,428 passed, 72 skipped, 0 failed (57m44s; the skips are live PostgreSQL tests that need `NEXORO_LOCAL_PG_URL`); frontend `vitest run` 20 files, 169 tests passed. Frontend lint, typecheck, `format:check` and production build also passed (exit 0; the build generated 19 static pages); the build was local only, not deployed.
- **Not done:** nothing pushed; scratch files in `backend/` still untracked (D3).

### 2026-12-06 — S5-T02 verified at local scope
- **Affected tasks:** S5-T02 VERIFIED; Stage 5 now 2 of 11, total 68 of 108.
- **Evidence:** `docs/evidence/S5-T02.md`. Migration `ad1_0001` (throwaway databases only); 7 real-PostgreSQL tests, HTTP check 8 of 8, local browser create-then-sign-in-as-owner. Not applied to the development database.

### 2026-12-06 — S5-T01 verified at local scope
- **Affected tasks:** S5-T01 VERIFIED; Stage 5 now 1 of 11, total 67 of 108.
- **Evidence:** `docs/evidence/S5-T01.md`. Real PostgreSQL stack HTTP check 8 of 8; local browser staff, client and signed-out runs; 148 frontend tests. Local scope only.

### 2026-12-05 — mailbox move is one locked database function
- **Affected tasks:** S6-T10 (status unchanged); counts unchanged.
- **Change:** `rl1_0001` rewritten (throwaway databases only): `nexoro_auth.relink_mailbox`, single-use claim bound to the
  old connection, owner rows locked. Replaces the two entries below on enforcement and the stale-snapshot note.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. 0 failed; offline only, not live.

### 2026-12-05 — mailbox move: signed owner authorisation, audit, catalog snapshot
- **Affected tasks:** S6-T10 (status unchanged); counts unchanged.
- **Change:** `rl1_0001` (throwaway databases only); catalog snapshot reconciled through `rl1_0001`, triggers added.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. Not live.

### 2026-12-05 — mailbox move enforced by the database
- **Affected tasks:** S6-T10 (status unchanged); counts unchanged.
- **Change:** `rl1_0001` (not applied anywhere but throwaway databases) now adds two triggers.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. Catalog golden snapshot is stale and not updated. Not live.

### 2026-12-05 — fixed: a mailbox can be re-added after disconnect
- **Affected tasks:** S6-T10 (status unchanged); counts unchanged.
- **Change:** migration `rl1_0001`; not applied to any existing database.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. 391 + 42 tests; fake-Google dry run 0 failed. Not live.

### 2026-12-05 — fixed: a send with an unclear result is not offered again
- **Affected tasks:** S6-T07 (status unchanged); counts unchanged.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. 501 affected tests; fake-Google dry run 50 checks. Not live.

### 2026-12-05 — S6-T07 restricted launcher and fake-Google dry run
- **Affected tasks:** S6-T07 and S6-T10 (statuses unchanged); counts unchanged.
- **Evidence:** `docs/evidence/S6-T07-dry-run.md`. Fake provider; Google not contacted; live run not approved.
- **Found:** after an unclear send the app asks to send again; a mailbox cannot be re-added after disconnect (409).

### 2026-12-05 — S6-T02 accepted by the owner
- **Affected tasks:** S6-T02 (IMPLEMENTED — UNVERIFIED → VERIFIED, local scope); NEXT ACTION; counts.
- **Decision:** in-app notifications are enough for the dashboard. No email, push or read state. Evidence: E49, E53.

### 2026-12-05 — S6-T01 verified with two real accounts
- **Affected tasks:** S6-T01 (IMPLEMENTED — UNVERIFIED → VERIFIED, local scope); NEXT ACTION; counts.
- **Evidence:** `docs/evidence/S6-T01.md`, "Run 2 result".

### 2026-12-05 — S6-T10 refused-refresh recording
- **Completed work:** migration `rr1_0001` and the code that records and shows a refused sign-in refresh. Approved for the file, code and disposable databases only.
- **Affected tasks:** S6-T10 (stays IMPLEMENTED — UNVERIFIED); NEXT ACTION; counts unchanged.
- **Not done:** `rr1_0001` is not applied to the dev or production database; no live Google call; uncommitted.

### 2026-12-05 — Stage 6: Google account safety and full-request search

Reconnect refuses a different Google account; disconnect no longer ends a possibly shared grant; history searches and
shows the whole chat request. Showing a refused refresh from sync, reconciliation or rotation waits for an approved
migration. Offline tests only; no live call, migration or commit.

### 2026-12-05 — Stage 6: final local implementation pass

History searches and pages through all requests (S6-T08 VERIFIED, local). Customer workflow and two-customer check
repeated on a local production build. Integration gaps reviewed; three need a migration or a product decision and
were not made. S6-T01, T02, T07 and T10 stay open. No live call, migration or commit.

### 2026-12-05 — S6-T01: two-customer check on a local production build

Disposable accounts and a stand-in sign-in: sign-in, expiry, sign-out, failed sign-out, account switching, Back/Forward
and cross-workspace refusal passed. No real account or provider. S6-T01 stays IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — S6-T01: closure check prepared, blocked

The two-customer checklist was wrong and is replaced. A real check needs two existing accounts in two throwaway
workspaces; the local stack seeds one. Nothing was launched. S6-T01 stays IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — S6-T01: sign-out and caching faults fixed

A late token refresh could sign a signed-out account back in, a failed sign-out looked successful, and downloads could
be cached. All fixed with focused tests (fake provider, throwaway database). No browser, production or real-account
check. S6-T01 stays IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — S6-T01: expiry fault fixed, real-account checklist

A session that ended during some actions left the customer's page up; the API client now loads the sign-in page.
Offline tests only. S6-T01 stays IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — S6-T07: browser tools traced, chat edit checked

`browser.click` and `browser.type` cannot perform a computer action and stay unblocked. Chat edit and approve passed in
a local browser (fake provider, nothing sent). S6-T07 stays IMPLEMENTED — UNVERIFIED: no real action has been approved
and run.

### 2026-12-05 — S6-T07: execution guard and edited-reply browser check

An already approved computer action could still run; the executor now refuses it. Edit, then approve by the same
owner, verified in a local browser (fake provider, nothing sent). S6-T07 stays IMPLEMENTED — UNVERIFIED: no real
action has been approved and run.

### 2026-12-05 — S6-T07: final hardening

The computer-action block moved into the approval service. Owner decided that an owner may approve their own edit;
the editor is now recorded on the new version's approval event, without a migration. Offline tests only. S6-T07 stays
IMPLEMENTED — UNVERIFIED.

### 2026-12-05 — S6-T07: policy consistency pass

The general approval route now refuses computer actions (rejection still works); offline tests only. Whether an owner
may approve a reply they edited is not settled by any document: reported to the owner, nothing changed. S6-T07 stays
IMPLEMENTED — UNVERIFIED.

### 2026-12-05 — S6-T07: approval permissions and editing

Closed a route that approved an email without its review checks; added task, account, state and decision history to
the inbox. No migration. Local and fake only. S6-T07 stays IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — Stage 6: OAuth safety fixes and minimum notifications

Callback code kept out of the web request log; refused refresh shown without changing stored state; reconnect also
for an active connection; in-app notifications on the dashboard. No migration. Local and fake only. S6-T02 and
S6-T10 stay IMPLEMENTED — UNVERIFIED; counts unchanged.

### 2026-12-05 — Stage 6: OAuth integration gap

- **Affected tasks:** S6-T09 (→ VERIFIED, local scope); S6-T10 (IN PROGRESS → IMPLEMENTED — UNVERIFIED); S6-T02 unchanged; evidence E50, E51; NEXT ACTION; counts.
- **Completed work:** OAuth callback page, connect and reconnect; provider revocation recorded as confirmed or unconfirmed.
- **Evidence gaps:** fake provider only; callback code in web logs; refused refresh token not expired.

### 2026-12-05 — Stage 6 Group 2: integrations (offline)

- **Affected tasks:** S6-T10 (stays IN PROGRESS); evidence E51; NEXT ACTION.
- **Completed work:** integrations page for key-based accounts on the existing connection API.
- **Evidence gaps:** no OAuth connect or reauthorise; fake provider only; nothing live.

### 2026-12-05 — Stage 6 Group 2: usage

- **Affected tasks:** S6-T09 (NOT STARTED → IMPLEMENTED — UNVERIFIED); evidence E50; NEXT ACTION.
- **Completed work:** customer usage page on the existing usage API.
- **Evidence gaps:** no price list, so no spend; scripted token counts.

### 2026-12-05 — Stage 6 Group 2: dashboard

- **Affected tasks:** S6-T02 (stays IMPLEMENTED — UNVERIFIED); evidence E49; NEXT ACTION.
- **Completed work:** active tasks, recent tasks and approvals waiting on the workspace home.
- **Evidence gaps:** no notifications feature; scripted model; seeded approval.

### 2026-12-05 — Stage 6 Group 1: results and history

- **Affected tasks:** S6-T08 (stays IMPLEMENTED — UNVERIFIED); evidence E48; NEXT ACTION.
- **Evidence gaps:** search reaches only recent tasks; owner decision on sufficiency pending.

### 2026-12-05 — Stage 6 Group 1: sign-in and tenant isolation

- **Affected tasks:** S6-T01 (stays IMPLEMENTED — UNVERIFIED); evidence E47.
- **Completed work:** fixed an unusable sign-in screen after logout, and cached pages of a signed-out customer reappearing briefly on Back.
- **Evidence gaps:** the real-user check of expiry and isolation.

### 2026-12-05 — Stage 6 Group 1: attachments and generated files

- **Affected tasks:** S6-T11 (IMPLEMENTED — UNVERIFIED → VERIFIED, scripted scope), S6-T12 (IN PROGRESS → VERIFIED, local scope); evidence E45, E46; counts.
- **Evidence gaps:** no live model; no hosted file storage.

### 2026-12-05 — Stage 6 Group 1: team view and agent pages

- **Affected tasks:** S6-T04, S6-T05 (IMPLEMENTED — UNVERIFIED → VERIFIED, local browser scope); evidence E43, E44; counts.
- **Evidence gaps:** local scripted stack only; approval-waiting badge and connected identity not shown in a browser.

### 2026-12-05 — Real sign-in checked locally

- **Affected tasks:** S6-T01 (stays IMPLEMENTED — UNVERIFIED); evidence E42.
- **Status changes:** none.
- **Evidence gaps:** expiry, second tenant; no hosted workspace. The Supabase logout call added afterwards is mock-tested only.

### 2026-12-05 — Customer application journey completed locally

- **Affected tasks:** S6-T07 and S6-T08 (NOT STARTED → IMPLEMENTED — UNVERIFIED); NEXT ACTION; evidence E41.
- **Completed work:** approval inbox, shared workspace navigation, chat links to details and approvals, produced files on task detail, history search.
- **Status changes:** as above; verified count unchanged.
- **Blockers:** hosted sign-in unverified.
- **Evidence gaps:** scripted model; approvals seeded; full suite not run.

### 2026-12-05 — S4-T17 session kept across the approval pause (offline)

- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED).
- **Completed work:** parked sessions, approval bound to the session, `computer_session_lost` fail-closed path, release by the worker sweep.
- **Evidence:** E40.
- **Status changes:** none.
- **Blockers:** the approver cannot see the screen; no real environment behind `computer`; real-model run needs approval.
- **Evidence gaps:** offline only; single process; real sandbox idle behaviour unknown; full suite not run.

### 2026-12-05 — S4-T17 approval gate for click and type (offline)

- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED).
- **Completed work:** screen-bound, single-use owner approval; fresh screen check before execution; stale approvals revoked; one approved action per step.
- **Evidence:** E39.
- **Status changes:** none.
- **Decisions:** owner: no screenshot bytes are stored; no screen history.
- **Blockers:** no environment that survives the approval pause; the approver cannot see the screen; real-model run needs approval.
- **Evidence gaps:** offline only; screen approval not run on PostgreSQL; full suite not run.

### 2026-12-05 — S4-T17 screen image to model (offline); S4-T19 paused

- **Affected tasks:** S4-T17 (stays IMPLEMENTED — UNVERIFIED); S4-T19a and S4-T19b paused indefinitely by the owner, statuses unchanged.
- **Completed work:** image input in the model contract and both adapters; validated PNG screenshots up to 1280x800; clicks and typing need an observed screen and clicks must fall inside it; only the newest screen stays in the conversation; the task stores hash, size and actions, not the image.
- **Evidence:** E38.
- **Status changes:** none.
- **Blockers:** no real environment backend (S7-T01 or a narrower one, not decided); screenshot retention not decided; `computer.click` does not require approval; real-model run needs approval.
- **Evidence gaps:** offline only; PostgreSQL tests and the full suite not run.

### 2026-12-04 — S4-T19 split; S4-T19a inbound phone MOCK-VERIFIED (offline)

- **Affected tasks:** S4-T19 (NOT STARTED, split) → S4-T19a (MOCK-VERIFIED) and S4-T19b (BLOCKED).
- **Original criterion, kept verbatim:** "- [ ] An agent has a provider number; inbound and outbound calls or texts pass the same guards." (evidence required: live run). It is not met and not marked verified. Texts are not covered by either half: the provider offers no SMS today and the owner left SMS out of the inbound scope.
- **Reason for the split:** inbound can be built on documented behaviour; controlled outbound depends on an unverified own-agent WebSocket path and permissions.
- **Completed work:** `agentidentity_phone` connector, owner-only number operations with release approval, call records and one Lead-routed follow-up task per call, migration `ph1_0001`.
- **Evidence:** E37.
- **Status changes:** S4-T19a and S4-T19b. Stage 4 total 22 → 23, overall total 107 → 108; verified counts unchanged (19; 58).
- **Decisions:** market US/Canada; Agent Identity first; inbound default `auto_reject`; every outbound call needs the owner's approval.
- **Blockers:** live run needs a separately approved packet; none approved.
- **Evidence gaps:** provider request and event shapes are unconfirmed against a live account; the full backend suite was not run; D6's stale test still fails.

### 2026-12-04 — Shared channel foundation and S4-T20 Slack adapter (offline)

- **Affected tasks:** S4-T20 (NOT STARTED → IMPLEMENTED — UNVERIFIED). The shared foundation is not a tracker task.
- **Completed work:** channel kinds `chat` and `phone` (migration `ck1_0001`); a neutral signed webhook; owner adoption of a workspace; Slack adapter with owner-supplied bot token and signing secret; validation errors no longer repeat the submitted body; review wording made neutral.
- **Evidence:** E36.
- **Status changes:** S4-T20 only. Verified counts unchanged (58 of 107).
- **Decisions:** Slack, with each client's own app.
- **Blockers:** live run needs a real Slack app and workspace, a public HTTPS endpoint, and the migration on the target database; none approved.
- **Evidence gaps:** nothing was run against Slack; the review screens were not opened in a browser; the full backend suite was not run.

### 2026-12-03 — S3-T16 VERIFIED (live run), Stage 3 complete

- **Affected tasks:** S3-T16 (IMPLEMENTED — UNVERIFIED → VERIFIED); D2; counts; NEXT ACTION.
- **Completed work:** harness corrections and approved readiness changes (verdict logic, two sandboxes alive together with positive controls, cleanup, preflight, three documented variable names, a credential-folder count, limit 11 → 13 → 15); two live runs by the owner. Run 255dc95ff375 failed item 1; run aa7f9b15935f passed all seven.
- **Evidence:** E35 (and E34 for the offline preparation).
- **Status changes:** S3-T16 → VERIFIED. Stage 3: 17 → 18 of 18; overall 57 → 58 of 107.
- **Decisions:** recorded at the owner's direction with the limits in S3-T16's Notes.
- **Blockers:** none for this task.
- **Evidence gaps:** see S3-T16 Notes.

### 2026-12-03 — S3-T16 offline preparation (status unchanged)

- **Affected tasks:** S3-T16 (stays IMPLEMENTED — UNVERIFIED); evidence E34. S4-T17 assessed read-only the day before (no change).
- **Completed work:** per-item verdicts, a content search for stale downloads, a download-fixture check, per-run result files; the 2026-11-24 event log copied into `docs/evidence`.
- **Evidence:** E34.
- **Status changes:** none. Counts unchanged (Stage 3: 17 of 18; overall 57 of 107).
- **Decisions needed:** E2B capacity (D2); whether named provider-set variables count as non-credentials.
- **Blockers:** D2 and owner approval for a live run.
- **Evidence gaps:** all seven items as one live run's evidence.

### 2026-12-02 — S4-T11 VERIFIED (offline): owner reconciliation of unresolved drafts

- **Affected tasks:** S4-T11 (NOT STARTED → VERIFIED); evidence E33; NEXT ACTION; counts.
- **Completed work:** unresolved list (ended attempts only), owner-only lookup and confirm routes with the task taken from the ledger row, replies-page section, migration `dl2_0001` for who confirmed and when. Test expectations updated for the new head and routes; the catalog golden rewritten after review (it had never recorded `channel_drafts`).
- **Evidence:** E33.
- **Status changes:** S4-T11 → VERIFIED. Stage 4: 18 → 19 of 22; overall 56 → 57 of 107.
- **Decisions:** no "nothing was created" action; `not_found` and `ambiguous` stay unresolved.
- **Blockers:** none for the task; dev-database migration, browser check and commit await approval.
- **Evidence gaps:** see S4-T11 Notes.

### 2026-12-02 — Milestone 3 closed: S4-T15 VERIFIED — local-mock scope

- **Affected tasks:** S4-T15 (IMPLEMENTED — UNVERIFIED → VERIFIED — local-mock scope; criterion and evidence requirement re-scoped); Milestone 3; NEXT ACTION; counts.
- **Completed work:** 6 PostgreSQL tests from delivery to one approved send against the existing mock, with a guard that fails any real provider call; no application code or dependency changed.
- **Evidence:** E32.
- **Status changes:** S4-T15 → VERIFIED — local-mock scope. Stage 4: 17 → 18 of 22; overall 55 → 56 of 107. Milestone 3 complete at these scopes.
- **Decisions:** the owner accepted the local mock for both halves of S4-T15 (an exception to the evidence rules above, as for S4-T14).
- **Blockers:** none.
- **Evidence gaps (untested):** live AgentMail delivery and provider behaviour; live Google; real-model delegation on real E2B.

### 2026-12-02 — Milestone 3: S4-T14 VERIFIED — local-mock scope (owner decision)

- **Affected tasks:** S4-T14 (IMPLEMENTED — UNVERIFIED → VERIFIED — local-mock scope); its criterion and evidence requirement re-scoped; NEXT ACTION; counts. Supersedes the "real confirmation still required" entry below.
- **Completed work:** none beyond the Tier 1 mock tests already recorded.
- **Evidence:** E31 and `docs/evidence/milestone3-s4-t14-tier1-mock-2026-12-02.md`.
- **Status changes:** S4-T14 → VERIFIED — local-mock scope. Stage 4: 16 → 17 of 22; overall 54 → 55 of 107.
- **Decisions:** the owner accepted the local mock as the acceptance scope for this milestone. This is an exception to the evidence rules above (an offline test does not by itself prove a live workflow): it verifies Nexoro's code against a double, not live Google.
- **Blockers:** none for S4-T14 at this scope.
- **Evidence gaps (untested):** real OAuth, live Gmail API behaviour, Pub/Sub, production-builder wiring, model execution.

### 2026-12-02 — Milestone 3: S4-T14 Tier 1 (local mock) passed; real confirmation still required

- **Affected tasks:** S4-T14 (stays IMPLEMENTED — UNVERIFIED; evidence added); evidence E31.
- **Completed work:** 6 PostgreSQL tests over the existing `FakeGmail` double through the real connector, adoption, sync, inbound worker, router and executor; no dependency and no application code changed.
- **Evidence:** E31.
- **Status changes:** none. Counts unchanged.
- **Decisions:** none. NEXT ACTION stays S4-T14 (the bounded real-Gmail confirmation, Path 1).
- **Blockers:** the owner's account, Google project, topic, consent and approval.
- **Evidence gaps:** real OAuth consent, real Gmail API behaviour, real `users.watch` and Pub/Sub, the production inbound-worker composition.

### 2026-12-01 — Milestone 3: S4-T16 VERIFIED (owner accepted the combined evidence)

- **Affected tasks:** S4-T16 (IMPLEMENTED — UNVERIFIED → VERIFIED); NEXT ACTION; counts.
- **Completed work:** Lead to browser-specialist delegation and the production `build_runtime` composition were proven on PostgreSQL with two tenants (scripted model, fake provider SDK; no composition gap, no application code changed). The owner chose Option A: accept S3-T17's real-model, real-E2B evidence together with that scripted delegation and production evidence.
- **Evidence:** E30 (sections 5, 8, 9) and S3-T17's E14 and E17. Not a single run: no real model has performed the Lead's delegation, and no real E2B sandbox has run under the delegated production hierarchy.
- **Status changes:** S4-T16 → VERIFIED. Stage 4: 15 → 16 of 22; overall 53 → 54 of 107. S3-T16 stays IMPLEMENTED — UNVERIFIED.
- **Decisions:** Option A accepted. NEXT ACTION is S4-T14, then S4-T15; both need owner approvals.
- **Blockers:** owner approvals and accounts for S4-T14 and S4-T15; D2 for any further E2B work.
- **Evidence gaps:** see S4-T16 Notes.

### 2026-12-01 — Milestone 3 (in progress): S4-T16 proven offline and on PostgreSQL; live steps await the owner

- **Affected tasks:** S4-T16 (stays IMPLEMENTED — UNVERIFIED; evidence and notes rewritten); S4-T14, S4-T15 (unchanged, packets prepared); NEXT ACTION; evidence E30.
- **Completed work:** analysed S3-T17 (real model, real E2B, browser tools only, in-memory repositories); added 14 tests (the last one through the production `build_runtime` composition), including the Lead to browser-specialist delegation path offline and on PostgreSQL (offline discrimination between a browser tool and a second registered tool, unregistered and out-of-scope tools refused, PostgreSQL persistence, tenant isolation); Gmail and AgentMail offline suites re-run: 122 passed; no application code changed.
- **Evidence:** E30.
- **Status changes:** none. Counts unchanged (53 of 107).
- **Decisions needed:** S4-T16 Option A or B; for S4-T14 the account, endpoint and read counts; for S4-T15 the account and whether the send half of its criterion is amended.
- **Blockers:** D2 (no E2B provision left), S3-T16 open, approvals.
- **Evidence gaps:** see S4-T16 Notes.

### 2026-12-01 — Milestone 2 COMPLETE: S4-T18 VERIFIED (live check passed)

- **Affected tasks:** S4-T18 (IMPLEMENTED — UNVERIFIED → VERIFIED); S4-T21 (stays VERIFIED); NEXT ACTION; evidence E29.
- **Completed work:** with the owner's explicit approval and a separate disposable key, ran the live check on a throwaway database behind a provider limiter that permits exactly one `GET /me`: connect (1 request), local revoke, a task needing the connection denied `connection_unusable`, no further request, credential gone, one `revoked` event, a denied execution row. The real Agent Identity connection and real dev database were never started or touched.
- **Evidence:** E29 (and E28 for the PostgreSQL proof).
- **Status changes:** S4-T18 → VERIFIED. Stage 4: 14 → 15 of 22; overall 52 → 53 of 107. Milestone 2: COMPLETE (S4-T21 re-confirmed VERIFIED, S4-T18 VERIFIED, evidence and tracker updated).
- **Decisions:** NEXT ACTION is S4-T16 (agent-facing browser connector). The E2B budget (D2, no provisions left) and S3-T16 sandbox isolation must be coordinated before any Milestone 3 live work.
- **Blockers:** none for the milestone; D2 blocks the next live E2B work.
- **Evidence gaps:** see the Notes of S4-T18 (in-flight calls are not cancelled; grants are not re-read after the first check).

### 2026-12-01 — Milestone 2 (in progress): S4-T18 proven on PostgreSQL; the live check is the remaining blocker

- **Affected tasks:** S4-T18 (stays IMPLEMENTED — UNVERIFIED; evidence and notes rewritten); S4-T21 (re-confirmed VERIFIED); NEXT ACTION; evidence E28.
- **Completed work:** pre-checked S4-T21's two safeguards (channel-level ownership: `EventOwner` and the database lease; blocked-event recovery: backoff, `requeue`, the scheduled re-drive); inspected S4-T18 (revocation is local and wipes the credential in the same transaction as its event; denied calls persist a row; the executor re-reads state each call; rotation is compare-and-set); added 10 PostgreSQL tests through the real executor and worker path with disposable tenants, agents, credentials and a recording provider double; no application code or migration was needed.
- **Evidence:** E28.
- **Status changes:** none. Milestone 2 stays IN PROGRESS.
- **Decisions:** the live check is deferred until the owner approves and provides a separate disposable Agent Identity key (the real connection is never revoked). NEXT ACTION stays S4-T18; S4-T16 follows only after Milestone 2 is complete. Coordinate the E2B budget (D2) and S3-T16 sandbox isolation before Milestone 3 live work.
- **Blockers:** the live check (owner approval and a disposable key).
- **Evidence gaps:** see the Notes of S4-T18 (in-flight calls are not cancelled; grants are not re-read after the first check).

### 2026-12-01 — Milestone 1 closed: the email edit (revise) route works on the production app

- **Affected tasks:** S6-T13 (notes: the edit route now works); S4-T13 (notes: the 503 limitation fixed); evidence E27; no status changes.
- **Completed work:** diagnosed the 503 (the production factory never passed `webhook_identities`, so the route always returned 503), wired it from `NEXORO_WEBHOOK_TARGETS` with the worker's identity rules, passed the variable to the API in the dev stack, added two PostgreSQL production-app tests, and verified the edit workflow in the browser on a disposable cluster: revise, new content hash, approval bound to the revised hash, old approval and old digest refused, rejection final, zero provider calls and zero sends. Analysis recorded: revise is not one transaction but is ordered so the old approval is unusable before a successor exists, and revise racing approve is safe in both orders.
- **Evidence:** E27.
- **Status changes:** none (S6-T06 and S6-T13 were already VERIFIED). Milestone 1's criteria are met: history, detail, results, draft review, approve or reject with the existing protections, audit history, edit with a new hash and approval, tenant isolation, and no extra send.
- **Decisions:** S4-T18 stays the NEXT ACTION. The verification used the disposable cluster `nexoro-it-pg-ik9s53qp` (port 53666), left running and not deleted.
- **Blockers:** none.
- **Evidence gaps:** `can_send` could not be false for the verification (a blocked proposal cannot be revised); the revision has no provider draft; inbound webhook routes become servable when the variable is set (signatures still verified).

### 2026-11-30 — Milestone 1: customer task history, task detail and email review audit (S6-T06, S6-T13 VERIFIED)

- **Affected tasks:** S6-T06 (IN PROGRESS → VERIFIED); S6-T13 (NOT STARTED → VERIFIED); evidence E26; S6-T07 unchanged (NOT STARTED).
- **Completed work:** frontend only, on the existing backend: a task history page, a task detail page (result, steps, activity, related emails following revisions), and an audit history panel on the email review page; plus a pure display module with 14 tests and 6 backend HTTP tests for authorization, tenant isolation, approval, rejection, content-hash binding and duplicate clicks. Found and fixed in the browser run: internal tasks showed as rows; the task-to-email link missed revisions.
- **Evidence:** E26 (and E25 for the owner's live approve and reject in the review screen).
- **Status changes:** S6-T06 and S6-T13 → VERIFIED. Stage 6: 1 → 3 of 13; overall 50 → 52 of 107.
- **Decisions:** no new send was made; S4-T18 stays the NEXT ACTION. A generic approval inbox (S6-T07) is not part of this milestone.
- **Blockers:** none.
- **Evidence gaps:** see the Notes of S6-T06 and S6-T13 (pure-logic frontend tests only, polling, the unwired `/revise` route).

### 2026-11-30 — S4-T13 VERIFIED: one human-approved real email sent, a rejected draft sent nothing

- **Affected tasks:** S4-T13 (IMPLEMENTED — UNVERIFIED → VERIFIED); NEXT ACTION; evidence E25.
- **Completed work:** the controlled live run on the local stack with the real Agent Identity provider and the real NVIDIA model: a guarded sync, the send skill and the send window opened with owner approval, Draft A generated and rejected by the owner, Draft B generated, revised with the owner's wording and approved by the owner, one authorized send (202, message id recorded), then cleanup. Found and fixed live: the proposal collector ignored owner-planned (`api` origin) draft tasks (13 tests); the driver's per-event proposal lookup now returns the latest proposal so revisions work.
- **Evidence:** E25 (live record, driver evidence, guard log, claim and authorization files, backup).
- **Status changes:** S4-T13 → VERIFIED. Stage 4: 13 → 14 of 22; overall 49 → 50 of 107.
- **Decisions:** the next action is S4-T18 (revocation through the real execution boundary). The owner confirmed receipt of the email; no provider read-back was made.
- **Blockers:** none.
- **Evidence gaps:** see the Notes of S4-T13 (no `mail.sent` read-back, provider idempotency unproven, `/revise` route unwired on the production app).

### 2026-11-30 — S4-T21 VERIFIED: a new email became one pending task with no manual action

- **Affected tasks:** S4-T21 (IMPLEMENTED — UNVERIFIED → VERIFIED); NEXT ACTION; evidence E24.
- **Completed work:** after three live runs that found no new mail (the test email had not reached Agent Identity: an unfiltered events read showed nothing newer), a fresh email arrived. One dev-stack process with `NEXORO_MAILBOX_PULL_SECONDS=8`, the viewer-only service user, and a guard (12 reads, 0 draft POSTs, 0 model calls) pulled it, stored exactly one event and planned exactly one pending connector task; the second pull created nothing. `tools/dev_stack.py` now passes the two S4-T21 variables to the worker and drives the inbound worker (both only when set).
- **Evidence:** E24.
- **Status changes:** S4-T21 → VERIFIED. Stage 4: 12 → 13 of 22; overall 48 → 49 of 107.
- **Decisions:** the next action is S4-T13 (human-approved send). The task stays unassigned and unrun; the service user created for the test remains in the dev database.
- **Blockers:** none.
- **Evidence gaps:** see the Notes of S4-T21.

### 2026-11-30 — S4-T21 built offline with a viewer-only identity; database role gap recorded as S1-T15

- **Affected tasks:** S4-T21 (NOT STARTED → IMPLEMENTED — UNVERIFIED); S1-T15 (new); NEXT ACTION.
- **Completed work:** a scheduled mailbox pull and planner pass (`MailboxAutomation`, off by default, `NEXORO_MAILBOX_PULL_SECONDS`) for the worker's viewer-only service identity, through three narrow service-only paths (`pull_for_service`, `create_pending_for_connector`, read-only `agent_tools_for_service`) with offline and throwaway-PostgreSQL tests. The identity was not promoted and no schema, policy or migration changed. PostgreSQL showed the database enforces tenants and event immutability but not roles; recorded as S1-T15.
- **Evidence:** the three test files named in S4-T21 (offline and throwaway cluster only; nothing live).
- **Status changes:** S4-T21 NOT STARTED → IMPLEMENTED — UNVERIFIED. Total tasks 106 → 107 (S1-T15 added); verified stays 48.
- **Decisions:** keep the identity viewer-only; add the read-only service read; defer database role enforcement.
- **Blockers:** none for the live demonstration beyond owner approval and a second viewer service user.
- **Evidence gaps:** see S4-T21 Notes.

### 2026-11-30 — S6-T03 VERIFIED: a real customer request through the Lead chat, answered by a specialist

- **Affected tasks:** S6-T03 (→ VERIFIED); NEXT ACTION; evidence E23.
- **Completed work:** one request typed in the client chat on the local dev stack (real NVIDIA NIM, guard: 12 inferences, 16,000 output tokens, no mailbox access) reached the Lead, which delegated to the Research Agent; the page showed live progress and a consolidated answer. Tasks, conversation messages and usage rows were read back from PostgreSQL. The preview tool's configured frontend pointed at an older checkout (`C:\Nexoro\frontend`, no login page); the worktree's frontend was run instead.
- **Evidence:** E23.
- **Status changes:** S6-T03 IMPLEMENTED — UNVERIFIED → VERIFIED. Stage 6: 0 → 1 of 13; overall 47 → 48 of 106.
- **Decisions:** the next action is S4-T21 (unattended sync). The 'partly covered (unverified)' flag is recorded as a limitation, not a new task.
- **Blockers:** none.
- **Evidence gaps:** see the Notes of S6-T03.

### 2026-11-30 — S4-T12 and S4-T12a VERIFIED: replay of the created draft shown live

- **Affected tasks:** S4-T12 (→ VERIFIED), S4-T12a (→ VERIFIED); NEXT ACTION; evidence E22.
- **Completed work:** one replay run on the scripted dev stack with the guard at 0 reads and 0 draft POSTs: a second task for the ORCHID-4471 email replayed the stored draft; the ledger row, draft count and original task were unchanged and nothing left the process. A checker bug (a tool-execution usage row counted as a model provider) was fixed and the saved evidence re-evaluated, without a second run.
- **Evidence:** E22 (with E21 for the real-model run).
- **Status changes:** S4-T12 IMPLEMENTED — UNVERIFIED → VERIFIED; S4-T12a IMPLEMENTED — UNVERIFIED → VERIFIED. Stage 4: 10 → 12 of 22; overall 45 → 47 of 106.
- **Decisions:** the next action is S6-T03 (the customer entry point with a real model), as recommended by the 2026-11-30 Stage 3/4 review.
- **Blockers:** none.
- **Evidence gaps:** see the Notes of S4-T12 and S4-T12a.

### 2026-11-30 — S4-T12 ran live: one real NVIDIA-written draft saved, nothing sent; S4-T12a added

- **Affected tasks:** S4-T12 (criteria 1–4, 6 and the draft/ledger part of 5 ticked; stays IMPLEMENTED — UNVERIFIED); S4-T12a (new); S2-T03, S2-T05, S2-T06, S2-T09 (stale 'planned, not yet run' wording removed, supplementary evidence added; no status change); NEXT ACTION; evidence E21.
- **Completed work:** after a 91 s read timeout on the first attempt (guard halted it, nothing drafted), a fresh copy of the ORCHID-4471 task ran with two real NVIDIA calls, created exactly one unsent draft and was verified against the provider (thread read, `mail.sent` read) and PostgreSQL: 33 of 33 checks. The NVIDIA adapter now logs the failure category, status and duration of a failed request (error codes unchanged); a guard (`tools/s4_t12_guard.py`) and a driver (`tools/s4_t12_live.py`) bound the live run; the replay check was prepared.
- **Evidence:** E21.
- **Status changes:** none. Counts: Stage 4 10 of 22 (S4-T12a added), overall 45 of 106.
- **Decisions:** the two owner emails were distinct (not duplicate ingestion). Replay for this draft is a stated S4-T12 criterion, so S4-T12 stays open until S4-T12a. The first failed task's key was spent, so the run used a copy under a new key.
- **Blockers:** none for S4-T12a.
- **Evidence gaps:** see S4-T12 Notes.

### 2026-11-29 — Stage 2 live session run once and passed; Stage 2 complete

- **Affected tasks:** S2-T03, S2-T05, S2-T06, S2-T09 (→ VERIFIED); S2-T07, S2-T08 (live confirmation added); NEXT ACTION; evidence E20.
- **Completed work:** the owner authorized one bounded session; it was run once with the prepared command. Three paid NVIDIA requests (nano, boss, and the worker child of a policy-controlled escalation), two injected nano failures with no request, 1,138 tokens, on a disposable PostgreSQL through the production worker and usage API. The saved JSON, the PostgreSQL rows and the API output were read back directly.
- **Evidence:** E20 (`docs/evidence/stage2-live-2026-11-29.md` and `.json`, `stage2-live-run-output-20261129-222930.txt`). Disposable cluster removed; paid-use flags were set only for that command; the E2B ledger is unchanged (11 of 11, no lock).
- **Status changes:** S2-T03, S2-T05, S2-T06, S2-T09: → VERIFIED. Stage 2: 6 → 10 of 10; overall 41 → 45 of 105 (the total became 106 on 2026-11-30 when S4-T12a was added).
- **Decisions:** the stored provider value is the route's label in this configuration; the escalation is validated as policy-controlled escalation with real worker inference, not as recovery from an NVIDIA outage; distinct tier capability is still a product decision (D5).
- **Blockers:** none for Stage 2. Open elsewhere: S3-T16, D1, D2, D5, D6.
- **Evidence gaps:** see each task's "Not proven" notes.

### 2026-11-29 — Stage 2 Phase A reconciliation complete; the live session is prepared, not run

- **Affected tasks:** S2-T03, S2-T04, S2-T05, S2-T06, S2-T07, S2-T08, S2-T09 (evidence and criteria); NEXT ACTION; D5, D6; evidence E18, E19.
- **Completed work:** every Stage 2 test file was run individually and mapped to the actual acceptance criteria. S2-T04's creation, assignment and enforcement paths were audited in the code. Two tests were added for genuine gaps (the usage API over PostgreSQL; a task keeps the ceiling of its pinned agent version). A live harness for one bounded NVIDIA session was written and proven offline with a fake provider.
- **Evidence:** E18 (Phase A), E19 (harness). No paid call, no E2B, no application code change.
- **Status changes:** S2-T04 IMPLEMENTED — UNVERIFIED → VERIFIED; S2-T07 → VERIFIED; S2-T08 → VERIFIED. S2-T03, S2-T05, S2-T06 stay IMPLEMENTED — UNVERIFIED (their offline criteria are now ticked; the real-provider criterion is open). S2-T09 stays IN PROGRESS. Stage 2: 3 → 6 of 10; overall 38 → 41 of 105.
- **Decisions:** the shared model across tiers is recorded as a product decision (D5), not a defect; the stale migration-order test is recorded as maintenance (D6) and was left untouched. The retry semantics for the planned escalation come from the real policy: the first failure is retried, the failure of attempt 2 escalates, so two injected nano failures are required.
- **Blockers:** owner approval for the live session.
- **Evidence gaps:** see each task's "Not proven" notes.

### 2026-11-29 — S3-T17 VERIFIED: a real model drove a real browser on real E2B (gate B2)

- **Affected tasks:** S3-T17 (IMPLEMENTED — UNVERIFIED → VERIFIED); NEXT ACTION; D2; evidence E17.
- **Completed work:** the owner ran gate B2 once in their own shell. The saved evidence was read directly (not the owner's summary) and scored against S3-T17's recorded criteria and the twelve Step B criteria. The first B2 attempt in the same window skipped itself because the E2B key had been cleared (and copied a Step A evidence file by mistake); it is kept as a non-run. A preflight-script flaw (`return` did not stop pasted lines) and a clipboard flaw in the key reload were found and fixed on the way; neither affected a run.
- **Evidence:** E17, folder `docs/evidence/b2-nim-e2b-20261129-205934/`. 14 of 14 checks PASS; exact answer; one sandbox, destroyed, none left; ledger 11 of 11.
- **Status changes:** S3-T17 IMPLEMENTED — UNVERIFIED → VERIFIED. Stage 3: 16 → 17 of 18. Verified count 37 → 38 of 105.
- **Decisions:** 'persisted' is scoped to the worker's records and the evidence file; PostgreSQL durability of the browser loop is listed as not proven rather than hidden. S3-T16 stays open. The next action moves to S4-T12.
- **Blockers:** none for S4-T12 besides the owner's approval; further E2B work needs a higher provision limit.
- **Evidence gaps:** see S3-T17's notes ("Not proven"). The evidence folders are uncommitted.

### 2026-11-29 — S3-T17: B1 evidence confirmed; answer check made exact; B2 request ready

- **Affected tasks:** S3-T17 (evidence and notes; status unchanged); NEXT ACTION (B2 check wording); evidence E16.
- **Completed work:** re-read the corrected B1 evidence against each point of the review (goal, limits, answer, no E2B, cleanup). Found and fixed two real weaknesses in the harness: the final-answer check was a substring test, and the evidence did not keep observations, execution rows or sandbox ids. No production code changed.
- **Evidence:** E16 (offline). B1 itself was not rerun.
- **Status changes:** none. S3-T17 stays IMPLEMENTED — UNVERIFIED until B2.
- **Decisions:** the observation extractor is not changed: the two backends differ in content (real Chromium text adds link text and more links) but share the same shaping code, schema and limits, and nothing shows the difference prevents the task. B2 uses the same goal and checks as B1.
- **Blockers:** B2 needs the owner's approval, shell and the last provision.

### 2026-11-29 — S3-T17 gate B2 prepared (not run)

- **Affected tasks:** S3-T17 (NEXT ACTION only); evidence E15.
- **Completed work:** checked B2 against the live-gate rules and today's ledger (10 of 11). Found that the standard readiness line would report `live_attempts_insufficient` with one provision left; the preflight must use single-sandbox mode (documented above). Added an offline test that Ctrl+C in the middle of the model loop still destroys the sandbox, releases the lock and writes the evidence. Confirmed the B2 test skips by itself when NIM or the live gate is not configured.
- **Evidence:** E15; nothing live.
- **Status changes:** none.
- **Decisions:** B2 stays a separate approval because it spends the last provision.
- **Blockers:** the owner's approval and shell (E2B key, NIM variables).

### 2026-11-29 — S3-T17 gate B1 passed with the corrected goal

- **Affected tasks:** S3-T17 (evidence and notes; status unchanged); NEXT ACTION; evidence E14.
- **Completed work:** the owner approved the rerun; it was run once with the existing `NVIDIA_API_KEY` (model `nvidia/nemotron-3.5-lightning-30b-a3b`, `NEXORO_LIVE_ALLOW_PAID=1`). No retry, no scripted model, no E2B.
- **Evidence:** E14, folder `docs/evidence/b1-rerun-nim-inprocess-20261129-200450/`. Real model, real worker loop, tool executor, driver and gateway; in-memory repositories; in-process pages. 10 of 10 checks PASS.
- **Status changes:** none. S3-T17 stays IMPLEMENTED — UNVERIFIED until B2.
- **Decisions:** two live samples now exist (one wording failure, one pass); sampling is not deterministic, so B1 shows the loop works with this model, not that it always will. The next step is B2: same loop, one E2B sandbox, the last provision.
- **Blockers:** B2 needs fresh owner approval, the owner's shell for the E2B key, and the step-A preflight (template ready, gate READY, ledger 10, no lock).
- **Evidence gaps:** see the "Not proven" list in S3-T17's notes; the E2B variant has never run with a real model.

### 2026-11-29 — B1 failure analysed; the goal corrected offline

- **Affected tasks:** S3-T17 (notes); NEXT ACTION.
- **Completed work:** the exact observations the model was shown were reproduced offline (same fixture and driver). After the click: `title` = `Nexoro Synthetic Second`, `text` = `NEXORO-SYNTHETIC-SECOND-OK`, in separate fields; the system prompt does not mention a heading. The goal said 'the exact heading text', which fits neither field; the model chose the title. The goal now asks for the capital-letter identifier in the main content, not the page title.
- **Evidence:** offline only: `pytest tests/test_browser_agent_loop.py tests/test_browser_agent_live_offline.py tests/live/test_browser_agent_live.py` → 30 passed, 2 skipped; Ruff, format, mypy clean. No NIM call, no E2B.
- **Status changes:** none.
- **Decisions:** wording fix only; the observation was complete and needed no change. On the real site the second page's observation will carry the heading plus its link text in `text`, so the check is that the answer CONTAINS the identifier, which it already does.
- **Blockers:** the B1 rerun needs approval.

### 2026-11-29 — S3-T17 gate B1 run live: actions correct, one check failed

- **Affected tasks:** S3-T17 (evidence and notes; status unchanged); NEXT ACTION (B1 result); evidence E13.
- **Completed work:** the owner approved gate B1; it was run once with the owner's existing `NVIDIA_API_KEY` (model `nvidia/nemotron-3.5-lightning-30b-a3b`, `NEXORO_LIVE_ALLOW_PAID=1`, no NIM options). No retry, no scripted model, no E2B.
- **Evidence:** E13, folder `docs/evidence/b1-nim-inprocess-20261129-195957/`. Real model, real worker loop, tool executor, driver and gateway; in-memory repositories; in-process pages.
- **Status changes:** none. S3-T17 stays IMPLEMENTED — UNVERIFIED.
- **Decisions:** the failure is recorded as a failure. The goal text named 'the exact heading text'; the observation has `title` and `text` fields, and the model answered with the title. The goal must be made unambiguous before the next run; B2 waits for a passing B1.
- **Blockers:** B1 rerun needs fresh approval; B2 needs B1 to pass and the last provision.
- **Evidence gaps:** one live sample only; sampling is not deterministic (the adapter sends no seed or temperature).

### 2026-11-29 — S3-T17 Step B implemented and proven offline; live gates prepared

- **Affected tasks:** S3-T17 (evidence and notes; status unchanged); NEXT ACTION; evidence E12.
- **Completed work:** an optional repeated-action limit in the real model loop (`ModelStepSpec.max_repeats`, guard in `TaskRunner._model_step`); a shared test world (`tests/browser_agent_world.py`: a goal, two page layouts, a reactive model double, the real `ModelGateway`, a recorder with a hard call cap); `tests/test_browser_agent_loop.py` (18 tests: success on two layouts, observations feeding decisions, hidden fact, unknown and ungranted tools, repeats, turn budget, bad model output, truncation, wall-clock timeout, cancellation, no scripted fallback, no gateway, no credential leak, cleanup, execution evidence); `tests/live/test_browser_agent_live.py` (the real-model live harness for in-process and for one E2B sandbox, both skipped unless explicitly configured); `tests/test_browser_agent_live_offline.py` (10 tests proving that harness, including the real NVIDIA adapter over a mocked wire and the E2B variant over the fake provider SDK).
- **Evidence:** E12. Nothing was run live: no E2B call, no paid model, no provider, no database change.
- **Status changes:** none. A mock model and in-memory repositories do not verify S3-T17.
- **Decisions:** the existing runner behaviour for unknown and ungranted tool names (refuse and continue, bounded by the turn limit) is kept rather than changed for every agent; the browser has no in-process variant of its own, so "in-process" means the real `BrowserDriver` over a dictionary of pages (`FakeBrowserBackend`, test-only), because the browser tools require microvm isolation and `InProcessBackend` is logical only. The live ladder is B1 (real NIM, in-process) before B2 (real NIM, one E2B sandbox) so a model problem is found before the last provision is spent.
- **Blockers:** B1 and B2 need the owner's approval and shell; B2 needs the last provision.
- **Evidence gaps:** see the "Not proven" list in S3-T17's notes.

### 2026-11-29 — S3-T17 Step A passed live; S3-T17 stays open

- **Affected tasks:** S3-T17 (evidence and notes; status unchanged); S3-T18 (one note corrected); NEXT ACTION; D2.
- **Completed work:** the owner ran `tests/live/test_e2b_worker_live.py --run-e2b-live` once in their own shell. The evidence was read independently from the saved files, not from the owner's summary.
- **Evidence:** E11. `1 passed, 1 warning in 37.87s`; evidence JSON `state: completed`, 12 of 12 checks PASS including the snapshot-text check (`chars=446`), one provision (`delta=1`), cleanup `confirmed_none_running`, ledger now 10 of 11, no lock file. Run time 13:47:14–13:47:46 UTC.
- **Status changes:** none. Against S3-T17's criteria, "a real model asks for browser actions" is unmet (scripted steps, `model=None`), and "result and evidence persisted" holds only for the in-memory stack and the evidence file. S3-T17 stays IMPLEMENTED — UNVERIFIED.
- **Decisions:** Step B needs a live test that does not yet exist; it is written and proven offline first, then run once with the last remaining provision. My earlier statement that Step A would exercise the identity-based cleanup was wrong; corrected in S3-T18.
- **Blockers:** the Step B live run needs owner approval, paid NIM and the last provision.
- **Evidence gaps:** the evidence folder is not committed; `pytest-output.txt` is UTF-16.

### 2026-11-29 — Historical E2B evidence restored; S3-T17 Step A prepared

- **Affected tasks:** S3-T15, S3-T18, S7-T02 (IMPLEMENTED — UNVERIFIED → VERIFIED); S3-T16 (notes, stays open); S3-T17 (evidence); NEXT ACTION; D2.
- **Completed work:** a regression review of the three files edited after the 2026-11-24 live run showed that the live harness imports only `E2BBackend`'s provision, execute and destroy paths, `Environment`, egress and the driver. The later edits are docstrings, two new methods the harness never calls, and `SandboxManager`/repository changes it never imports. The live test for the worker path (`tests/live/test_e2b_worker_live.py`) gained an assertion that the snapshot text contains the page's own marker, with offline tests for the pass and fail cases.
- **Evidence:** the 2026-11-24 07:05 UTC two-sandbox run (event log; not rerun today), the 2026-11-23 results file for provision-time rows, a full-suite run recorded after the edits (4939 passed, 185 skipped, 2026-11-24 about 14:52), offline tests run today (see the final report). The row-level logic for the browser-policy stage is read from `tests/live/test_e2b_browser_live.py`.
- **Status changes:** S3-T15, S3-T18, S7-T02 → VERIFIED. Reason for the earlier downgrade and for this restoration: see the two entries below; the downgrade assumed the edits touched the live path, and the review showed they do not.
- **Decisions:** the diff of the post-run edits is reconstructed from the project's session transcript because git holds no earlier version; this limitation is written into each restored task. S3-T16 stays open because three stages are inconclusive by design. The next action is S3-T17 Step A.
- **Blockers:** owner approval and the owner's shell for the live run; Step B needs paid NIM.
- **Evidence gaps:** the 11-24 results JSON is lost, so stage results come from the event log; `E2BSdk.list_running` and `destroy_task` have never run against real E2B.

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
