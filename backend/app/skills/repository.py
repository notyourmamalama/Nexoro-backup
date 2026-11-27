"""Tenant-scoped skill storage. Every method takes the verified ``TenantPrincipal`` and can only see
that tenant's rows; there is no method that reads across tenants.

``InMemoryRepository`` is for tests. ``app.skills.postgres`` is the real one. Both enforce the same
rules: versions are immutable and numbered 1, 2, 3...; an agent holds at most one version of a
skill (a second assignment of the same skill is a ``ConflictError``, also for another version);
and an assignment can only name a version of a skill of the SAME tenant.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.skills.errors import ConflictError
from app.skills.models import (
    AssignedSkill,
    Assignment,
    Skill,
    SkillCreate,
    SkillUpdate,
    SkillVersion,
    SkillVersionCreate,
)


class SkillRepository(Protocol):
    def create_skill(self, principal: TenantPrincipal, data: SkillCreate) -> Skill: ...

    def get_skill(self, principal: TenantPrincipal, skill_id: UUID) -> Skill | None: ...

    def list_skills(self, principal: TenantPrincipal) -> list[Skill]: ...

    def update_skill(
        self, principal: TenantPrincipal, skill_id: UUID, changes: SkillUpdate
    ) -> Skill | None: ...

    def publish_version(
        self, principal: TenantPrincipal, skill_id: UUID, data: SkillVersionCreate
    ) -> SkillVersion | None: ...

    def get_version(
        self, principal: TenantPrincipal, skill_id: UUID, version: int
    ) -> SkillVersion | None: ...

    def assign(
        self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID, version: int
    ) -> Assignment: ...

    def unassign(self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID) -> bool: ...

    def list_assignments(
        self, principal: TenantPrincipal, agent_id: UUID
    ) -> list[AssignedSkill]: ...


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._skills: dict[tuple[UUID, UUID], Skill] = {}  # (tenant, skill)
        self._versions: dict[tuple[UUID, UUID, int], SkillVersion] = {}  # (tenant, skill, version)
        self._assignments: dict[tuple[UUID, UUID, UUID], Assignment] = {}  # (tenant, agent, skill)

    def create_skill(self, principal: TenantPrincipal, data: SkillCreate) -> Skill:
        tenant, now = principal.tenant.tenant_id, self._clock()
        skill = Skill(
            id=uuid4(),
            tenant_id=tenant,
            name=data.name,
            description=data.description,
            enabled=data.enabled,
            latest_version=1,
            created_at=now,
            updated_at=now,
        )
        self._skills[(tenant, skill.id)] = skill
        self._store_version(tenant, skill.id, 1, data, now)
        return skill

    def _store_version(
        self,
        tenant: UUID,
        skill_id: UUID,
        number: int,
        data: SkillVersionCreate | SkillCreate,
        now: datetime,
    ) -> SkillVersion:
        version = SkillVersion(
            skill_id=skill_id,
            tenant_id=tenant,
            version=number,
            created_at=now,
            instructions=data.instructions,
            required_tools=data.required_tools,
            input_schema=data.input_schema,
            output_schema=data.output_schema,
        )
        self._versions[(tenant, skill_id, number)] = version
        return version

    def get_skill(self, principal: TenantPrincipal, skill_id: UUID) -> Skill | None:
        return self._skills.get((principal.tenant.tenant_id, skill_id))

    def list_skills(self, principal: TenantPrincipal) -> list[Skill]:
        tenant = principal.tenant.tenant_id
        rows = [s for (t, _), s in self._skills.items() if t == tenant]
        return sorted(rows, key=lambda s: (s.created_at, str(s.id)))

    def update_skill(
        self, principal: TenantPrincipal, skill_id: UUID, changes: SkillUpdate
    ) -> Skill | None:
        key = (principal.tenant.tenant_id, skill_id)
        current = self._skills.get(key)
        fields = changes.model_dump(exclude_none=True)
        if current is None or not fields:
            return current
        changed = current.model_copy(update={**fields, "updated_at": self._clock()})
        self._skills[key] = changed
        return changed

    def publish_version(
        self, principal: TenantPrincipal, skill_id: UUID, data: SkillVersionCreate
    ) -> SkillVersion | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        current = self._skills.get((tenant, skill_id))
        if current is None:
            return None
        number = current.latest_version + 1
        self._skills[(tenant, skill_id)] = current.model_copy(
            update={"latest_version": number, "updated_at": now}
        )
        return self._store_version(tenant, skill_id, number, data, now)

    def get_version(
        self, principal: TenantPrincipal, skill_id: UUID, version: int
    ) -> SkillVersion | None:
        return self._versions.get((principal.tenant.tenant_id, skill_id, version))

    def assign(
        self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID, version: int
    ) -> Assignment:
        tenant = principal.tenant.tenant_id
        if (tenant, skill_id, version) not in self._versions:  # another tenant's is "not found"
            raise TenantNotFoundError
        key = (tenant, agent_id, skill_id)
        if key in self._assignments:
            raise ConflictError
        assignment = Assignment(
            agent_id=agent_id, skill_id=skill_id, version=version, assigned_at=self._clock()
        )
        self._assignments[key] = assignment
        return assignment

    def unassign(self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID) -> bool:
        return (
            self._assignments.pop((principal.tenant.tenant_id, agent_id, skill_id), None)
            is not None
        )

    def list_assignments(self, principal: TenantPrincipal, agent_id: UUID) -> list[AssignedSkill]:
        tenant = principal.tenant.tenant_id
        out: list[AssignedSkill] = []
        for (t, a, skill_id), assignment in self._assignments.items():
            if t == tenant and a == agent_id:
                out.append(
                    AssignedSkill(
                        agent_id=agent_id,
                        skill_id=skill_id,
                        skill_name=self._skills[(tenant, skill_id)].name,
                        assigned_at=assignment.assigned_at,
                        skill=self._versions[(tenant, skill_id, assignment.version)],
                    )
                )
        return sorted(out, key=lambda x: (x.assigned_at, str(x.skill_id)))
