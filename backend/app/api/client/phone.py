# ruff: noqa: E501 - prose docstrings
"""Owner phone number operations and the call list, under ``/api/v1/client/tenants/{tenant_id}/phone``
(S4-T19a). ``PhoneService`` decides who may do what (owner: every operation; owner or member: read
calls). Nothing here places a call, and no route returns a credential or a transcript."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.repository import AgentRepository
from app.api.client.agents import get_agent_repository
from app.api.client.channels import get_channel_repository, get_channel_service
from app.api.client.connectors import (
    get_connection_service,
    get_connector_repository,
    get_tool_registry,
)
from app.api.client.tasks import get_task_repository, get_task_service
from app.api.deps import no_store, parse_tenant_id, require
from app.comms.models import CallSession, Channel, PhoneNumber
from app.comms.phone import PhoneService
from app.comms.repository import ChannelRepository
from app.comms.service import ChannelService
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import Permission, TenantPrincipal
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskService

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}/phone",
    tags=["phone"],
    dependencies=[Depends(no_store)],
)
Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_phone_service(
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
    connector_repository: Annotated[ConnectorRepository, Depends(get_connector_repository)],
    connections: Annotated[ConnectionService, Depends(get_connection_service)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    channels: Annotated[ChannelService, Depends(get_channel_service)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
    task_repository: Annotated[TaskRepository, Depends(get_task_repository)],
) -> PhoneService:
    return PhoneService(
        repository,
        connector_repository,
        connections,
        registry,
        agents,
        channels,
        tasks,
        task_repository,
    )


Phones = Annotated[PhoneService, Depends(get_phone_service)]
IDENTITY = r"^[A-Za-z0-9_-]{1,200}$"


class NumberProvision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID  # the ORGANISATION connection
    agent_id: UUID
    identity_id: str = Field(pattern=IDENTITY)  # the agent's identity at the provider
    state: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")  # a US state


class NumberMove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID
    identity_id: str = Field(pattern=IDENTITY)


class NumberLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID  # the agent's own key connection
    webhook_base_url: str = Field(pattern=r"^https://[^/\s]+/?$", max_length=300)


class ReleaseRequest(BaseModel):
    approval_id: UUID
    payload_digest: str


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: UUID


@router.post("/numbers", response_model=PhoneNumber, status_code=status.HTTP_201_CREATED)
def provision_number(principal: Principal, service: Phones, body: NumberProvision) -> PhoneNumber:
    return service.provision(
        principal, body.connection_id, body.agent_id, body.identity_id, body.state
    )


@router.get("/numbers/{number_id}", response_model=PhoneNumber)
def read_number(number_id: str, principal: Principal, service: Phones) -> PhoneNumber:
    return service.number(principal, parse_tenant_id(number_id))


@router.post("/numbers/{number_id}/verify", response_model=PhoneNumber)
def verify_number(number_id: str, principal: Principal, service: Phones) -> PhoneNumber:
    return service.verify(principal, parse_tenant_id(number_id))


@router.post("/numbers/{number_id}/move", response_model=PhoneNumber)
def move_number(
    number_id: str, principal: Principal, service: Phones, body: NumberMove
) -> PhoneNumber:
    return service.move(principal, parse_tenant_id(number_id), body.agent_id, body.identity_id)


@router.post("/numbers/{number_id}/link", response_model=Channel)
def link_number(number_id: str, principal: Principal, service: Phones, body: NumberLink) -> Channel:
    return service.link(
        principal, parse_tenant_id(number_id), body.connection_id, body.webhook_base_url
    )


@router.post("/numbers/{number_id}/release-request", response_model=ReleaseRequest)
def request_release(
    number_id: str, principal: Principal, service: Phones, request: Request
) -> ReleaseRequest:
    """Ask for approval; decide it on the approvals route, then call ``release``."""
    service.number(principal, parse_tenant_id(number_id))  # owner and tenant checked first
    identities = getattr(request.app.state, "webhook_identities", None)
    identity = identities(principal.tenant.tenant_id) if identities is not None else None
    if identity is None:
        raise HTTPException(status_code=503)  # no platform identity to ask for the approval with
    approval = service.request_release(principal, identity, parse_tenant_id(number_id))
    return ReleaseRequest(approval_id=approval.id, payload_digest=approval.payload_digest)


@router.post("/numbers/{number_id}/release", response_model=PhoneNumber)
def release_number(
    number_id: str, principal: Principal, service: Phones, body: Release
) -> PhoneNumber:
    return service.release(principal, parse_tenant_id(number_id), body.approval_id)


@router.get("/calls", response_model=list[CallSession])
def list_calls(
    principal: Principal, service: Phones, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[CallSession]:
    return service.calls(principal, limit)
