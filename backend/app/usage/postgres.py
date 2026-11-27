# ruff: noqa: S608, E501 - interpolations are module constants or whitelisted column names
"""PostgreSQL usage repository as ``nexoro_app`` (DECISIONS S3b, migration ``us1_0001``): one short
transaction per call under the signed tenant context, append-only. A fenced insert locks the task's
claim row and inserts in the same transaction; aggregation is done by the database."""

from collections import defaultdict
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import _FENCE_TASK, Row, _build, _corrupt, _hold, _one, _rows
from app.memory.repository import ClaimFence
from app.usage.budgets import (
    BudgetLimit,
    BudgetScope,
    Reservation,
    ReservationRequest,
    ReserveResult,
    denied,
    validate_budget,
    validate_settlement,
)
from app.usage.models import (
    Category,
    CostTotal,
    SummaryRow,
    UsageCreate,
    UsageEstimate,
    UsageFilter,
    UsageRecord,
)

_RECORD_COLUMNS = (
    "id, tenant_id, category, resource_id, provider, quantity, unit, measurement, source, "
    "idempotency_key, occurred_at, task_id, step_id, execution_id, agent_id, agent_version, "
    "cost_amount, currency, cost_basis, corrects_usage_id, provenance, created_by, created_at"
).split(", ")
_ESTIMATE_COLUMNS = (
    "seq, tenant_id, usage_id, amount, currency, unit_price, pricing_version, pricing_source, created_at"
).split(", ")
RECORD, ESTIMATE = (", ".join(c) for c in (_RECORD_COLUMNS, _ESTIMATE_COLUMNS))
_INSERT = (
    "INSERT INTO nexoro.usage_records (id, tenant_id, category, resource_id, provider, quantity, unit, "
    "measurement, source, idempotency_key, occurred_at, task_id, step_id, execution_id, agent_id, "
    "agent_version, cost_amount, currency, cost_basis, corrects_usage_id, provenance, created_by) "
    f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, pg_catalog.now()), {', '.join(['%s'] * 11)}) "
    f"ON CONFLICT (tenant_id, idempotency_key) DO NOTHING RETURNING {RECORD}"
)
_BY_KEY = f"SELECT {RECORD} FROM nexoro.usage_records WHERE tenant_id = %s AND idempotency_key = %s"
_GET = f"SELECT {RECORD} FROM nexoro.usage_records WHERE tenant_id = %s AND id = %s"
_INSERT_ESTIMATE = (
    "INSERT INTO nexoro.usage_estimates (tenant_id, usage_id, amount, currency, unit_price, "
    "pricing_version, pricing_source) VALUES (%s, %s, %s, %s, %s, %s, %s) "
    f"ON CONFLICT (tenant_id, usage_id, pricing_version) DO NOTHING RETURNING {ESTIMATE}"
)
_ESTIMATE_BY_VERSION = f"SELECT {ESTIMATE} FROM nexoro.usage_estimates WHERE tenant_id = %s AND usage_id = %s AND pricing_version = %s"
_LIST_ESTIMATES = f"SELECT {ESTIMATE} FROM nexoro.usage_estimates WHERE tenant_id = %s AND usage_id = %s ORDER BY seq"
_LATEST = (
    "JOIN LATERAL (SELECT e.amount, e.currency FROM nexoro.usage_estimates AS e "
    "WHERE e.tenant_id = r.tenant_id AND e.usage_id = r.id ORDER BY e.seq DESC LIMIT 1) AS est ON true"
)
_NO_ESTIMATE = "NOT EXISTS (SELECT 1 FROM nexoro.usage_estimates AS e WHERE e.tenant_id = r.tenant_id AND e.usage_id = r.id)"
_DIMS = {
    "provider",
    "resource_id",
    "task_id",
    "agent_id",
    "agent_version",
}  # the only groupable columns


