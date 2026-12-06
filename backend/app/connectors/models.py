"""Connectors, tenant connections, tools and execution records.

A CONNECTOR is a kind of external service the platform knows (code, not data): its id, auth type
and the scopes it may ever ask for. A CONNECTION is one tenant's authorized account at a connector:
status, granted scopes, owner and timestamps. Its credentials are stored encrypted in a separate
table and appear in NO model here: nothing in this module can carry a token or a secret out.

A TOOL is something an agent may ask a connector to do, with JSON Schemas for input and output and
the scopes it needs. Skills name tools by id in ``required_tools``; nothing in a skill is executed.
An EXECUTION is the metadata of one invocation (who, what, when, outcome), never its payload.
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.sandbox.isolation import IsolationLevel
from app.skills.contracts import check_contract

ConnectorId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
ToolId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
MAX_SCOPES = 20
MAX_INPUT_BYTES = 20_000


class AuthType(StrEnum):
    OAUTH2 = "oauth2"
    API_KEY = "api_key"  # a key the tenant owns at the provider (agent mail); sealed like a token


class ConnectionStatus(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"  # terminal: the credentials are wiped and cannot be used again
    EXPIRED = "expired"  # credentials wiped; only a RECONNECT (new credentials) revives it


class ToolRisk(StrEnum):
    """AGT-C8. Every tool is classified; there is no default, so an unclassified tool cannot exist.
    SENSITIVE (PIB-5: sending, posting, purchasing, writing to an external system, sharing or
    exporting data) never runs without a human approval of the exact payload."""

    READ = "read"
    WRITE = "write"
    SENSITIVE = "sensitive"


class ExecutionStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # allowed to run, but the call or its validation failed
    DENIED = "denied"  # refused before any credential was opened


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------- catalog (code)


class ConnectorSpec(_Strict):
    id: ConnectorId
    name: str
    description: str
    auth_type: AuthType
    scopes: dict[str, str]  # every scope the connector may ever request, with what it allows


class ToolDefinition(_Strict):
    id: ToolId
    name: str
    description: str
    connector_id: ConnectorId
    version: Annotated[int, Field(ge=1)] = 1
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_scopes: tuple[str, ...]
    risk: ToolRisk
    enabled: bool = True
    isolation: IsolationLevel = "logical"  # the weakest boundary this tool may run behind
    egress: bool = False  # reaches the network: needs a resolved egress policy and its connection
    untrusted_output: bool = (
        False  # its result is external content: labelled before a model sees it
    )

    def model_post_init(self, __context: object) -> None:
        check_contract(self.input_schema)  # a registry never holds an invalid or unsafe schema
        check_contract(self.output_schema)


class ConnectorOut(_Strict):
    id: str
    name: str
    description: str
    auth_type: AuthType
    scopes: dict[str, str]
    configured: bool  # False until the OAuth application settings exist


class ToolOut(_Strict):
    id: str
    name: str
    description: str
    connector_id: str
    version: int
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_scopes: list[str]
    risk: ToolRisk
    enabled: bool


# ---------------------------------------------------------------------------- connections


class Connection(_Strict):
    id: UUID
    tenant_id: UUID
    connector_id: str
    label: str
    auth_type: AuthType
    status: ConnectionStatus
    scopes: list[str]
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None
    credential_version: int
    expires_at: datetime | None = None
    metadata: dict[str, str] = {}  # safe, bounded descriptive text; never a credential


class ConnectionOut(_Strict):
    """Status and ownership only. There is no credential field to fill in by mistake."""

    #: the provider refused to renew the current sign-in; None where it was not checked
    needs_reauthorisation: bool | None = None

    id: UUID
    connector_id: str
    label: str
    auth_type: AuthType
    status: ConnectionStatus
    scopes: list[str]
    owner_id: UUID
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None
    credential_version: int
    expires_at: datetime | None = None
    metadata: dict[str, str] = {}


MAX_METADATA_KEYS = 10
_META_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_SECRETISH_KEY = re.compile(r"(?i)token|secret|passw|credential|authoriz|api_?key|private|bearer")
_SECRETISH_VALUE = re.compile(
    r"(?i)bearer\s|(?<![A-Za-z0-9])(?:sk|am|ya29|xox[bp]|ghp|whsec)[-_.]\w{8,}|-----BEGIN"
)


def check_metadata(value: dict[str, str]) -> dict[str, str]:
    """Descriptive text only: a few short, plainly named values. Secret-looking names and values
    are refused, so the metadata column can never become a side channel for credentials."""
    if len(value) > MAX_METADATA_KEYS:
        raise ValueError("too many metadata entries")
    for key, text in value.items():
        if not _META_KEY.match(key) or _SECRETISH_KEY.search(key):
            raise ValueError("metadata key not allowed")
        if len(text) > 200 or _SECRETISH_VALUE.search(text):
            raise ValueError("metadata value not allowed")
    return value


class ConnectionUpdate(_Strict):
    """Only the fields present change. ``scopes`` may only NARROW (a subset of what is granted);
    ``expires_at`` may be a future time or null (never expires)."""

    label: Label | None = None
    scopes: Annotated[list[str], Field(min_length=1, max_length=MAX_SCOPES)] | None = None
    expires_at: datetime | None = None
    metadata: dict[str, str] | None = None

    @field_validator("metadata")
    @classmethod
    def _safe(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return None if value is None else check_metadata(value)


class ConnectionEventType(StrEnum):
    NUMBER_PROVISIONED = "number_provisioned"  # the owner's phone operations (S4-T19a)
    INCOMING_ACTION_SET = "incoming_action_set"
    NUMBER_MOVED = "number_moved"
    RELEASE_REQUESTED = "release_requested"
    NUMBER_RELEASED = "number_released"
    CREATED = "created"
    UPDATED = "updated"
    SCOPES_CHANGED = "scopes_changed"
    GRANTED = "granted"
    UNGRANTED = "ungranted"
    ROTATED = "rotated"
    REVOKED = "revoked"
    EXPIRED = "expired"
    RECONNECTED = "reconnected"
    CHANNEL_MOVED = "channel_moved"  # written by the database itself (rl1_0001)
    CHANNEL_GRANT_REMOVED = "channel_grant_removed"


class ConnectionEvent(_Strict):
    """One lifecycle fact. ``detail`` holds ids, scope names, timestamps and field NAMES: never a
    credential, a label's old value or any payload."""

    id: UUID
    tenant_id: UUID
    connection_id: UUID
    event_type: ConnectionEventType
    actor_id: UUID
    agent_id: UUID | None
    detail: dict[str, Any]
    created_at: datetime


