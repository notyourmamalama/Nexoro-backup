"""Evaluation of completed tasks: configurable criteria, structured results, a verdict.

Design rules the models encode:

- Evidence comes ONLY from Nexoro's own records (task, steps, tool executions, approvals).
  Nothing an agent wrote or claims about itself is an input to a pass or a score, so an agent
  cannot award itself a result; and no agent has an API route to create one (an evaluation needs
  a human owner or member, recorded as ``created_by``).
- A result is a list of criteria, each with a fixed ``code`` (never free text, never a payload), a
  score in 0..1, a weight and whether it is hard (a failed hard criterion fails the verdict whatever
  the score). The total is the weighted mean, 0..100.
- Evaluations are append-only history: re-evaluating with the same configuration returns the stored
  one; a different configuration is a different, additional row.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAX_CRITERIA = 20
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Profile = Literal["default", "strict", "custom"]


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 - a verdict, not a credential
    FAIL = "fail"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CriterionConfig(_Strict):
    name: Name
    weight: Annotated[int, Field(ge=0, le=10)]
    hard: bool = False


class EvaluationRequest(_Strict):
    profile: Profile = "default"
    criteria: Annotated[list[CriterionConfig], Field(max_length=MAX_CRITERIA)] | None = None
    threshold: Annotated[int, Field(ge=0, le=100)] | None = None


class CriterionResult(_Strict):
    name: Name
    source: Name  # "rule", or the id of the evaluation provider that produced it
    passed: bool
    score: Annotated[float, Field(ge=0.0, le=1.0)]
    weight: Annotated[int, Field(ge=0, le=10)]
    hard: bool
    code: Code  # a fixed reason code: "ok", "tool_errors", ...


class Evaluation(_Strict):
    id: UUID
    tenant_id: UUID
    task_id: UUID
    agent_id: UUID | None
    profile: Profile
    config_digest: str
    threshold: int
    verdict: Verdict
    score: int
    criteria: list[CriterionResult]
    config: dict[str, object]
    metrics: dict[str, int]
    created_by: UUID
    created_at: datetime


class EvaluationOut(_Strict):
    id: UUID
    task_id: UUID
    agent_id: UUID | None
    profile: Profile
    threshold: int
    verdict: Verdict
    score: int
    criteria: list[CriterionResult]
    config: dict[str, object]
    metrics: dict[str, int]
    created_by: UUID
    created_at: datetime