_RESERVATION_FIELDS = (
    "id, tenant_id, key, task_id, agent_id, tokens, actual_tokens, status, platform, created_at, "
    "expires_at, settled_at, release_reason"
).split(", ")
RESERVATION = ", ".join("idempotency_key" if f == "key" else f for f in _RESERVATION_FIELDS)
_TOKEN_CATEGORIES = "category IN ('model_input_tokens', 'model_output_tokens')"  # noqa: S105
# One transaction-scoped lock per (tenant, key): two concurrent reserves of one key serialise even
# when no budget row exists to lock, so the second one replays instead of failing on the unique key.
_LOCK_KEY = "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))"
_LOCK_TENANT = "SELECT token_limit FROM nexoro.token_budgets WHERE tenant_id = %s AND scope = 'tenant' FOR UPDATE"
_LOCK_AGENT = "SELECT token_limit FROM nexoro.token_budgets WHERE tenant_id = %s AND scope = 'agent' AND agent_id = %s FOR UPDATE"
_USED = f"SELECT COALESCE(pg_catalog.sum(quantity), 0) FROM nexoro.usage_records WHERE tenant_id = %s AND {_TOKEN_CATEGORIES}"
_RESERVED = "SELECT COALESCE(pg_catalog.sum(tokens), 0) FROM nexoro.token_reservations WHERE tenant_id = %s AND status = 'reserved' AND expires_at > pg_catalog.now()"
_BY_KEY_RESERVATION = f"SELECT {RESERVATION} FROM nexoro.token_reservations WHERE tenant_id = %s AND idempotency_key = %s"
_INSERT_RESERVATION = (
    "INSERT INTO nexoro.token_reservations (id, tenant_id, idempotency_key, task_id, agent_id, "
    "step_id, attempt, turn, tokens, platform, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
    f"%s, %s, pg_catalog.now() + (%s::integer * INTERVAL '1 second')) RETURNING {RESERVATION}"
)
# Platform reservations (bg2_0001): the application role cannot touch the counters or write a
# ``platform`` row itself. These SECURITY DEFINER functions check the signed tenant context, then move
# the counter together with the reservation row they insert or settle.
_PLATFORM_RESERVE = (
    f"SELECT {RESERVATION} FROM nexoro_sec.platform_reserve(%s::uuid, %s::text, %s::uuid, %s::uuid, "
    "%s::uuid, %s::integer, %s::integer, %s::bigint, %s::bigint, %s::integer)"
)
_PLATFORM_READ = "SELECT reserved_tokens, used_tokens FROM nexoro_sec.platform_read()"
_PLATFORM_SETTLE = f"SELECT {RESERVATION} FROM nexoro_sec.platform_settle(%s::text, %s::text, %s::bigint, %s::text)"
_PLATFORM_LATE_COMMIT = (
    f"SELECT {RESERVATION} FROM nexoro_sec.platform_late_commit(%s::text, %s::bigint)"
)
_PLATFORM_RECOVER = "SELECT nexoro_sec.platform_recover()"
_LATE_COMMIT = (
    "UPDATE nexoro.token_reservations SET status = 'committed', actual_tokens = %s, "
    "settled_at = pg_catalog.now() "
    f"WHERE tenant_id = %s AND idempotency_key = %s AND NOT platform AND status = 'released' AND release_reason = 'abandoned' RETURNING {RESERVATION}"
)
_SETTLE = (
    "UPDATE nexoro.token_reservations SET status = %s, actual_tokens = %s, "
    "settled_at = pg_catalog.now(), release_reason = %s "
    f"WHERE tenant_id = %s AND idempotency_key = %s AND NOT platform AND status = 'reserved' RETURNING {RESERVATION}"
)
_RECOVER = (
    "WITH due AS (SELECT id FROM nexoro.token_reservations WHERE tenant_id = %s AND status = 'reserved' "
    "AND NOT platform AND expires_at <= pg_catalog.now() ORDER BY id FOR UPDATE SKIP LOCKED) "
    "UPDATE nexoro.token_reservations AS r SET status = 'released', settled_at = pg_catalog.now(), "
    "release_reason = 'abandoned' FROM due WHERE r.id = due.id AND r.tenant_id = %s "
    "RETURNING r.id"
)
_UPSERT_TENANT_BUDGET = (
    "INSERT INTO nexoro.token_budgets (tenant_id, scope, token_limit, created_by) "
    "VALUES (%s, 'tenant', %s, %s) ON CONFLICT (tenant_id) WHERE scope = 'tenant' "
    "DO UPDATE SET token_limit = EXCLUDED.token_limit, updated_at = pg_catalog.now()"
)
_UPSERT_AGENT_BUDGET = (
    "INSERT INTO nexoro.token_budgets (tenant_id, scope, agent_id, token_limit, created_by) "
    "VALUES (%s, 'agent', %s, %s, %s) ON CONFLICT (tenant_id, agent_id) WHERE scope = 'agent' "
    "DO UPDATE SET token_limit = EXCLUDED.token_limit, updated_at = pg_catalog.now()"
)
_DELETE_TENANT_BUDGET = "DELETE FROM nexoro.token_budgets WHERE tenant_id = %s AND scope = 'tenant'"
_DELETE_AGENT_BUDGET = (
    "DELETE FROM nexoro.token_budgets WHERE tenant_id = %s AND scope = 'agent' AND agent_id = %s"
)
_LIST_BUDGETS = "SELECT scope, agent_id, token_limit FROM nexoro.token_budgets WHERE tenant_id = %s ORDER BY scope, agent_id"
_UNKNOWN_AGENT_OR_TASK = {"23503": TenantNotFoundError}  # a task or agent that is not this tenant's


