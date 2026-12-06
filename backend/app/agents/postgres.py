# ruff: noqa: S608 - every interpolation is a module constant or a fixed column name, never input
"""PostgreSQL agent repository over ``nexoro.agents`` as ``nexoro_app`` (DECISIONS S3b).

Every call is ONE short transaction: ``txid_current()``, then ``set_config('app.ctx', <tenant
context>, true)`` (signed for the verified user and tenant, bound parameter, transaction-local),
then the statement. Row-level security does the isolation: ``nexoro_sec.current_tenant_id()`` has
the database re-check the user and membership, so a wrong tenant sees no rows. Each statement also
names ``tenant_id`` itself (defence in depth, and it lets PostgreSQL use the index).

Fail closed, like the directories: any driver error or refused context is a generic 503, never a
leak of the driver's message. A missing row, and a row of another tenant, are the same ``None``.
The SQL is fully schema-qualified because ``nexoro_app`` has ``search_path = ''``. Column names in
the UPDATE come from the model's field list, never from input.
"""

import builtins
import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg
import sqlalchemy.exc
from sqlalchemy.engine import Connection, Engine

from app.agents.models import Agent, AgentCreate, AgentUpdate, AgentVersion
from app.core.security.contracts import TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.principal_context import SETTING_NAME
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.entitlements import require_agent_room
from app.llm.contracts import Tier
from app.memory.postgres import _corrupt, _rows
from app.skills.errors import ConflictError

logger = logging.getLogger("nexoro.db")

_TXID = "SELECT pg_catalog.txid_current()"
_SET_CONTEXT = f"SELECT pg_catalog.set_config('{SETTING_NAME}', %s, true)"
_COLUMNS = (
    "id, tenant_id, name, description, instructions, enabled, created_at, updated_at, coordinator, "
    "role, lifecycle, parent_agent_id, staff_stopped"
)
_INSERT = (
    "INSERT INTO nexoro.agents (id, tenant_id, name, description, instructions, enabled, "
    "coordinator, role, parent_agent_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
    f"RETURNING {_COLUMNS}"
)
_GET = f"SELECT {_COLUMNS} FROM nexoro.agents WHERE tenant_id = %s AND id = %s"
_LIST = f"SELECT {_COLUMNS} FROM nexoro.agents WHERE tenant_id = %s ORDER BY created_at, id"
_EDITABLE = (
    "name", "description", "instructions", "enabled", "coordinator", "role", "lifecycle",
    "parent_agent_id",
)  # fmt: skip  # the UPDATE column grant

_INSUFFICIENT_PRIVILEGE = "42501"

_VERSION_COLUMNS = "agent_id, tenant_id, version, instructions, created_by, created_at, tier"
_LOCK_AGENT = "SELECT id FROM nexoro.agents WHERE tenant_id = %s AND id = %s FOR UPDATE"
_INSERT_VERSION = (
    "INSERT INTO nexoro.agent_versions "
    "(agent_id, tenant_id, version, instructions, created_by, tier) "
    "VALUES (%s, %s, (SELECT COALESCE(MAX(version), 0) + 1 FROM nexoro.agent_versions "
    f"WHERE tenant_id = %s AND agent_id = %s), %s, %s, %s) RETURNING {_VERSION_COLUMNS}"
)
_INSERT_FIRST_VERSION = (
    "INSERT INTO nexoro.agent_versions "
    "(agent_id, tenant_id, version, instructions, created_by, tier) "
    "VALUES (%s, %s, 1, %s, %s, %s)"
)
_GET_VERSION = (
    f"SELECT {_VERSION_COLUMNS} FROM nexoro.agent_versions "
    "WHERE tenant_id = %s AND agent_id = %s AND version = %s"
)
_LIST_VERSIONS = (
    f"SELECT {_VERSION_COLUMNS} FROM nexoro.agent_versions "
    "WHERE tenant_id = %s AND agent_id = %s ORDER BY version"
)
_LATEST_PUBLISHED = (
    "SELECT version FROM nexoro.agent_publications WHERE tenant_id = %s AND agent_id = %s "
    "ORDER BY seq DESC LIMIT 1"
)
_CURRENT_VERSION = (
    f"SELECT {_VERSION_COLUMNS} FROM nexoro.agent_versions WHERE tenant_id = %s AND agent_id = %s "
    "AND version = (SELECT p.version FROM nexoro.agent_publications AS p "
    "WHERE p.tenant_id = %s AND p.agent_id = %s ORDER BY p.seq DESC LIMIT 1)"
)
_INSERT_PUBLICATION = (
    "INSERT INTO nexoro.agent_publications (tenant_id, agent_id, version, published_by) "
    "VALUES (%s, %s, %s, %s)"
)
_KNOWN = {"23505": ConflictError}  # a numbering clash that slipped the lock: retry

