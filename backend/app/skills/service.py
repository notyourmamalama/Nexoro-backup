"""Skill and assignment operations for an authorized tenant principal.

The tenant always comes from the verified ``TenantPrincipal``, never from a path, body or token.
Reading is open to every member (the route guard already required ``tenant.read``); changing needs
owner or member, the same rule as agents (``MANAGE_ROLES``). A missing object and an object of
another tenant are the same answer (404). Assigning also needs the agent, the skill and the exact
version to exist in the caller's tenant, and refuses a disabled skill (409).
"""

from uuid import UUID

from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
)
from app.skills.errors import ConflictError
from app.skills.models import (
    AssignedSkill,
    Skill,
    SkillCreate,
    SkillUpdate,
    SkillVersion,
    SkillVersionCreate,
)
from app.skills.repository import SkillRepository


class SkillService:
    def __init__(self, skills: SkillRepository, agents: AgentRepository) -> None:
        self._skills = skills
        self._agents = agents

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    # ------------------------------------------------------------------ skills

    def create(self, principal: TenantPrincipal, data: SkillCreate) -> tuple[Skill, SkillVersion]:
        self._require_manage(principal)
        skill = self._skills.create_skill(principal, data)
        return skill, self._version(principal, skill.id, skill.latest_version)

    def get(self, principal: TenantPrincipal, skill_id: UUID) -> tuple[Skill, SkillVersion]:
        skill = self._skills.get_skill(principal, skill_id)
        if skill is None:
            raise TenantNotFoundError
        return skill, self._version(principal, skill.id, skill.latest_version)

    def list_all(self, principal: TenantPrincipal) -> list[Skill]:
        return self._skills.list_skills(principal)

    def update(self, principal: TenantPrincipal, skill_id: UUID, changes: SkillUpdate) -> Skill:
        self._require_manage(principal)
        skill = self._skills.update_skill(principal, skill_id, changes)
        if skill is None:
            raise TenantNotFoundError
        return skill

    def publish_version(
        self, principal: TenantPrincipal, skill_id: UUID, data: SkillVersionCreate
    ) -> SkillVersion:
        self._require_manage(principal)
        version = self._skills.publish_version(principal, skill_id, data)
        if version is None:
            raise TenantNotFoundError
        return version

    def get_version(self, principal: TenantPrincipal, skill_id: UUID, number: int) -> SkillVersion:
        return self._version(principal, skill_id, number)

    def _version(self, principal: TenantPrincipal, skill_id: UUID, number: int) -> SkillVersion:
        version = self._skills.get_version(principal, skill_id, number)
        if version is None:
            raise TenantNotFoundError
        return version

    # ------------------------------------------------------------------ assignments

    def _require_agent(self, principal: TenantPrincipal, agent_id: UUID) -> None:
        if self._agents.get(principal, agent_id) is None:
            raise TenantNotFoundError

    def assign(
        self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID, number: int
    ) -> AssignedSkill:
        self._require_manage(principal)
        self._require_agent(principal, agent_id)
        skill = self._skills.get_skill(principal, skill_id)
        if skill is None:
            raise TenantNotFoundError
        version = self._version(principal, skill_id, number)
        if not skill.enabled:
            raise ConflictError  # a disabled skill takes no new assignments; existing ones stay
        assignment = self._skills.assign(principal, agent_id, skill_id, number)
        return AssignedSkill(
            agent_id=agent_id,
            skill_id=skill_id,
            skill_name=skill.name,
            assigned_at=assignment.assigned_at,
            skill=version,
        )

    def unassign(self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID) -> None:
        self._require_manage(principal)
        self._require_agent(principal, agent_id)
        if not self._skills.unassign(principal, agent_id, skill_id):
            raise TenantNotFoundError

    def assigned(self, principal: TenantPrincipal, agent_id: UUID) -> list[AssignedSkill]:
        self._require_agent(principal, agent_id)
        return self._skills.list_assignments(principal, agent_id)
