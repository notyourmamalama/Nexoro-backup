# S5-T11 slice 1 — tenant-level emergency stop

Local only: offline tests plus real PostgreSQL 17 throwaway clusters. No dev-database write, no provider call, no E2B, no commit. S5-T11 is NOT verified: agent-level and global stop are not built.

## Design
- `nexoro_admin.set_tenant_status(tenant, 'active'|'suspended', reason)` (migration `ad2_0001`): SECURITY DEFINER, signed staff claim, active platform admin only, non-blank reason (max 500), one `nexoro.audit_logs` row, all in one transaction.
- A suspended tenant is already refused by `nexoro_sec.current_tenant_id()` for every tenant table. So the function itself ends the tenant's `running` tasks as `failed` / `tenant_suspended` (steps cancelled, one `task.failed` event each), because a worker can no longer write for that tenant.
- `nexoro_auth.tenant_suspended()` lets a worker see the stop. `_CLAIM` and `_RENEW` add `AND NOT nexoro_auth.tenant_suspended()`. `TaskService.claim` returns None, `settle_expired` 0, `renew_lease` False; the runner returns `stopped` / `tenant_suspended` (never `lost_claim` or `LEASE_EXPIRED`).
- The runner checks before each step, before each tool attempt and at the start of each model turn.
- API: `POST /api/v1/admin/tenants/{tenant_id}/status` (204, staff only, reason required).

## Evidence (tests)
1. Migration and authorization: `tests/test_pg_tenant_stop.py`, `tests/test_pg_catalog_golden.py` (golden regenerated; ad2 policies are role `nexoro_admin_definer`), `tests/test_pg_integration.py` (full rollback/reapply), `tests/test_alembic_config.py`, `tests/test_migrate_revisions.py`.
2. New-claim refusal: PG and offline tests (claim returns None while suspended, works again after resume).
3. Stop at boundary: `tests/test_tenant_stop.py` (runner, executor, model-turn loop) and the PG running-task test.
4. Distinct outcome: error_code `tenant_suspended`, not `lease_expired`.
5. Audit: one row per suspend and per resume with from/to/reason/tasks_stopped.
6. Negative authorization: non-staff, inactive staff, unknown user, owner, forged/mismatched/reused claims all refused (42501/22023); app role cannot read or update tenants directly; API 401/403 for non-staff, 422 for missing reason (`tests/test_admin_tenants_api.py`).

Results: 338 passed (migration, dispatcher, lease, runner, task, PG integration groups), 17 passed (tenant stop), 2 golden, 31 API/RBAC/route; ruff and mypy clean; no PostgreSQL processes left.

## Limits
- A model or provider call already in flight is not interrupted; the stop takes effect at the next boundary. An external request already sent is not recalled or retried.
- Sandbox close and sweep writes for a suspended tenant are refused; leftovers are settled after resume.
- Stopped tasks are final (`failed`); a person re-runs them. After resume, the dispatcher backoff (300 s) delays new claims.
- Tenant-level only: no agent-wide or global stop, no inbound-worker gate, no Studio screen.
- Not applied to the dev database. Nothing committed.
