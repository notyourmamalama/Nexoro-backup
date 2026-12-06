"""Connector, connection, tool and execution-history routes under
``/api/v1/client/tenants/{tenant_id}``. Guarded like every client route; the services decide who may
see or change what. No route returns a credential, and there is no route that INVOKES a tool: the
execution boundary (``app.connectors.executor``) is a service call until a worker exists."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.agents.repository import AgentRepository
from app.api.client.agents import get_agent_repository
from app.api.client.skills import get_skill_repository
from app.api.deps import no_store, parse_tenant_id, require
from app.connectors.crypto import CredentialCipher
from app.connectors.executor import ToolExecutor
from app.connectors.gmail import GmailProvider
from app.connectors.models import (
    AgentToolAccess,
    ConnectionEvent,
    ConnectionOut,
    ConnectionStatus,
    ConnectionUpdate,
    ConnectorOut,
    ExecutionOut,
    GrantCreate,
    GrantOut,
    OAuthComplete,
    OAuthStart,
    OAuthStartOut,
    ToolOut,
)
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService, connection_out, tool_out
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.skills.repository import SkillRepository

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["connectors"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Limit = Annotated[int, Query(ge=1, le=200)]


def get_connector_repository(request: Request) -> ConnectorRepository:
    """The repository ``create_app(connectors=...)`` installed; with none, 503 (no fallback)."""
    installed: ConnectorRepository | None = getattr(request.app.state, "connector_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_tool_registry(request: Request) -> ToolRegistry:
    """The registry the app was built with; the default knows Gmail, unconfigured (so the catalog
    can be listed but no account can be connected)."""
    registry: ToolRegistry | None = getattr(request.app.state, "tool_registry", None)
    return registry if registry is not None else ToolRegistry([GmailProvider(None)])


def get_connection_service(
    repository: Annotated[ConnectorRepository, Depends(get_connector_repository)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    request: Request,
) -> ConnectionService:
    cipher: CredentialCipher | None = getattr(request.app.state, "credential_cipher", None)
    return ConnectionService(repository, registry, cipher, agents=agents)


def get_tool_executor(
    repository: Annotated[ConnectorRepository, Depends(get_connector_repository)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    connections: Annotated[ConnectionService, Depends(get_connection_service)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    skills: Annotated[SkillRepository, Depends(get_skill_repository)],
    request: Request,
) -> ToolExecutor:
    tasks = getattr(request.app.state, "task_repository", None)
    return ToolExecutor(repository, registry, connections, agents, skills, tasks)


Connections = Annotated[ConnectionService, Depends(get_connection_service)]
Executor = Annotated[ToolExecutor, Depends(get_tool_executor)]


def _uuid(raw: str) -> UUID:
    """A malformed id is a 404 like an unknown one (``parse_tenant_id`` is the strict parser)."""
    return parse_tenant_id(raw)


# ---------------------------------------------------------------------- catalog


@router.get("/connectors", response_model=list[ConnectorOut])
def list_connectors(principal: Principal, service: Connections) -> list[ConnectorOut]:
    return service.connectors()


@router.get("/tools", response_model=list[ToolOut])
def list_tools(
    principal: Principal, service: Connections, connector_id: str | None = None
) -> list[ToolOut]:
    return [tool_out(t) for t in service.tools(connector_id)]


@router.get("/tools/{tool_id}", response_model=ToolOut)
def read_tool(tool_id: str, principal: Principal, service: Connections) -> ToolOut:
    return tool_out(service.tool(tool_id))


@router.get("/agents/{agent_id}/tools", response_model=list[AgentToolAccess])
def agent_tools(agent_id: str, principal: Principal, executor: Executor) -> list[AgentToolAccess]:
    return executor.agent_tools(principal, _uuid(agent_id))


# ---------------------------------------------------------------------- connections


@router.post("/connections/oauth/start", response_model=OAuthStartOut)
def start_oauth(principal: Principal, service: Connections, body: OAuthStart) -> OAuthStartOut:
    return service.start_oauth(principal, body)


@router.post(
    "/connections/oauth/complete",
    response_model=ConnectionOut,
    status_code=status.HTTP_201_CREATED,
)
def complete_oauth(
    principal: Principal, service: Connections, body: OAuthComplete
) -> ConnectionOut:
    return connection_out(service.complete_oauth(principal, body))


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(
    principal: Principal,
    service: Connections,
    connection_status: Annotated[ConnectionStatus | None, Query(alias="status")] = None,
    connector_id: str | None = None,
    limit: Limit = 50,
) -> list[ConnectionOut]:
    rows = service.list_connections(
        principal, status=connection_status, connector_id=connector_id, limit=limit
    )
    refused = service.refused_connections(principal)  # after the permission check above
    return [connection_out(c, refused) for c in rows]


@router.get("/connections/{connection_id}", response_model=ConnectionOut)
def read_connection(
    connection_id: str, principal: Principal, service: Connections
) -> ConnectionOut:
    connection = service.get(principal, _uuid(connection_id))
    return connection_out(connection, service.refused_connections(principal))


@router.post("/connections/{connection_id}/revoke", response_model=ConnectionOut)
def revoke_connection(
    connection_id: str, principal: Principal, service: Connections
) -> ConnectionOut:
    return connection_out(service.revoke(principal, _uuid(connection_id)))


@router.post("/connections/{connection_id}/rotate", response_model=ConnectionOut)
def rotate_connection(
    connection_id: str, principal: Principal, service: Connections
) -> ConnectionOut:
    return connection_out(service.rotate(principal, _uuid(connection_id)))


@router.patch("/connections/{connection_id}", response_model=ConnectionOut)
def update_connection(
    connection_id: str, principal: Principal, service: Connections, body: ConnectionUpdate
) -> ConnectionOut:
    return connection_out(service.update(principal, _uuid(connection_id), body))


@router.post("/connections/{connection_id}/expire", response_model=ConnectionOut)
def expire_connection(
    connection_id: str, principal: Principal, service: Connections
) -> ConnectionOut:
    return connection_out(service.expire(principal, _uuid(connection_id)))


@router.get("/connections/{connection_id}/events", response_model=list[ConnectionEvent])
def connection_events(
    connection_id: str, principal: Principal, service: Connections, limit: Limit = 50
) -> list[ConnectionEvent]:
    return service.events(principal, _uuid(connection_id), limit)


# ---------------------------------------------------------------------- per-agent grants


@router.post(
    "/connections/{connection_id}/grants",
    response_model=GrantOut,
    status_code=status.HTTP_201_CREATED,
)
def grant_connection(
    connection_id: str, principal: Principal, service: Connections, body: GrantCreate
) -> GrantOut:
    grant = service.grant(principal, _uuid(connection_id), body.agent_id)
    return GrantOut.model_validate(grant.model_dump(exclude={"tenant_id"}))


@router.get("/connections/{connection_id}/grants", response_model=list[GrantOut])
def list_grants(connection_id: str, principal: Principal, service: Connections) -> list[GrantOut]:
    rows = service.grants(principal, _uuid(connection_id))
    return [GrantOut.model_validate(g.model_dump(exclude={"tenant_id"})) for g in rows]


@router.delete(
    "/connections/{connection_id}/grants/{agent_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_grant(
    connection_id: str, agent_id: str, principal: Principal, service: Connections
) -> Response:
    service.ungrant(principal, _uuid(connection_id), _uuid(agent_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------- execution history


@router.get("/tool-executions", response_model=list[ExecutionOut])
def list_executions(
    principal: Principal,
    service: Connections,
    tool_id: str | None = None,
    agent_id: UUID | None = None,
    task_id: UUID | None = None,
    connection_id: UUID | None = None,
    limit: Limit = 50,
) -> list[ExecutionOut]:
    rows = service.executions(
        principal,
        tool_id=tool_id,
        agent_id=agent_id,
        task_id=task_id,
        connection_id=connection_id,
        limit=limit,
    )
    return [
        ExecutionOut.model_validate(r.model_dump(exclude={"tenant_id", "created_by"})) for r in rows
    ]
