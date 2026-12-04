# Stage 4 library decisions (2026-11-30)

Rule: a dependency is adopted only for a demonstrated gap that existing code cannot close at smaller cost. Evidence is from `backend/pyproject.toml`, `backend/uv.lock`, the installed environment, imports, call sites and tests. This was a read-only audit: nothing was installed, removed, changed or run live.

## Adopted (already in use)

- `e2b==2.64.0`: declared, locked, imported lazily in `app/sandbox/e2b_backend.py` (lines 54, 210, 241, 304); the only sandbox backend.
- `httpx>=0.28.1`: declared and installed; used by `app/llm/anthropic.py` and `app/llm/openai_compat.py`. The mail connectors use `app.connectors.http` (`UrllibTransport`).
- Playwright `1.65.2`: pinned only inside the E2B browser template (`app/sandbox/template.py`), imported lazily in `app/sandbox/driver_runtime/engine.py` and `smoke.py`. It is never a backend runtime dependency (mypy ignores the import).

## Rejected

| Dependency | Reason | Evidence | Reconsider if |
|---|---|---|---|
| AgentMail SDK | Not declared, locked, installed or imported. Its documented gaps close with a header and an event handler in `agentmail.py`: the connector sends no `Idempotency-Key` on send or reply, and handles only `message.received` (not `message.delivered`, `message.bounced`). Both facts about the provider come from AgentMail's public documentation and are NOT verified live. | `app/connectors/agentmail.py` is raw REST with tests (`test_agentmail.py`, `test_agentmail_e2e.py`, `test_pg_agentmail.py`); `app/comms/webhook.py` verifies the signature with the standard library | The SDK is needed for a feature REST cannot reach (for example websockets or pods) or the REST surface changes often |
| `httpx-oauth` | Gmail PKCE (S256), sealed tokens, refresh with compare-and-set, and revocation exist and are tested; a library would replace working code and would fix none of the open gaps | `app/connectors/gmail.py` (`authorization_url`, `exchange_code`, `refresh`, `revoke`); `test_gmail.py`, `test_gmail_inbound.py` | A second OAuth provider needs the same flow and duplicating it costs more than the dependency |
| Celery | A second broker and process for a job the PostgreSQL worker already does | `app/worker.py`, `app/comms/worker.py`, the PostgreSQL task queue; named only in `docs/ARCHITECTURE_PROPOSAL.md` | Throughput or multi-region scheduling exceeds the PostgreSQL queue |
| APScheduler | The worker loop already schedules the mailbox pull; no calendar-style schedule is needed yet | `app/comms/automation.py` (`MailboxAutomation`), E24 | Daily or weekly calendar schedules are required |
| External MCP server (browser) | The browser tool loop is built in with grants, egress policy and audit | `app/connectors/browser.py`, `app/sandbox/*`, `test_browser_agent_loop.py` | A required tool cannot be built inside the existing connector model |
| Approval library | Content-bound, single-use, expiring approvals exist with PostgreSQL concurrency tests | `app/comms/replies.py`, the task approval layer (`approval_digest`, `consume_approval`), `test_pg_replies.py` | A concrete missing capability is demonstrated (for example multi-approver quorum) |

## S4-T21: evidence against the acceptance criteria

The committed tracker (`HEAD`) still says S4-T21 is NOT STARTED. The working copy of `docs/PROJECT_STAGES.md` (uncommitted) says VERIFIED, after the status log entries of 2026-11-30 ("built offline", then "VERIFIED"). The decision record follows the evidence, not either status. The tracker was not changed.

Evidence: E24, `docs/evidence/s4-t21-live-2026-11-30.md`, guard logs `s4-t21-guard-20261130-run2.jsonl` to `-run5.jsonl` (final run: run5). Offline and PostgreSQL tests are the three files named in the S4-T21 tracker entry.

| Criterion | What E24 shows | Assessment |
|---|---|---|
| New mail is pulled and planned on a schedule without a manual sync call | A genuinely new inbound email (provider message `01a22be3-76f9-791b-98e6-772aa5b6d68e`) became exactly one routed `channel_events` row `9061f03c-9b14-4776-920d-7f3388a420f2` and one pending, agent-less `connector` task `57b0f612-e76a-412f-9bdf-8d784409376a` (scope `agentidentity.create_draft`), with no manual sync call; 12 GETs, 0 POSTs, 0 model calls; the second scheduled pull created nothing | Satisfied for one email, one mailbox, one tenant |
| The schedule never runs two syncs at once | Proven offline (two overlapping steps pull once); live only as two sequential pulls 8 seconds apart | Satisfied at the level the tracker records; the guard lives in process memory |

The tracker status is supported by the evidence, so it is not changed. Documented limits (tracker Notes): single worker process; one email, one mailbox, one tenant; "viewer-only" rests on the service layer (S1-T15).

Scheduling conclusion: no new scheduler is needed. If several worker processes are ever required, replace the in-memory pull schedule with a PostgreSQL lease (a `last_pulled_at` column with compare-and-set). The task queue has `available_at` with status `retrying` for retry backoff only; creation sets neither, and there is no `run_at` for fresh tasks.

## Open work that needs a decision, not a library

- S4-T13 live send: owner approval; the guard and driver (`tools/s4_t13_guard.py`, `tools/s4_t13_live.py`) are built and tested offline only.
- S4-T16 / S3-T17: a real-model browser loop; blocked by the E2B provision limit (D2).
- S4-T18: a PostgreSQL test of revocation through the real execution boundary, with audit and cross-tenant checks.
- S4-T15: add an `Idempotency-Key` to AgentMail sends and handle delivery and bounce events (only after the provider behaviour is checked live).
