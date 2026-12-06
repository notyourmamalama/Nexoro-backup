"""Agent routes: ``/api/v1/client/tenants/{tenant_id}/agents``. Guarded like every client route."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.agents.models import (
    Agent,
    AgentCreate,
    AgentOut,
    AgentUpdate,
    AgentVersion,
    AgentVersionCreate,
    AgentVersionOut,
)
from app.agents.repository import AgentRepository
from app.agents.service import AgentService
from app.api.deps import no_store, parse_tenant_id, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}/agents",
    tags=["agents"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_agent_repository(request: Request) -> AgentRepository:
    """The repository ``create_app(agents=...)`` installed. With none installed the agent routes
    answer 503: there is no in-memory fallback, so nothing can be silently lost."""
    installed: AgentRepository | None = getattr(request.app.state, "agent_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_agent_service(
    repository: Annotated[AgentRepository, Depends(get_agent_repository)],
) -> AgentService:
    return AgentService(repository)


Service = Annotated[AgentService, Depends(get_agent_service)]


def _out(agent: Agent) -> AgentOut:
    return AgentOut.model_validate(agent.model_dump(exclude={"tenant_id", "staff_stopped"}))


@router.post("", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
def create_agent(principal: Principal, service: Service, body: AgentCreate) -> AgentOut:
    return _out(service.create(principal, body))


@router.get("", response_model=list[AgentOut])
def list_agents(principal: Principal, service: Service) -> list[AgentOut]:
    return [_out(a) for a in service.list(principal)]


@router.get("/{agent_id}", response_model=AgentOut)
def read_agent(agent_id: str, principal: Principal, service: Service) -> AgentOut:
    # A malformed id is a 404 like an unknown one (``parse_tenant_id`` is the strict UUID parser).
    return _out(service.get(principal, parse_tenant_id(agent_id)))


def _version_out(version: AgentVersion, current: int | None) -> AgentVersionOut:
    return AgentVersionOut(
        agent_id=version.agent_id,
        version=version.version,
        instructions=version.instructions,
        tier=version.tier,
        created_at=version.created_at,
        current=version.version == current,
    )


@router.post(
    "/{agent_id}/versions", response_model=AgentVersionOut, status_code=status.HTTP_201_CREATED
)
def create_version(
    agent_id: str, principal: Principal, service: Service, body: AgentVersionCreate
) -> AgentVersionOut:
    made = service.create_version(principal, parse_tenant_id(agent_id), body)
    return _version_out(made, service.published_number(principal, made.agent_id))


@router.get("/{agent_id}/versions", response_model=list[AgentVersionOut])
def list_versions(agent_id: str, principal: Principal, service: Service) -> list[AgentVersionOut]:
    agent = parse_tenant_id(agent_id)
    current = service.published_number(principal, agent)
    return [_version_out(v, current) for v in service.list_versions(principal, agent)]


@router.get("/{agent_id}/versions/current", response_model=AgentVersionOut)
def read_current_version(agent_id: str, principal: Principal, service: Service) -> AgentVersionOut:
    """409 while the agent has no published version: there is no fallback to another one."""
    found = service.current_version(principal, parse_tenant_id(agent_id))
    return _version_out(found, found.version)


@router.get("/{agent_id}/versions/{version}", response_model=AgentVersionOut)
def read_version(
    agent_id: str, version: int, principal: Principal, service: Service
) -> AgentVersionOut:
    agent = parse_tenant_id(agent_id)
    found = service.get_version(principal, agent, version)
    return _version_out(found, service.published_number(principal, agent))


@router.post("/{agent_id}/versions/{version}/publish", response_model=AgentVersionOut)
def publish_version(
    agent_id: str, version: int, principal: Principal, service: Service
) -> AgentVersionOut:
    published = service.publish(principal, parse_tenant_id(agent_id), version)
    return _version_out(published, published.version)


@router.patch("/{agent_id}", response_model=AgentOut)
def update_agent(
    agent_id: str, principal: Principal, service: Service, body: AgentUpdate
) -> AgentOut:
    return _out(service.update(principal, parse_tenant_id(agent_id), body))
