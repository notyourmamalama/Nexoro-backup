"""Tenant-scoped agent storage. Every method takes the verified ``TenantPrincipal`` (user and
tenant from the membership directory) and can only see that tenant's rows: there is no method that
reads across tenants.

``InMemoryAgentRepository`` is for tests. ``PostgresAgentRepository`` (``app.agents.postgres``) is
the real one; it needs the user as well as the tenant because the database verifies a signed
context naming both (DECISIONS S3b).
"""

import builtins
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from app.agents.models import Agent, AgentCreate, AgentUpdate, AgentVersion
from app.core.security.contracts import TenantPrincipal
from app.llm.contracts import Tier


class AgentRepository(Protocol):
    def create(self, principal: TenantPrincipal, data: AgentCreate) -> Agent:
        """The agent, its version 1 and the publication of it, atomically."""
        ...

    def get(self, principal: TenantPrincipal, agent_id: UUID) -> Agent | None: ...

    def list(self, principal: TenantPrincipal) -> list[Agent]: ...

    def update(
        self, principal: TenantPrincipal, agent_id: UUID, changes: AgentUpdate
    ) -> Agent | None: ...

    # ---- immutable versions: only ever inserted; "published" is an append-only record

    def create_version(
        self, principal: TenantPrincipal, agent_id: UUID, instructions: str, tier: Tier = "worker"
    ) -> AgentVersion | None:
        """The next number (1, 2, ...), allocated under a lock on the agent. None: no such agent."""
        ...

    def get_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None: ...

    def list_versions(
        self, principal: TenantPrincipal, agent_id: UUID
    ) -> builtins.list[AgentVersion]: ...

    def current_version(self, principal: TenantPrincipal, agent_id: UUID) -> AgentVersion | None:
        """The most recently published version; None while nothing was ever published."""
        ...

    def publish_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None:
        """Make ``version`` the current one (a no-op when it already is). None: no such version."""
        ...


class InMemoryAgentRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._rows: dict[tuple[UUID, UUID], Agent] = {}  # keyed by (tenant_id, agent_id)
        self._versions: dict[tuple[UUID, UUID, int], AgentVersion] = {}
        self._published: dict[
            tuple[UUID, UUID], list[int]
        ] = {}  # publication history, oldest first
        self._clock = clock
        self._lock = threading.Lock()

    def create_version(
        self, principal: TenantPrincipal, agent_id: UUID, instructions: str, tier: Tier = "worker"
    ) -> AgentVersion | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            if (tenant, agent_id) not in self._rows:
                return None
            number = 1 + max(
                (v for t, a, v in self._versions if (t, a) == (tenant, agent_id)), default=0
            )
            made = AgentVersion(
                agent_id=agent_id, tenant_id=tenant, version=number, instructions=instructions,
                created_by=principal.user_id, created_at=self._clock(), tier=tier,
            )  # fmt: skip
            self._versions[(tenant, agent_id, number)] = made
            return made

    def get_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None:
        return self._versions.get((principal.tenant.tenant_id, agent_id, version))

    def list_versions(
        self, principal: TenantPrincipal, agent_id: UUID
    ) -> builtins.list[AgentVersion]:
        tenant = principal.tenant.tenant_id
        rows = [v for (t, a, _), v in self._versions.items() if (t, a) == (tenant, agent_id)]
        return sorted(rows, key=lambda v: v.version)

    def current_version(self, principal: TenantPrincipal, agent_id: UUID) -> AgentVersion | None:
        history = self._published.get((principal.tenant.tenant_id, agent_id))
        return self.get_version(principal, agent_id, history[-1]) if history else None

    def publish_version(
        self, principal: TenantPrincipal, agent_id: UUID, version: int
    ) -> AgentVersion | None:
        key = (principal.tenant.tenant_id, agent_id)
        with self._lock:
            found = self.get_version(principal, agent_id, version)
            if found is None:
                return None
            history = self._published.setdefault(key, [])
            if not history or history[-1] != version:
                history.append(version)
            return found

    def create(self, principal: TenantPrincipal, data: AgentCreate) -> Agent:
        tenant_id = principal.tenant.tenant_id
        now = self._clock()
        agent = Agent(
            id=uuid4(),
            tenant_id=tenant_id,
            created_at=now,
            updated_at=now,
            **data.model_dump(exclude={"tier"}),
        )
        first = AgentVersion(
            agent_id=agent.id, tenant_id=tenant_id, version=1, instructions=data.instructions,
            created_by=principal.user_id, created_at=now, tier=data.tier,
        )  # fmt: skip
        with self._lock:  # all three or none: everything is built before anything is stored
            self._rows[(tenant_id, agent.id)] = agent
            self._versions[(tenant_id, agent.id, 1)] = first
            self._published[(tenant_id, agent.id)] = [1]
        return agent

    def get(self, principal: TenantPrincipal, agent_id: UUID) -> Agent | None:
        return self._rows.get((principal.tenant.tenant_id, agent_id))

    def list(self, principal: TenantPrincipal) -> list[Agent]:
        tenant_id = principal.tenant.tenant_id
        rows = [a for (t, _), a in self._rows.items() if t == tenant_id]
        return sorted(rows, key=lambda a: (a.created_at, str(a.id)))

    def update(
        self, principal: TenantPrincipal, agent_id: UUID, changes: AgentUpdate
    ) -> Agent | None:
        key = (principal.tenant.tenant_id, agent_id)
        current = self._rows.get(key)
        fields = changes.changed()
        if current is None or not fields:  # nothing to change: the agent as it is
            return current
        changed = current.model_copy(update={**fields, "updated_at": self._clock()})
        self._rows[key] = changed
        return changed
