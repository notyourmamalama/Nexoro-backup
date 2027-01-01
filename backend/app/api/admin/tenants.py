"""``POST /api/v1/admin/tenants``: platform staff create a client workspace with its owner."""

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.admin.integrations import AdminIntegrations
from app.admin.invites import InviteError, SupabaseInviter
from app.admin.monitoring import TaskMonitor, TenantMonitor
from app.admin.postgres import MAX_TOKEN_LIMIT, AdminTenantRepository
from app.agents.models import Description, Instructions, Name, Role
from app.api.deps import no_store, require_platform_admin
from app.core.security.contracts import AdminPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.tenant_context import (
    EntitlementChange,
    PermissionChange,
    PlanDefinition,
    SubscriptionChange,
)
from app.workspace_names import WorkspaceName

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin"],
    dependencies=[Depends(no_store), Depends(require_platform_admin)],
)


class CreateTenantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    owner_user_id: UUID
    status: Literal["active", "suspended"] = "active"
    token_limit: int | None = Field(default=None, ge=1, le=MAX_TOKEN_LIMIT)


class InviteTenantRequest(BaseModel):
    """A client from its owner's EMAIL: Supabase invites the owner, then the client is created."""

    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    email: str = Field(max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s.]{2,}$")
    status: Literal["active", "suspended"] = "active"
    token_limit: int | None = Field(default=None, ge=1, le=MAX_TOKEN_LIMIT)

    @field_validator("email", mode="before")
    @classmethod
    def _normalise(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class InviteTenantResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    owner_user_id: UUID
    name_saved: bool


class CreateTenantResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    name_saved: bool  # false: the client exists, staff give the name again


class RenameTenantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName


class TenantRow(BaseModel):
    id: UUID
    name: str | None
    status: str
    created_at: datetime


class TenantList(BaseModel):
    """``active`` and ``suspended`` count the whole platform, not the page."""

    active: int
    suspended: int
    tenants: list[TenantRow]


class SetTenantStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "suspended"]
    reason: str = Field(min_length=1, max_length=500)


class AddSpecialistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    description: Description = ""
    instructions: Instructions
    tier: Literal["nano", "worker", "boss"] = "worker"
    role: Role = ""


class AddSpecialistResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID


class ConfigureAgentRequest(BaseModel):
    """A new published version of one agent plus, optionally, its token limit (set or clear)."""

    model_config = ConfigDict(extra="forbid")

    instructions: Instructions
    tier: Literal["nano", "worker", "boss"]
    token_limit: int | None = Field(default=None, ge=1, le=MAX_TOKEN_LIMIT)
    clear_token_limit: bool = False


class ConfigureAgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int


class AssignSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: UUID
    version: int = Field(ge=1, le=1_000_000)


class AssignSkillResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools: list[str]  # the tools the pinned skill version grants the agent


class ConnectRequest(BaseModel):
    """An API-key connection. The key is sealed at once and never echoed or logged."""

    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    label: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=8, max_length=500)
    signing_secret: SecretStr | None = Field(default=None, min_length=16, max_length=200)
    webhook_base_url: str | None = Field(
        default=None, pattern=r"^https://[^/\s]+/?$", max_length=300
    )


class ConnectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID


class ProvisionChannelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    display_name: str = Field(min_length=1, max_length=100)
    agent_id: UUID | None = None  # set: dedicated to that agent; absent: shared
    can_send: bool = False


class ProvisionChannelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: UUID
    address: str


class ExecutionState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stopped: bool


class ChannelAccessRequest(BaseModel):
    """Whether the agent may send from the mailbox. A person still approves each message."""

    model_config = ConfigDict(extra="forbid")

    can_send: bool = False


class EntitlementsRequest(BaseModel):
    """A client's features and limits, the whole set each time (null max_agents: no limit)."""

    model_config = ConfigDict(extra="forbid")

    mailboxes_enabled: bool
    max_agents: int | None = Field(default=None, ge=0, le=1_000_000)


class PlanRequest(BaseModel):
    """A catalog plan (null limit: no limit). Changing it leaves clients already on it unchanged."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    mailboxes_enabled: bool
    max_agents: int | None = Field(default=None, ge=0, le=1_000_000)
    max_desktops: int | None = Field(default=None, ge=0, le=1_000_000)
    max_concurrent_tasks: int | None = Field(default=None, ge=1, le=1_000_000)
    active: bool = True


class SubscriptionRequest(BaseModel):
    """A client's plan and whether its contract runs (``active``) or has ended (``canceled``)."""

    model_config = ConfigDict(extra="forbid")

    plan: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,49}$")
    state: Literal["active", "canceled"]


