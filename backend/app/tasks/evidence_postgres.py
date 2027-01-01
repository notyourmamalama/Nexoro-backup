"""The PostgreSQL side of ``app.tasks.evidence`` (migration ``ev2_0001``), as ``nexoro_app``: one
short transaction per call under the signed tenant context. Every write of a worker first locks
the task and requires that the worker still holds it."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import Row, _one, _rows
from app.tasks.evidence import (
    AFTER,
    ASKED,
    CHANGES,
    MAX_CLIENT_BYTES,
    MAX_PER_TASK,
    SEEN,
    Picture,
)
from app.tasks.models import EventType, Task
from app.tasks.postgres import _event

_HELD = (
    "SELECT 1 FROM nexoro.tasks WHERE tenant_id = %s AND id = %s AND status = 'running' "
    "AND attempts = %s AND claimed_by = %s FOR UPDATE"
)
_NEWEST = (
    "SELECT id, moment, taken_at, number FROM nexoro.task_pictures "
    "WHERE tenant_id = %s AND task_id = %s ORDER BY number DESC LIMIT 1"
)
_CHANGED = (
    "SELECT 1 FROM nexoro.task_events WHERE tenant_id = %s AND task_id = %s "
    "AND type = 'agent.action' AND data ->> 'do' = ANY(%s) "
    "AND (%s::timestamptz IS NULL OR created_at > %s) LIMIT 1"
)
_INSERT = (
    "INSERT INTO nexoro.task_pictures "
    "(id, tenant_id, task_id, number, moment, width, height, size_bytes, image) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_TRIM = (  # the first and the newest stay
    "DELETE FROM nexoro.task_pictures WHERE id = (SELECT id FROM nexoro.task_pictures "
    "WHERE tenant_id = %s AND task_id = %s AND (SELECT pg_catalog.count(*) "
    "FROM nexoro.task_pictures WHERE tenant_id = %s AND task_id = %s) > %s "
    "ORDER BY number OFFSET %s LIMIT 1)"
)
_ROOM = (  # the client's oldest go first
    "DELETE FROM nexoro.task_pictures WHERE id IN (SELECT id FROM (SELECT id, "
    "pg_catalog.sum(size_bytes) OVER (ORDER BY taken_at DESC, id) AS used "
    "FROM nexoro.task_pictures WHERE tenant_id = %s) AS p WHERE p.used > %s)"
)
_LIST = (
    "SELECT id, number, moment, width, height, taken_at FROM nexoro.task_pictures "
    "WHERE tenant_id = %s AND task_id = %s ORDER BY number"
)
_IMAGE = "SELECT image FROM nexoro.task_pictures WHERE tenant_id = %s AND task_id = %s AND id = %s"


class PostgresEvidence:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work)

    def _as_worker(self, principal: TenantPrincipal, task: Task, worker: str, work: Any) -> bool:
        def held(c: Connection) -> bool:
            args = (principal.tenant.tenant_id, task.id, task.attempts, worker)
            if not _rows(c, _HELD, args):
                return False
            work(c)
            return True

        done: bool = self._run(principal, held)
        return done

    def act(self, principal: TenantPrincipal, task: Task, worker: str, **did: object) -> bool:
        return self._as_worker(
            principal, task, worker,
            lambda c: _event(c, principal, task.id, EventType.AGENT_ACTION, task.agent_id, **did),
        )  # fmt: skip

    def see(
        self, principal: TenantPrincipal, task: Task, worker: str, png: bytes, size: tuple[int, int]
    ) -> bool:
        tenant = principal.tenant.tenant_id
        mine = (tenant, task.id)

        def work(c: Connection) -> None:
            newest = _one(_rows(c, _NEWEST, mine))
            since, number = (newest[2], newest[3] + 1) if newest else (None, 1)
            changed = _rows(c, _CHANGED, (*mine, list(CHANGES), since, since))
            if newest and newest[1] == SEEN:
                c.exec_driver_sql(
                    "DELETE FROM nexoro.task_pictures WHERE tenant_id = %s AND id = %s",
                    (tenant, newest[0]),
                )
                number = newest[3]
            moment = AFTER if changed else SEEN
            c.exec_driver_sql(_INSERT, (uuid4(), *mine, number, moment, *size, len(png), png))
            c.exec_driver_sql(_TRIM, (*mine, *mine, MAX_PER_TASK, MAX_PER_TASK // 2))
            c.exec_driver_sql(_ROOM, (tenant, MAX_CLIENT_BYTES))

        return self._as_worker(principal, task, worker, work)

    def asked(self, principal: TenantPrincipal, task: Task, worker: str) -> bool:
        sql = (  # only a task's newest picture can still be "seen"
            "UPDATE nexoro.task_pictures SET moment = %s "
            "WHERE tenant_id = %s AND task_id = %s AND moment = %s"
        )
        args = (ASKED, principal.tenant.tenant_id, task.id, SEEN)
        return self._as_worker(
            principal, task, worker, lambda c: c.exec_driver_sql(sql, args)
        )  # fmt: skip

    def pictures(self, principal: TenantPrincipal, task_id: UUID) -> list[Picture]:
        args = (principal.tenant.tenant_id, task_id)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _LIST, args))
        return [Picture(*row) for row in rows]

    def image(self, principal: TenantPrincipal, task_id: UUID, picture_id: UUID) -> bytes | None:
        args = (principal.tenant.tenant_id, task_id, picture_id)
        row = _one(self._run(principal, lambda c: _rows(c, _IMAGE, args)))
        return bytes(row[0]) if row else None

    def delete(self, principal: TenantPrincipal, task_id: UUID) -> int:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> int:
            gone = c.exec_driver_sql(
                "DELETE FROM nexoro.task_pictures WHERE tenant_id = %s AND task_id = %s",
                (tenant, task_id),
            ).rowcount
            if gone:
                _event(c, principal, task_id, EventType.PICTURES_DELETED, None, count=gone)
            return gone

        count: int = self._run(principal, work)
        return count

    def purge(self) -> int:
        with self._engine.begin() as c:
            return int(c.exec_driver_sql("SELECT nexoro_admin.purge_task_pictures()").scalar_one())
