"""Skills: a tenant-owned ``Skill`` (name, description, enabled) whose behaviour lives in immutable
``SkillVersion`` rows (instructions, required tools, input and output contracts).

Behaviour is never edited in place: a change is a NEW version, and an agent is assigned one specific
version, so publishing version 3 cannot change what an agent that uses version 2 does. Name,
description and enabled are metadata and can change freely.

``required_tools`` is structured data (a tool name today; the model is closed with
``extra="forbid"`` so fields can be added deliberately). Nothing here executes anything.
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from app.agents.models import Description, Instructions, Name
from app.skills.contracts import check_contract

MAX_TOOLS = 20

ToolName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Contract = Annotated[dict[str, Any], AfterValidator(check_contract)]


class _Strict(BaseModel):
    # Unknown fields are refused: a body can never smuggle in ``tenant_id``, ``id`` or ``version``.
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolRef(_Strict):
    name: ToolName


class SkillContent(_Strict):
    """The behaviour of one version."""

    instructions: Instructions
    required_tools: list[ToolRef] = []
    input_schema: Contract
    output_schema: Contract

    @field_validator("required_tools")
    @classmethod
    def _tools_are_few_and_distinct(cls, tools: list[ToolRef]) -> list[ToolRef]:
        if len(tools) > MAX_TOOLS or len({t.name for t in tools}) != len(tools):
            raise ValueError(f"at most {MAX_TOOLS} distinct tools")
        return tools


class SkillCreate(SkillContent):
    """A new skill; its content is version 1."""

    name: Name
    description: Description = ""
    enabled: bool = True


class SkillVersionCreate(SkillContent):
    """A newer version: the complete content, nothing is inherited from the previous version."""


class SkillUpdate(_Strict):
    """Metadata only. Behaviour changes by publishing a version."""

    name: Name | None = None
    description: Description | None = None
    enabled: bool | None = None


class Skill(_Strict):
    id: UUID
    tenant_id: UUID
    name: str
    description: str
    enabled: bool
    latest_version: int
    created_at: datetime
    updated_at: datetime


class SkillVersion(SkillContent):
    skill_id: UUID
    tenant_id: UUID
    version: int
    created_at: datetime


class Assignment(_Strict):
    agent_id: UUID
    skill_id: UUID
    version: int
    assigned_at: datetime


class AssignedSkill(_Strict):
    """An assignment with the skill's name and the exact pinned version content."""

    agent_id: UUID
    skill_id: UUID
    skill_name: str
    assigned_at: datetime
    skill: SkillVersion


class AssignmentCreate(_Strict):
    skill_id: UUID
    version: Annotated[int, Field(ge=1, le=1_000_000)]


# --------------------------------------------------------------------------- API responses


class SkillOut(_Strict):
    """Skill metadata. The tenant is the caller's own, so it is not repeated."""

    id: UUID
    name: str
    description: str
    enabled: bool
    latest_version: int
    created_at: datetime
    updated_at: datetime


class SkillVersionOut(SkillContent):
    skill_id: UUID
    version: int
    created_at: datetime


class SkillDetailOut(SkillOut):
    latest: SkillVersionOut


class AssignedSkillOut(_Strict):
    skill_id: UUID
    skill_name: str
    version: int
    assigned_at: datetime
    skill: SkillVersionOut
