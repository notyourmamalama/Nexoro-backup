"""Skill routes under ``/api/v1/client/tenants/{tenant_id}``: the skills themselves and the
assignments of skill versions to agents. Guarded like every client route."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status

from app.agents.repository import AgentRepository
from app.api.client.agents import get_agent_repository
from app.api.deps import no_store, parse_tenant_id, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.skills.models import (
    AssignedSkill,
    AssignedSkillOut,
    AssignmentCreate,
    Skill,
    SkillCreate,
    SkillDetailOut,
    SkillOut,
    SkillUpdate,
    SkillVersion,
    SkillVersionCreate,
    SkillVersionOut,
)
from app.skills.repository import SkillRepository
from app.skills.service import SkillService

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["skills"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_skill_repository(request: Request) -> SkillRepository:
    """The repository ``create_app(skills=...)`` installed; with none, 503 (no fallback)."""
    installed: SkillRepository | None = getattr(request.app.state, "skill_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_skill_service(
    skills: Annotated[SkillRepository, Depends(get_skill_repository)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
) -> SkillService:
    return SkillService(skills, agents)


Service = Annotated[SkillService, Depends(get_skill_service)]


def _uuid(raw: str) -> UUID:
    """A malformed id is a 404 like an unknown one (``parse_tenant_id`` is the strict parser)."""
    return parse_tenant_id(raw)


def _skill_out(skill: Skill) -> SkillOut:
    return SkillOut.model_validate(skill.model_dump(exclude={"tenant_id"}))


def _version_out(version: SkillVersion) -> SkillVersionOut:
    return SkillVersionOut.model_validate(version.model_dump(exclude={"tenant_id"}))


def _detail(skill: Skill, latest: SkillVersion) -> SkillDetailOut:
    return SkillDetailOut(**_skill_out(skill).model_dump(), latest=_version_out(latest))


def _assigned_out(item: AssignedSkill) -> AssignedSkillOut:
    return AssignedSkillOut(
        skill_id=item.skill_id,
        skill_name=item.skill_name,
        version=item.skill.version,
        assigned_at=item.assigned_at,
        skill=_version_out(item.skill),
    )


# ---------------------------------------------------------------------- skills


@router.post("/skills", response_model=SkillDetailOut, status_code=status.HTTP_201_CREATED)
def create_skill(principal: Principal, service: Service, body: SkillCreate) -> SkillDetailOut:
    return _detail(*service.create(principal, body))


@router.get("/skills", response_model=list[SkillOut])
def list_skills(principal: Principal, service: Service) -> list[SkillOut]:
    return [_skill_out(s) for s in service.list_all(principal)]


@router.get("/skills/{skill_id}", response_model=SkillDetailOut)
def read_skill(skill_id: str, principal: Principal, service: Service) -> SkillDetailOut:
    return _detail(*service.get(principal, _uuid(skill_id)))


@router.patch("/skills/{skill_id}", response_model=SkillOut)
def update_skill(
    skill_id: str, principal: Principal, service: Service, body: SkillUpdate
) -> SkillOut:
    return _skill_out(service.update(principal, _uuid(skill_id), body))


@router.post(
    "/skills/{skill_id}/versions",
    response_model=SkillVersionOut,
    status_code=status.HTTP_201_CREATED,
)
def publish_version(
    skill_id: str, principal: Principal, service: Service, body: SkillVersionCreate
) -> SkillVersionOut:
    return _version_out(service.publish_version(principal, _uuid(skill_id), body))


@router.get("/skills/{skill_id}/versions/{version}", response_model=SkillVersionOut)
def read_version(
    skill_id: str, version: int, principal: Principal, service: Service
) -> SkillVersionOut:
    return _version_out(service.get_version(principal, _uuid(skill_id), version))


# ---------------------------------------------------------------------- assignments


@router.post(
    "/agents/{agent_id}/skills",
    response_model=AssignedSkillOut,
    status_code=status.HTTP_201_CREATED,
)
def assign_skill(
    agent_id: str, principal: Principal, service: Service, body: AssignmentCreate
) -> AssignedSkillOut:
    return _assigned_out(service.assign(principal, _uuid(agent_id), body.skill_id, body.version))


@router.get("/agents/{agent_id}/skills", response_model=list[AssignedSkillOut])
def list_assigned_skills(
    agent_id: str, principal: Principal, service: Service
) -> list[AssignedSkillOut]:
    return [_assigned_out(a) for a in service.assigned(principal, _uuid(agent_id))]


@router.delete("/agents/{agent_id}/skills/{skill_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_assignment(
    agent_id: str, skill_id: str, principal: Principal, service: Service
) -> Response:
    service.unassign(principal, _uuid(agent_id), _uuid(skill_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