Row = Sequence[Any]


def _sqlstate(error: BaseException) -> str | None:
    state = getattr(getattr(error, "orig", error), "sqlstate", None)
    return state if isinstance(state, str) else None


def _as_agent(row: Row, tenant_id: UUID) -> Agent:
    agent = Agent(
        id=row[0],
        tenant_id=row[1],
        name=row[2],
        description=row[3],
        instructions=row[4],
        enabled=row[5],
        created_at=row[6],
        updated_at=row[7],
        coordinator=row[8],
        role=row[9],
        lifecycle=row[10],
        parent_agent_id=row[11],
        staff_stopped=row[12],
    )
    if agent.tenant_id != tenant_id:  # RLS never returns this; refuse if it ever did
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return agent


def _as_version(row: Row, tenant_id: UUID) -> AgentVersion:
    version = AgentVersion(
        agent_id=row[0],
        tenant_id=row[1],
        version=row[2],
        instructions=row[3],
        created_by=row[4],
        created_at=row[5],
        tier=row[6],
    )
    if version.tenant_id != tenant_id:  # RLS never returns this; refuse if it ever did
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return version


class PostgresAgentRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, sql: str, params: tuple[object, ...]) -> list[Row]:
        """One transaction as the verified (user, tenant). Raises only the 503 exception."""
        try:
            with self._engine.begin() as connection:
                return self._execute(connection, principal, sql, params)
        except InfrastructureUnavailableError:
            raise
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            reason = (
                InfrastructureReason.PRINCIPAL_REJECTED
                if _sqlstate(error) == _INSUFFICIENT_PRIVILEGE
                else InfrastructureReason.DATABASE
            )
            logger.warning("agent query failed (%s)", reason.value)  # the category only
            raise InfrastructureUnavailableError(reason) from None

    def _execute(
        self,
        connection: Connection,
        principal: TenantPrincipal,
        sql: str,
        params: tuple[object, ...],
    ) -> list[Row]:
        txid = connection.exec_driver_sql(_TXID).scalar_one()
        token = self._signer.sign(principal.user_id, principal.tenant.tenant_id, int(txid))
        connection.exec_driver_sql(_SET_CONTEXT, (token,))
        return [tuple(row) for row in connection.exec_driver_sql(sql, params).all()]

    def create(self, principal: TenantPrincipal, data: AgentCreate) -> Agent:
        """The agent, its immutable version 1 and the publication of version 1: ONE transaction.
        Any failure rolls all three back, so no agent can exist without a published version."""
        tenant_id = principal.tenant.tenant_id
        agent_id = uuid4()

        def work(c: Connection) -> Agent:
            require_agent_room(c, tenant_id)
            rows = _rows(
                c,
                _INSERT,
                (
                    agent_id,
                    tenant_id,
                    data.name,
                    data.description,
                    data.instructions,
                    data.enabled,
                    data.coordinator,
                    data.role,
                    data.parent_agent_id,
                ),
            )
            if len(rows) != 1:
                raise _corrupt()
            c.exec_driver_sql(
                _INSERT_FIRST_VERSION,
                (agent_id, tenant_id, data.instructions, principal.user_id, data.tier),
            )
            c.exec_driver_sql(_INSERT_PUBLICATION, (tenant_id, agent_id, 1, principal.user_id))
            return _as_agent(rows[0], tenant_id)

        created: Agent = self._tx(principal, work)
        return created

    def get(self, principal: TenantPrincipal, agent_id: UUID) -> Agent | None:
        tenant_id = principal.tenant.tenant_id
        rows = self._run(principal, _GET, (tenant_id, agent_id))
        if len(rows) > 1:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
        return _as_agent(rows[0], tenant_id) if rows else None

    def list(self, principal: TenantPrincipal) -> list[Agent]:
        tenant_id = principal.tenant.tenant_id
        return [_as_agent(row, tenant_id) for row in self._run(principal, _LIST, (tenant_id,))]

    # ------------------------------------------------------------------ immutable versions

    def _tx(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def create_version(
        self, principal: TenantPrincipal, agent_id: UUID, instructions: str, tier: Tier = "worker"
    ) -> AgentVersion | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> AgentVersion | None:
            # the agent row lock serialises numbering: a second creator waits, then sees the first
            if not _rows(c, _LOCK_AGENT, (tenant, agent_id)):
                return None
            rows = _rows(
                c,
                _INSERT_VERSION,
                (agent_id, tenant, tenant, agent_id, instructions, principal.user_id, tier),
            )
            if len(rows) != 1:
                raise _corrupt()
            return _as_version(rows[0], tenant)

        result: AgentVersion | None = self._tx(principal, work)
        return result

    def get_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None:
        tenant = principal.tenant.tenant_id
        rows = self._tx(principal, lambda c: _rows(c, _GET_VERSION, (tenant, agent_id, version)))
        return _as_version(rows[0], tenant) if rows else None

    def list_versions(
        self, principal: TenantPrincipal, agent_id: UUID
    ) -> builtins.list[AgentVersion]:
        tenant = principal.tenant.tenant_id
        rows = self._tx(principal, lambda c: _rows(c, _LIST_VERSIONS, (tenant, agent_id)))
        return [_as_version(r, tenant) for r in rows]

    def current_version(self, principal: TenantPrincipal, agent_id: UUID) -> AgentVersion | None:
        tenant = principal.tenant.tenant_id
        args = (tenant, agent_id, tenant, agent_id)
        rows = self._tx(principal, lambda c: _rows(c, _CURRENT_VERSION, args))
        if len(rows) > 1:
            raise _corrupt()
        return _as_version(rows[0], tenant) if rows else None

    def publish_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> AgentVersion | None:
            if not _rows(c, _LOCK_AGENT, (tenant, agent_id)):  # serialises concurrent publishers
                return None
            found = _rows(c, _GET_VERSION, (tenant, agent_id, version))
            if not found:
                return None
            latest = _rows(c, _LATEST_PUBLISHED, (tenant, agent_id))
            if not latest or int(latest[0][0]) != version:  # already current: nothing to record
                c.exec_driver_sql(
                    _INSERT_PUBLICATION, (tenant, agent_id, version, principal.user_id)
                )
            return _as_version(found[0], tenant)

        result: AgentVersion | None = self._tx(principal, work)
        return result

    def update(
        self, principal: TenantPrincipal, agent_id: UUID, changes: AgentUpdate
    ) -> Agent | None:
        fields = changes.changed()
        if not fields:  # nothing to change: the agent as it is
            return self.get(principal, agent_id)
        assigned = [name for name in _EDITABLE if name in fields]
        tenant_id = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.agents SET "
            + ", ".join(f"{name} = %s" for name in assigned)
            + ", updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
            + f"RETURNING {_COLUMNS}"
        )
        rows = self._run(principal, sql, (*(fields[n] for n in assigned), tenant_id, agent_id))
        if len(rows) > 1:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
        return _as_agent(rows[0], tenant_id) if rows else None
