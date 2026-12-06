"""The AI agent record and the request/response models of its API."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.llm.contracts import Tier

NAME_MAX = 100
DESCRIPTION_MAX = 1000
INSTRUCTIONS_MAX = 8000

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]
Description = Annotated[str, StringConstraints(max_length=DESCRIPTION_MAX)]
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=INSTRUCTIONS_MAX)
]


class AgentLifecycle(StrEnum):
    """ACTIVE agents work; RETIRED is terminal. A retired agent keeps its id, history and audit
    trail forever but can never run again, and the id is never reused."""

    ACTIVE = "active"
    RETIRED = "retired"


Role = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]


class _Strict(BaseModel):
    # Unknown fields are refused: a body can never smuggle in ``tenant_id`` or ``id``.
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentCreate(_Strict):
    name: Name
    description: Description = ""
    instructions: Instructions  # the agent's role and standing instructions
    enabled: bool = True
    tier: Tier = "worker"  # the model tier of version 1 (later versions inherit or set their own)
    coordinator: bool = False  # a Lead: the only kind of agent that may orchestrate and delegate
    role: Role = ""  # what the agent is for in the organization (receptionist, sales, ...)
    parent_agent_id: UUID | None = None  # who it reports to; None is top level


class AgentUpdate(_Strict):
    """Only the fields present are changed. ``parent_agent_id`` may be set to null explicitly
    (back to top level); every other field treats null as absent."""

    role: Role | None = None
    parent_agent_id: UUID | None = None
    lifecycle: AgentLifecycle | None = None

    name: Name | None = None
    description: Description | None = None
    instructions: Instructions | None = None
    enabled: bool | None = None
    coordinator: bool | None = None

    def changed(self) -> dict[str, Any]:
        """Non-null fields, plus ``parent_agent_id`` when it was sent (even as null)."""
        fields = self.model_dump(exclude_none=True)
        if "parent_agent_id" in self.model_fields_set:
            fields["parent_agent_id"] = self.parent_agent_id
        return fields


class Agent(_Strict):
    id: UUID
    tenant_id: UUID
    name: str
    description: str
    instructions: str
    enabled: bool
    created_at: datetime
    updated_at: datetime
    coordinator: bool = False
    role: str = ""
    lifecycle: AgentLifecycle = AgentLifecycle.ACTIVE
    parent_agent_id: UUID | None = None
    staff_stopped: bool = (
        False  # Nexoro staff stopped this agent (S5-T11); the client cannot change it
    )


class AgentVersionCreate(_Strict):
    """A new, immutable version of the agent's execution configuration (its instructions today:
    the agent has no model or provider setting yet). Without ``instructions`` it is a snapshot of
    the agent's current instructions. A version is only ever created and published, never edited."""

    instructions: Instructions | None = None
    tier: Tier | None = None  # None keeps the current version's tier
    publish: bool = False


class AgentVersion(_Strict):
    agent_id: UUID
    tenant_id: UUID
    version: int
    instructions: str
    created_by: UUID
    created_at: datetime
    tier: Tier = "worker"


class AgentVersionOut(_Strict):
    agent_id: UUID
    version: int
    instructions: str
    tier: Tier = "worker"
    created_at: datetime
    current: bool  # the version new tasks are pinned to


class AgentOut(_Strict):
    """What the API returns. The tenant is the caller's own, so it is not repeated."""

    id: UUID
    name: str
    description: str
    instructions: str
    enabled: bool
    coordinator: bool = False
    role: str = ""
    lifecycle: AgentLifecycle = AgentLifecycle.ACTIVE
    parent_agent_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
