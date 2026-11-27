"""Agent operations for an authorized tenant principal.

The tenant always comes from the verified ``TenantPrincipal`` (the membership directory), never from
a path, body or token. Reading is open to every member (the route guard already required
``tenant.read``); changing needs owner or member. A missing agent and an agent of another tenant are
the same answer (404), so the existence of other tenants' agents is never revealed.
"""

from uuid import UUID

from app.agents.models import (
    Agent,
    AgentCreate,
    AgentLifecycle,
    AgentUpdate,
    AgentVersion,
    AgentVersionCreate,
)
from app.agents.repository import AgentRepository
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.skills.errors import ConflictError

# shortcut: a role check, not a registry permission. The frozen ``Permission`` enum has only
# ``tenant.read`` (docs/PHASE2_CONTRACT.md); move this into ``app.policy`` once the director amends
# the contract with agent permissions.
MANAGE_ROLES = frozenset({TenantRole.OWNER, TenantRole.MEMBER})
# Designating a coordinator grants orchestration and delegation, so only the owner may set or
# change it (create, promote or demote); a member manages agents but never who may coordinate.
COORDINATOR_ROLES = frozenset({TenantRole.OWNER})


class AgentService:
    def __init__(self, repository: AgentRepository) -> None:
        self._repository = repository

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    @staticmethod
    def _require_coordinator_right(principal: TenantPrincipal, requested: bool | None) -> None:
        """Any explicit ``coordinator`` value needs the owner; None changes nothing."""
        if requested is not None and principal.tenant.role not in COORDINATOR_ROLES:
            raise PermissionDeniedError

    def _check_parent(
        self, principal: TenantPrincipal, parent_id: UUID, child_id: UUID | None
    ) -> None:
        """The parent is a live agent of THIS tenant and the hierarchy stays a tree: a cycle (an
        agent that would sit above itself) is refused."""
        seen: set[UUID] = set()
        current: UUID | None = parent_id
        while current is not None:
            if current == child_id or current in seen or len(seen) > 50:
                raise ConflictError
            seen.add(current)
            parent = self._repository.get(principal, current)
            if parent is None:
                raise TenantNotFoundError  # another tenant's agent looks absent
            if current == parent_id and parent.lifecycle is not AgentLifecycle.ACTIVE:
                raise ConflictError
            current = parent.parent_agent_id

    def create(self, principal: TenantPrincipal, data: AgentCreate) -> Agent:
        """The agent with its version 1 already published: one atomic repository operation."""
        self._require_manage(principal)
        self._require_coordinator_right(principal, True if data.coordinator else None)
        if data.parent_agent_id is not None:
            self._require_coordinator_right(principal, True)  # the hierarchy is the owner's to set
            self._check_parent(principal, data.parent_agent_id, None)
        return self._repository.create(principal, data)

    # ------------------------------------------------------------------ versions

    def create_version(
        self, principal: TenantPrincipal, agent_id: UUID, data: AgentVersionCreate
    ) -> AgentVersion:
        """A new immutable version; with ``publish`` it also becomes the current one."""
        self._require_manage(principal)
        agent = self.get(principal, agent_id)
        tier = data.tier
        if (
            tier is None
        ):  # inherit the current version's tier; an agent never silently gets stronger
            current = self._repository.current_version(principal, agent_id)
            tier = current.tier if current else "worker"
        made = self._repository.create_version(
            principal, agent_id, data.instructions or agent.instructions, tier
        )
        if made is None:
            raise TenantNotFoundError
        return self.publish(principal, agent_id, made.version) if data.publish else made

    def publish(self, principal: TenantPrincipal, agent_id: UUID, version: int) -> AgentVersion:
        self._require_manage(principal)
        published = self._repository.publish_version(principal, agent_id, version)
        if published is None:
            raise TenantNotFoundError  # no such agent or version, or another tenant's
        return published

    def get_version(self, principal: TenantPrincipal, agent_id: UUID, version: int) -> AgentVersion:
        found = self._repository.get_version(principal, agent_id, version)
        if found is None:
            raise TenantNotFoundError
        return found

    def list_versions(self, principal: TenantPrincipal, agent_id: UUID) -> list[AgentVersion]:
        self.get(principal, agent_id)  # 404 for an unknown agent, not an empty list
        return self._repository.list_versions(principal, agent_id)

    def published_number(self, principal: TenantPrincipal, agent_id: UUID) -> int | None:
        found = self._repository.current_version(principal, agent_id)
        return found.version if found else None

    def current_version(self, principal: TenantPrincipal, agent_id: UUID) -> AgentVersion:
        """The published version. An agent with none is a 409, never some other version."""
        self.get(principal, agent_id)
        current = self._repository.current_version(principal, agent_id)
        if current is None:
            raise ConflictError
        return current

    def get(self, principal: TenantPrincipal, agent_id: UUID) -> Agent:
        agent = self._repository.get(principal, agent_id)
        if agent is None:
            raise TenantNotFoundError
        return agent

    def list(self, principal: TenantPrincipal) -> list[Agent]:
        return self._repository.list(principal)

    def update(self, principal: TenantPrincipal, agent_id: UUID, changes: AgentUpdate) -> Agent:
        self._require_manage(principal)
        self._require_coordinator_right(principal, changes.coordinator)
        current = self._repository.get(principal, agent_id)
        if current is None:
            raise TenantNotFoundError
        if current.lifecycle is AgentLifecycle.RETIRED:
            raise ConflictError  # retirement is final: nothing about a retired agent changes
        if "parent_agent_id" in changes.model_fields_set:
            self._require_coordinator_right(principal, True)  # the hierarchy is the owner's to set
            if changes.parent_agent_id is not None:
                self._check_parent(principal, changes.parent_agent_id, agent_id)
        if changes.lifecycle is not None:
            self._require_coordinator_right(principal, True)  # retiring an identity is the owner's
            if changes.lifecycle is AgentLifecycle.RETIRED:
                changes = changes.model_copy(update={"enabled": False})  # retired never runs
            else:
                changes = changes.model_copy(
                    update={"lifecycle": None}
                )  # retired only moves one way
        agent = self._repository.update(principal, agent_id, changes)
        if agent is None:
            raise TenantNotFoundError
        return agent