class OAuthStart(_Strict):
    connector_id: ConnectorId
    scopes: Annotated[list[str], Field(min_length=1, max_length=MAX_SCOPES)]
    label: Label
    #: reauthorise this EXPIRED connection instead of adding one (its own scopes are asked for)
    connection_id: UUID | None = None


class OAuthStartOut(_Strict):
    authorization_url: str
    expires_at: datetime


class OAuthComplete(_Strict):
    state: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{20,200}$")]
    code: Annotated[str, StringConstraints(min_length=1, max_length=2048)]


# ---------------------------------------------------------------------------- grants


class GrantCreate(_Strict):
    agent_id: UUID


class Grant(_Strict):
    """Deny by default: an agent may use a connection only while a grant row exists."""

    connection_id: UUID
    agent_id: UUID
    tenant_id: UUID
    granted_by: UUID
    created_at: datetime


class GrantOut(_Strict):
    connection_id: UUID
    agent_id: UUID
    granted_by: UUID
    created_at: datetime


# ---------------------------------------------------------------------------- executions


class InvokeRequest(_Strict):
    tool_id: ToolId
    connection_id: UUID
    agent_id: UUID
    skill_id: UUID  # the skill (pinned on the agent) that requires the tool
    task_id: UUID | None = None
    step_id: UUID | None = None  # the step the call belongs to, shown to the approver
    input: dict[str, Any] = {}


class Execution(_Strict):
    id: UUID
    tenant_id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    agent_id: UUID
    skill_id: UUID | None
    skill_version: int | None
    task_id: UUID | None
    status: ExecutionStatus
    error_code: str | None
    duration_ms: int
    input_digest: str  # sha256 of the canonical input: correlation without storing the input
    output_bytes: int | None
    created_by: UUID
    created_at: datetime


class ExecutionOut(_Strict):
    id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    agent_id: UUID
    skill_id: UUID | None
    skill_version: int | None
    task_id: UUID | None
    status: ExecutionStatus
    error_code: str | None
    duration_ms: int
    input_digest: str
    output_bytes: int | None
    created_at: datetime


class InvokeResult(_Strict):
    execution: Execution
    output: dict[str, Any] | None  # present only for a succeeded, schema-valid call
    approval_id: UUID | None = None  # set when the call waits for, or was refused by, an approval


class AgentToolAccess(_Strict):
    """Whether one tool a skill of the agent requires can actually be used today."""

    tool_id: str
    skill_id: UUID
    skill_version: int
    available: bool
    reason: Literal[
        "ok",
        "tool_not_registered",
        "tool_disabled",
        "no_connection",
        "insufficient_scopes",
        "connection_not_granted",
    ]
    connection_ids: list[UUID]