def _reservation(row: Row, tenant: UUID) -> Reservation:
    return _build(Reservation, _RESERVATION_FIELDS, row, tenant)


def _record(row: Row, tenant: UUID) -> UsageRecord:
    return _build(UsageRecord, _RECORD_COLUMNS, row, tenant)


def _estimate(row: Row, tenant: UUID) -> UsageEstimate:
    return _build(UsageEstimate, _ESTIMATE_COLUMNS, row, tenant)


def _where(tenant: UUID, flt: UsageFilter) -> tuple[str, list[Any]]:
    where: list[str] = ["r.tenant_id = %s"]
    params: list[Any] = [tenant]
    for sql, value in (
        ("r.task_id = %s", flt.task_id),
        ("r.agent_id = %s", flt.agent_id),
        ("r.agent_version = %s", flt.agent_version),
        ("r.category = %s", flt.category.value if flt.category else None),
        ("r.provider = %s", flt.provider),
        ("r.occurred_at >= %s", flt.since),
        ("r.occurred_at < %s", flt.until),
    ):
        if value is not None:
            where.append(sql)
            params.append(value)
    return " AND ".join(where), params


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


class PostgresUsageRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any, known: Any = None) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, known)

    def insert(
        self, principal: TenantPrincipal, data: UsageCreate, fence: ClaimFence | None
    ) -> tuple[UsageRecord, bool] | None:
        tenant = principal.tenant.tenant_id

        params = (
            uuid4(), tenant, data.category.value, data.resource_id, data.provider, data.quantity, data.unit,
            data.measurement.value, data.source, data.idempotency_key, data.occurred_at, data.task_id,
            data.step_id, data.execution_id, data.agent_id, data.agent_version, data.cost_amount,
            data.currency, "actual" if data.cost_amount is not None else None, data.corrects_usage_id,
            Jsonb(data.provenance), principal.user_id,
        )  # fmt: skip

        def work(c: Connection) -> tuple[UsageRecord, bool] | None:
            # the claim row is locked FOR SHARE until commit: a takeover waits for this insert
            if fence is not None and not _rows(
                c, _FENCE_TASK, (tenant, fence.task_id, fence.worker, fence.attempt)
            ):
                return None
            stored = _one(_rows(c, _INSERT, params))
            if stored is not None:
                return _record(stored, tenant), True
            existing = _one(_rows(c, _BY_KEY, (tenant, data.idempotency_key)))
            if existing is None:
                raise _corrupt()
            return _record(existing, tenant), False

        result: tuple[UsageRecord, bool] | None = self._run(principal, work)
        return result

    def get(self, principal: TenantPrincipal, usage_id: UUID) -> UsageRecord | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET, (tenant, usage_id)))
        found = _one(rows)
        return _record(found, tenant) if found else None

    def list_records(self, principal: TenantPrincipal, flt: UsageFilter) -> list[UsageRecord]:
        tenant = principal.tenant.tenant_id
        where, params = _where(tenant, flt)
        sql = f"SELECT {', '.join('r.' + c for c in _RECORD_COLUMNS)} FROM nexoro.usage_records AS r WHERE {where} ORDER BY r.occurred_at DESC, r.created_at DESC, r.id LIMIT %s"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (*params, flt.limit)))
        return [_record(r, tenant) for r in rows]

    def insert_estimate(
        self,
        principal: TenantPrincipal,
        usage_id: UUID,
        *,
        amount: Decimal,
        currency: str,
        unit_price: Decimal,
        pricing_version: str,
        pricing_source: str,
    ) -> tuple[UsageEstimate, bool]:
        tenant = principal.tenant.tenant_id
        params = (tenant, usage_id, amount, currency, unit_price, pricing_version, pricing_source)

        def work(c: Connection) -> tuple[UsageEstimate, bool]:
            stored = _one(_rows(c, _INSERT_ESTIMATE, params))
            if stored is not None:
                return _estimate(stored, tenant), True
            existing = _one(_rows(c, _ESTIMATE_BY_VERSION, (tenant, usage_id, pricing_version)))
            if existing is None:
                raise _corrupt()
            return _estimate(existing, tenant), False

        result: tuple[UsageEstimate, bool] = self._run(principal, work)
        return result

    def list_estimates(self, principal: TenantPrincipal, usage_id: UUID) -> list[UsageEstimate]:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _LIST_ESTIMATES, (tenant, usage_id))
        )
        return [_estimate(r, tenant) for r in rows]

    def summarize(
        self, principal: TenantPrincipal, flt: UsageFilter, group_by: tuple[str, ...]
    ) -> list[SummaryRow]:
        if any(g not in _DIMS for g in group_by):
            raise ValueError("unknown grouping")
        tenant = principal.tenant.tenant_id
        where, params = _where(tenant, flt)
        dims = "".join(f", r.{g}" for g in group_by)
        base = "r.category, r.unit" + dims
        n = 2 + len(group_by)
        queries = {
            "totals": f"SELECT {base}, pg_catalog.count(*), pg_catalog.sum(r.quantity) FROM nexoro.usage_records AS r WHERE {where} GROUP BY {base}",
            "actual": f"SELECT {base}, r.currency, pg_catalog.sum(r.cost_amount) FROM nexoro.usage_records AS r WHERE {where} AND r.cost_amount IS NOT NULL GROUP BY {base}, r.currency",
            "estimated": f"SELECT {base}, est.currency, pg_catalog.sum(est.amount) FROM nexoro.usage_records AS r {_LATEST} WHERE {where} AND r.cost_amount IS NULL GROUP BY {base}, est.currency",
            "unpriced": f"SELECT {base}, pg_catalog.count(*) FROM nexoro.usage_records AS r WHERE {where} AND r.cost_amount IS NULL AND {_NO_ESTIMATE} GROUP BY {base}",
        }

        def work(c: Connection) -> dict[str, list[Row]]:
            return {name: _rows(c, sql, tuple(params)) for name, sql in queries.items()}

        found: dict[str, list[Row]] = self._run(principal, work)

        def key(row: Row) -> tuple[Any, ...]:
            return (row[0], row[1], *(_text(v) for v in row[2:n]))

        costs: dict[tuple[Any, ...], list[CostTotal]] = defaultdict(list)
        for basis in ("actual", "estimated"):
            for row in found[basis]:
                costs[key(row)].append(CostTotal(basis=basis, currency=row[n], amount=row[n + 1]))
        unpriced = {key(row): int(row[n]) for row in found["unpriced"]}
        out: list[SummaryRow] = []
        for row in sorted(found["totals"], key=lambda r: tuple(str(x) for x in key(r))):
            k = key(row)
            out.append(
                SummaryRow(
                    category=Category(k[0]), unit=k[1], group=dict(zip(group_by, k[2:], strict=True)),
                    records=int(row[n]), quantity=row[n + 1], unpriced_records=unpriced.get(k, 0),
                    costs=sorted(costs.get(k, []), key=lambda t: (t.basis, t.currency)),
                )
            )  # fmt: skip
        return out

    # ---- token budgets: lock order is key, tenant budget row, agent budget row, platform counter

    def set_budget(
        self,
        principal: TenantPrincipal,
        scope: BudgetScope,
        agent_id: UUID | None,
        token_limit: int | None,
    ) -> None:
        validate_budget(scope, agent_id, token_limit)
        tenant = principal.tenant.tenant_id
        params: tuple[Any, ...]
        if token_limit is None:
            sql = _DELETE_TENANT_BUDGET if agent_id is None else _DELETE_AGENT_BUDGET
            params = (tenant,) if agent_id is None else (tenant, agent_id)
        elif agent_id is None:
            sql, params = _UPSERT_TENANT_BUDGET, (tenant, token_limit, principal.user_id)
        else:
            sql = _UPSERT_AGENT_BUDGET
            params = (tenant, agent_id, token_limit, principal.user_id)
        self._run(principal, lambda c: c.exec_driver_sql(sql, params), _UNKNOWN_AGENT_OR_TASK)

    def list_budgets(self, principal: TenantPrincipal) -> list[BudgetLimit]:
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _LIST_BUDGETS, (principal.tenant.tenant_id,))
        )
        return [BudgetLimit(scope=BudgetScope(s), agent_id=a, token_limit=n) for s, a, n in rows]

    def reserve(
        self,
        principal: TenantPrincipal,
        request: ReservationRequest,
        fence: ClaimFence | None = None,
    ) -> ReserveResult:
        tenant, key, tokens = principal.tenant.tenant_id, request.key, request.tokens

        def number(c: Connection, sql: str, params: tuple[Any, ...]) -> int:
            return int(_rows(c, sql, params)[0][0])

        def work(c: Connection) -> ReserveResult:
            _hold(c, tenant, fence)
            _rows(c, _LOCK_KEY, (f"{tenant}:{key}",))
            existing = _one(_rows(c, _BY_KEY_RESERVATION, (tenant, key)))
            if existing is not None:
                return ReserveResult(
                    budgeted=True, reservation=_reservation(existing, tenant), replayed=True
                )
            tenant_row = _one(_rows(c, _LOCK_TENANT, (tenant,)))
            agent_row = _one(_rows(c, _LOCK_AGENT, (tenant, request.agent_id)))
            if tenant_row is None and agent_row is None and request.platform_limit is None:
                return ReserveResult(budgeted=False)
            for scope, row, agent in (
                (BudgetScope.AGENT, agent_row, request.agent_id),
                (BudgetScope.TENANT, tenant_row, None),
            ):
                if row is None:
                    continue
                extra, more = ("", ()) if agent is None else (" AND agent_id = %s", (agent,))
                used = max(0, number(c, _USED + extra, (tenant, *more)))
                held = number(c, _RESERVED + extra, (tenant, *more))
                if used + held + tokens > int(row[0]):
                    return ReserveResult(
                        budgeted=True, denied=denied(scope, int(row[0]), used, held, tokens)
                    )
            platform = request.platform_limit is not None
            if request.platform_limit is not None:
                stored = _one(
                    _rows(
                        c,
                        _PLATFORM_RESERVE,
                        (
                            uuid4(), key, request.task_id, request.agent_id, request.step_id,
                            request.attempt, request.turn, tokens, request.platform_limit,
                            request.ttl_seconds,
                        ),
                    )
                )  # fmt: skip
                if stored is None:  # the platform limit cannot hold it: nothing was held or stored
                    held, used = _rows(c, _PLATFORM_READ, ())[0]
                    return ReserveResult(
                        budgeted=True,
                        denied=denied(
                            BudgetScope.PLATFORM,
                            request.platform_limit,
                            int(used),
                            int(held),
                            tokens,
                        ),
                    )
            else:
                stored = _one(
                    _rows(
                        c,
                        _INSERT_RESERVATION,
                        (
                            uuid4(), tenant, key, request.task_id, request.agent_id, request.step_id,
                            request.attempt, request.turn, tokens, platform, request.ttl_seconds,
                        ),
                    )
                )  # fmt: skip
            if stored is None:
                raise _corrupt()
            return ReserveResult(budgeted=True, reservation=_reservation(stored, tenant))

        result: ReserveResult = self._run(principal, work, _UNKNOWN_AGENT_OR_TASK)
        return result

    def _settle(
        self,
        principal: TenantPrincipal,
        key: str,
        status: str,
        actual: int | None,
        reason: str | None,
    ) -> Reservation | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Reservation | None:
            # an ordinary row first (the application role may only write those); a platform row can
            # only be settled through the database function, which moves the counter with it
            row = _one(_rows(c, _SETTLE, (status, actual, reason, tenant, key)))
            if row is None:
                row = _one(_rows(c, _PLATFORM_SETTLE, (key, status, actual, reason)))
            if row is None and status == "committed":
                # recovered as abandoned while the call still ran: its real spend still counts, and
                # the hold was already given back, so only ``used`` moves
                late = _one(_rows(c, _LATE_COMMIT, (actual, tenant, key)))
                if late is None:
                    late = _one(_rows(c, _PLATFORM_LATE_COMMIT, (key, actual or 0)))
                if late is not None:
                    return _reservation(late, tenant)
            if row is None:  # unknown, or already settled: returned unchanged
                existing = _one(_rows(c, _BY_KEY_RESERVATION, (tenant, key)))
                return _reservation(existing, tenant) if existing is not None else None
            return _reservation(row, tenant)

        result: Reservation | None = self._run(principal, work)
        return result

    def commit(
        self, principal: TenantPrincipal, key: str, actual_tokens: int
    ) -> Reservation | None:
        validate_settlement(key, actual_tokens, None)
        return self._settle(principal, key, "committed", actual_tokens, None)

    def release(
        self, principal: TenantPrincipal, key: str, reason: str = "released"
    ) -> Reservation | None:
        validate_settlement(key, None, reason)
        return self._settle(principal, key, "released", None, reason)

    def recover_abandoned(self, principal: TenantPrincipal) -> int:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> int:
            ordinary = len(_rows(c, _RECOVER, (tenant, tenant)))
            platform = int(_rows(c, _PLATFORM_RECOVER, ())[0][0])  # also gives the holds back
            return ordinary + platform

        count: int = self._run(principal, work)
        return count
