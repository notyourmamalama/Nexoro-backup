"""Communication channels of a tenant and the agents allowed to use them, independent of any vendor.

A CHANNEL is an external communication identity a tenant holds at a provider (an email inbox; later
a phone number or another messaging channel). It belongs to the TENANT, never to the provider: the
provider's id is just an attribute. A channel is DEDICATED (one agent) or SHARED (several agents,
each with its own permissions). An ASSIGNMENT is the explicit grant of one channel to one agent:
reading is implied, sending is a separate flag, and sending is still approval-controlled.

A channel EVENT is the stored record of one inbound message the provider told us about. Its content
comes from outside the platform: it is DATA, never instructions, and is stored bounded."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

MAX_TEXT = 20_000
MAX_SHORT = 500


class ChannelKind(StrEnum):
    EMAIL = "email"  # phone and other kinds join here when a provider is verified for them


class ChannelStatus(StrEnum):
    ACTIVE = "active"
    DEACTIVATED = "deactivated"  # terminal here: no tool resolves it, no event is stored for it


class EventStatus(StrEnum):
    """Where an inbound event is in its processing. ``received`` and ``failed`` are the only states
    a sweep picks up; ``routed`` (a task exists), ``skipped`` (a fixed reason, nothing to retry) and
    ``dead`` (retries exhausted) are final."""

    RECEIVED = "received"
    ROUTED = "routed"
    SKIPPED = "skipped"
    FAILED = "failed"
    DEAD = "dead"


class EventOwner(StrEnum):
    """The ONE pipeline that turns a channel's inbound events into tasks. ``router`` is the original
    worker/webhook routing (agent task that proposes a reply); ``planner`` is the draft workflow
    (a pending, unassigned email-draft task). A channel's owner follows from its provider, which is
    fixed when the channel is created, so no channel can ever have two owners."""

    ROUTER = "router"
    PLANNER = "planner"


PLANNER_PROVIDERS = frozenset({"agentidentity"})  # the connector ids owned by the draft planner


def event_owner(provider: str) -> EventOwner:
    return EventOwner.PLANNER if provider in PLANNER_PROVIDERS else EventOwner.ROUTER


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Channel(_Strict):
    id: UUID
    tenant_id: UUID
    connection_id: UUID
    kind: ChannelKind
    provider: str  # the connector id (agentmail, ...): an attribute, not an identity
    external_id: str  # the provider's identifier for it
    address: str
    shared: bool
    status: ChannelStatus
    created_by: UUID
    created_at: datetime


class Assignment(_Strict):
    channel_id: UUID
    agent_id: UUID
    tenant_id: UUID
    can_send: bool
    granted_by: UUID
    created_at: datetime


class ChannelEvent(_Strict):
    id: UUID
    tenant_id: UUID
    channel_id: UUID
    event_id: str  # the provider's event id: the duplicate-delivery key
    message_id: str
    thread_id: str
    sender: str
    subject: str
    text: str
    received_at: datetime
    created_at: datetime
    status: EventStatus = EventStatus.RECEIVED
    attempts: int = 0
    task_id: UUID | None = None  # the ONE task this event created
    error_code: str | None = None
    processed_at: datetime | None = None
    next_attempt_at: datetime | None = None  # a failed event is not retried before this
    claimed_by: str | None = None  # the worker holding the lease, if any
    claim_expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class NewChannel:
    id: UUID
    connection_id: UUID
    kind: ChannelKind
    provider: str
    external_id: str
    address: str
    shared: bool


@dataclass(frozen=True, slots=True)
class NewChannelEvent:
    id: UUID
    channel_id: UUID
    event_id: str
    message_id: str
    thread_id: str
    sender: str
    subject: str
    text: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """A provider's inbound event, normalised: what every vendor adapter produces."""

    event_id: str
    external_inbox_id: str
    message_id: str
    thread_id: str
    sender: str
    subject: str
    text: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class ProvisionedInbox:
    external_id: str
    address: str
