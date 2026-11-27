# ruff: noqa: E501 - prose and SQL text
"""Handover state: a WORKING RECORD of where a task stands, so another attempt (after a retry, an
interruption, a delegated child finishing, or a change of the underlying model) can pick the work up.

It is not business truth and never verified: ``source`` says whether it was derived from the
authoritative task records or written by someone, and the task, its steps, events and outputs stay
the source of truth. It holds references and short statements, never payloads or credentials, and
carries no model or provider field: continuity belongs to the logical agent."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.continuity.safety import reject_secrets

Text = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    AfterValidator(reject_secrets),
]
Ref = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{0,20}:[A-Za-z0-9._:#@/-]{1,150}$")]
Evidence = Annotated[list[Ref], Field(max_length=5)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StepRef(_Strict):
    step_id: UUID
    title: Annotated[str, StringConstraints(max_length=200), AfterValidator(reject_secrets)]


class Decision(_Strict):
    decision: Text
    rationale: Text
    evidence: Evidence = []


class Finding(_Strict):
    statement: Text
    evidence: Evidence = []


class HandoverState(_Strict):
    objective: Text
    completed: Annotated[list[StepRef], Field(max_length=50)] = []
    decisions: Annotated[list[Decision], Field(max_length=20)] = []
    findings: Annotated[list[Finding], Field(max_length=20)] = []
    remaining: Annotated[list[Text], Field(max_length=50)] = []
    next_action: Text | None = None
    uncertainties: Annotated[list[Text], Field(max_length=20)] = []


ProposalKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,89}$")]
LongText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
    AfterValidator(reject_secrets),
]


class ProposalSpec(_Strict):
    """What a task proposes to remember: a decision or a learning, with the records it rests on.
    It carries no verification field: a proposal is always stored as an unverified agent inference,
    and nothing in it can say otherwise (unknown fields are refused)."""

    kind: Literal["decision", "learning"]
    key: ProposalKey
    content: LongText
    rationale: LongText | None = None  # required for a decision
    evidence: Annotated[list[Ref], Field(min_length=1, max_length=5)]
    subject_ref: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:@-]{1,128}$")] | None = (
        None
    )

    @model_validator(mode="after")
    def _decisions_say_why(self) -> "ProposalSpec":
        if self.kind == "decision" and self.rationale is None:
            raise ValueError("a decision needs a rationale")
        if self.kind == "learning" and self.rationale is not None:
            raise ValueError("a learning has no rationale, only evidence")
        return self


class Handover(_Strict):
    seq: int
    tenant_id: UUID
    task_id: UUID
    attempt: int
    agent_id: UUID | None  # the agent and version the task was pinned to when this was written
    agent_version: int | None
    source: Literal["derived", "recorded"]
    state: HandoverState
    created_by: UUID
    created_at: datetime


class HandoverOut(_Strict):
    seq: int
    task_id: UUID
    attempt: int
    agent_id: UUID | None
    agent_version: int | None
    source: Literal["derived", "recorded"]
    state: HandoverState
    created_at: datetime
    trust: Literal["working_record"] = "working_record"
    verified: Literal[False] = False


def render(state: HandoverState) -> str:
    """A compact, provider-neutral text of the state, for a context package."""
    parts = [f"Objective: {state.objective}"]
    if state.completed:
        parts.append("Completed: " + "; ".join(s.title for s in state.completed))
    if state.decisions:
        parts.append(
            "Decisions: " + "; ".join(f"{d.decision} ({d.rationale})" for d in state.decisions)
        )
    if state.findings:
        parts.append("Findings: " + "; ".join(f.statement for f in state.findings))
    if state.remaining:
        parts.append("Remaining: " + "; ".join(state.remaining))
    if state.next_action:
        parts.append(f"Next: {state.next_action}")
    if state.uncertainties:
        parts.append("Uncertain: " + "; ".join(state.uncertainties))
    return " | ".join(parts)