class PlanRow(PlanRequest):
    """A plan as the catalog holds it."""

    code: str


class SubscriptionRow(BaseModel):
    plan: str
    state: str  # a row from before 2027 can also be trialing or past_due; nothing acts on those
    suspended_workspace: bool  # the subscription, not a person, closed the workspace


class LimitsRow(BaseModel):
    mailboxes_enabled: bool
    max_agents: int | None
    max_desktops: int | None
    max_concurrent_tasks: int | None


class ClientPlan(BaseModel):
    """None: no plan was set, or no limits were (everything is allowed)."""

    workspace: Literal["active", "suspended"]
    subscription: SubscriptionRow | None
    limits: LimitsRow | None


class SetAgentStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stopped: bool
    reason: str = Field(min_length=1, max_length=500)


def get_admin_integrations(request: Request) -> AdminIntegrations:
    repository: AdminTenantRepository | None = getattr(request.app.state, "admin_tenants", None)
    registry = getattr(request.app.state, "tool_registry", None)
    if repository is None or registry is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    cipher = getattr(request.app.state, "credential_cipher", None)
    return AdminIntegrations(repository, registry, cipher)


def get_admin_tenants(request: Request) -> AdminTenantRepository:
    installed: AdminTenantRepository | None = getattr(request.app.state, "admin_tenants", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def _enrol(repository: AdminTenantRepository, staff: UUID, tenant: UUID) -> None:
    """List the new client for the worker. A failure leaves a client the worker does not serve
    yet, so staff are told how to retry (the route below)."""
    try:
        repository.enroll_dispatch(staff, tenant)
    except Exception:
        logging.getLogger("nexoro.admin").warning("worker enrolment failed for a new client")
        raise HTTPException(
            502,
            f"Client {tenant} was created but is not served by the worker yet. "
            f"Retry POST /api/v1/admin/tenants/{tenant}/dispatch.",
        ) from None


def _name(repository: AdminTenantRepository, staff: UUID, tenant: UUID, name: str) -> bool:
    """A name that cannot be stored never undoes the client: the answer says it is missing."""
    try:
        repository.set_name(staff, tenant, name)
    except Exception:
        logging.getLogger("nexoro.admin").warning("a new client could not be named")
        return False
    return True


def get_owner_inviter(request: Request) -> SupabaseInviter:
    installed: SupabaseInviter | None = getattr(request.app.state, "owner_inviter", None)
    if installed is None:
        raise HTTPException(503, "Invitations are not configured.")
    return installed


@router.post("/tenants/invite", status_code=201, response_model=InviteTenantResponse)
def invite_tenant(
    body: InviteTenantRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
    inviter: Annotated[SupabaseInviter, Depends(get_owner_inviter)],
) -> InviteTenantResponse:
    """Invite the owner by email, then create the client for the new account. A failed invitation
    creates nothing; a failed creation names the new user so staff can retry with that id."""
    try:
        owner = inviter.invite(body.email)
    except InviteError as error:
        if error.reason == "exists":
            raise HTTPException(
                409, "That address already has an account: create the client with its user id."
            ) from None
        raise HTTPException(502, "The invitation was not sent. Nothing was created.") from None
    try:
        tenant = repository.create_tenant(principal.user_id, owner, body.status, body.token_limit)
    except Exception:
        logging.getLogger("nexoro.admin").warning("client creation failed after an invitation")
        raise HTTPException(
            502,
            f"The invitation was sent but the client was not created. Retry with user id {owner}.",
        ) from None
    named = _name(repository, principal.user_id, tenant, body.name)
    _enrol(repository, principal.user_id, tenant)
    return InviteTenantResponse(tenant_id=tenant, owner_user_id=owner, name_saved=named)


@router.post("/tenants", status_code=201, response_model=CreateTenantResponse)
def create_tenant(
    body: CreateTenantRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> CreateTenantResponse:
    tenant = repository.create_tenant(
        principal.user_id, body.owner_user_id, body.status, body.token_limit
    )
    named = _name(repository, principal.user_id, tenant, body.name)
    _enrol(repository, principal.user_id, tenant)
    return CreateTenantResponse(tenant_id=tenant, name_saved=named)


@router.get("/tenants", response_model=TenantList)
def list_tenants(
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
    status: Annotated[Literal["active", "suspended"] | None, Query()] = None,
    tenant_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> TenantList:
    """Every client, newest first, or the one named: id, name, state and date only; audited."""
    return TenantList.model_validate(
        repository.list_tenants(principal.user_id, status, tenant_id, limit, offset)
    )


@router.put("/tenants/{tenant_id}/name", status_code=204)
def rename_tenant(
    tenant_id: UUID,
    body: RenameTenantRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Give a client's workspace a name; audited."""
    repository.set_name(principal.user_id, tenant_id, body.name)


@router.post("/tenants/{tenant_id}/dispatch", status_code=204)
def enroll_dispatch(
    tenant_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Give a client its worker service user and list it for the worker (refused if it has one)."""
    repository.enroll_dispatch(principal.user_id, tenant_id)


@router.post("/tenants/{tenant_id}/status", status_code=204)
def set_tenant_status(
    tenant_id: UUID,
    body: SetTenantStatusRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Suspend or resume one workspace (the emergency stop). The reason is required and audited."""
    repository.set_status(principal.user_id, tenant_id, body.status, body.reason)


@router.post("/tenants/{tenant_id}/agents/{agent_id}/stop", status_code=204)
def set_agent_stop(
    tenant_id: UUID,
    agent_id: UUID,
    body: SetAgentStopRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Stop or resume ONE agent (the emergency stop). The reason is required and audited."""
    repository.set_agent_stop(principal.user_id, tenant_id, agent_id, body.stopped, body.reason)


@router.post("/tenants/{tenant_id}/agents", status_code=201, response_model=AddSpecialistResponse)
def add_specialist(
    tenant_id: UUID,
    body: AddSpecialistRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> AddSpecialistResponse:
    """Add a specialist to a client, reporting to its Lead (the database finds it and audits)."""
    agent = repository.add_specialist(
        principal.user_id,
        tenant_id,
        body.name,
        body.description,
        body.instructions,
        body.tier,
        body.role,
    )
    return AddSpecialistResponse(agent_id=agent)


@router.post(
    "/tenants/{tenant_id}/agents/{agent_id}/versions",
    status_code=201,
    response_model=ConfigureAgentResponse,
)
def configure_agent(
    tenant_id: UUID,
    agent_id: UUID,
    body: ConfigureAgentRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> ConfigureAgentResponse:
    """Publish new instructions and tier as the next version; set or clear the token limit."""
    if body.clear_token_limit and body.token_limit is not None:
        raise HTTPException(422, "Set a token limit or clear it, not both.")
    mode = "clear" if body.clear_token_limit else "set" if body.token_limit is not None else "keep"
    version = repository.configure_agent(
        principal.user_id,
        tenant_id,
        agent_id,
        body.instructions,
        body.tier,
        mode,
        body.token_limit,
    )
    return ConfigureAgentResponse(version=version)


@router.post(
    "/tenants/{tenant_id}/agents/{agent_id}/skills",
    status_code=201,
    response_model=AssignSkillResponse,
)
def assign_skill(
    tenant_id: UUID,
    agent_id: UUID,
    body: AssignSkillRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> AssignSkillResponse:
    """Assign one skill version of the client to one of its agents; returns the tools it grants."""
    tools = repository.assign_skill(
        principal.user_id, tenant_id, agent_id, body.skill_id, body.version
    )
    return AssignSkillResponse(tools=tools)


@router.delete("/tenants/{tenant_id}/agents/{agent_id}/skills/{skill_id}", status_code=204)
def unassign_skill(
    tenant_id: UUID,
    agent_id: UUID,
    skill_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Remove one skill from one agent."""
    repository.unassign_skill(principal.user_id, tenant_id, agent_id, skill_id)


@router.get("/tenants/{tenant_id}/monitoring", response_model=TenantMonitor)
def monitor_tenant(
    tenant_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
    window: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TenantMonitor:
    """A client's agents, queue, errors, newest tasks and usage: metadata only, audited."""
    return TenantMonitor.model_validate(
        repository.monitor_tenant(principal.user_id, tenant_id, window)
    )


@router.get("/tenants/{tenant_id}/tasks/{task_id}", response_model=TaskMonitor)
def monitor_task(
    tenant_id: UUID,
    task_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> TaskMonitor:
    """One task's steps and event types: metadata only, audited."""
    return TaskMonitor.model_validate(
        repository.monitor_task(principal.user_id, tenant_id, task_id)
    )


@router.put("/tenants/{tenant_id}/entitlements", status_code=204)
def set_entitlements(
    tenant_id: UUID,
    body: EntitlementsRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Set whether the client may make mailboxes and how many active agents it may have."""
    repository.set_entitlements(
        principal.user_id, EntitlementChange(tenant_id, body.mailboxes_enabled, body.max_agents)
    )


@router.get("/plans", response_model=list[PlanRow])
def list_plans(
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> list[PlanRow]:
    """Every plan of the catalog, retired ones too; audited."""
    return [PlanRow.model_validate(row) for row in repository.list_plans(principal.user_id)]


@router.put("/plans/{code}", status_code=204)
def set_plan(
    code: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_-]{0,49}$")],
    body: PlanRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Create or change a plan in the catalog."""
    repository.set_plan(
        principal.user_id,
        PlanDefinition(
            code,
            body.name,
            body.mailboxes_enabled,
            body.max_agents,
            body.max_desktops,
            body.max_concurrent_tasks,
            body.active,
        ),
    )


@router.get("/tenants/{tenant_id}/subscription", response_model=ClientPlan)
def read_subscription(
    tenant_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> ClientPlan:
    """A client's present plan, state and limits; audited."""
    return ClientPlan.model_validate(repository.read_subscription(principal.user_id, tenant_id))


@router.put("/tenants/{tenant_id}/subscription", status_code=204)
def set_subscription(
    tenant_id: UUID,
    body: SubscriptionRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Set a client's plan and state; limits follow the plan and a cancelled client is suspended."""
    repository.set_subscription(
        principal.user_id, SubscriptionChange(tenant_id, body.plan, body.state)
    )


@router.put("/tenants/{tenant_id}/channels/{channel_id}/agents/{agent_id}", status_code=204)
def set_channel_access(
    tenant_id: UUID,
    channel_id: UUID,
    agent_id: UUID,
    body: ChannelAccessRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Let an agent use a mailbox, or change whether it may send."""
    repository.change_permission(
        principal.user_id,
        PermissionChange(tenant_id, "set_channel_access", channel_id, agent_id, body.can_send),
    )


@router.delete("/tenants/{tenant_id}/channels/{channel_id}/agents/{agent_id}", status_code=204)
def remove_channel_access(
    tenant_id: UUID,
    channel_id: UUID,
    agent_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    repository.change_permission(
        principal.user_id,
        PermissionChange(tenant_id, "remove_channel_access", channel_id, agent_id),
    )


@router.put("/tenants/{tenant_id}/connections/{connection_id}/grants/{agent_id}", status_code=204)
def grant_connection(
    tenant_id: UUID,
    connection_id: UUID,
    agent_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Let an agent use a connection (without a grant its calls are refused)."""
    repository.change_permission(
        principal.user_id, PermissionChange(tenant_id, "grant_connection", connection_id, agent_id)
    )


@router.delete(
    "/tenants/{tenant_id}/connections/{connection_id}/grants/{agent_id}", status_code=204
)
def ungrant_connection(
    tenant_id: UUID,
    connection_id: UUID,
    agent_id: UUID,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Take the agent's access away; its next call is refused."""
    repository.change_permission(
        principal.user_id,
        PermissionChange(tenant_id, "ungrant_connection", connection_id, agent_id),
    )


@router.post("/tenants/{tenant_id}/connections", status_code=201, response_model=ConnectResponse)
def connect_api_key(
    tenant_id: UUID,
    body: ConnectRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    integrations: Annotated[AdminIntegrations, Depends(get_admin_integrations)],
) -> ConnectResponse:
    """Connect a client's provider account with its API key (checked, then sealed)."""
    connection = integrations.connect(
        principal.user_id,
        tenant_id,
        body.connector_id,
        body.label,
        body.api_key.get_secret_value(),
        body.webhook_base_url,
        body.signing_secret.get_secret_value() if body.signing_secret else None,
    )
    return ConnectResponse(connection_id=connection)


@router.post(
    "/tenants/{tenant_id}/channels", status_code=201, response_model=ProvisionChannelResponse
)
def provision_channel(
    tenant_id: UUID,
    body: ProvisionChannelRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    integrations: Annotated[AdminIntegrations, Depends(get_admin_integrations)],
) -> ProvisionChannelResponse:
    """Create a mailbox for a client on one of its connections: shared or dedicated to an agent."""
    channel, address = integrations.provision_channel(
        principal.user_id,
        tenant_id,
        body.connection_id,
        body.username,
        body.display_name,
        body.agent_id,
        body.can_send,
    )
    return ProvisionChannelResponse(channel_id=channel, address=address)


@router.post("/execution/stop", status_code=204)
def set_execution_stop(
    body: SetAgentStopRequest,
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> None:
    """Stop or resume ALL execution (platform-wide). The reason is required and audited."""
    repository.set_execution_stop(principal.user_id, body.stopped, body.reason)


@router.get("/execution", response_model=ExecutionState)
def get_execution_state(
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
    repository: Annotated[AdminTenantRepository, Depends(get_admin_tenants)],
) -> ExecutionState:
    """Whether all execution is stopped now."""
    return ExecutionState(stopped=repository.execution_stopped(principal.user_id))
