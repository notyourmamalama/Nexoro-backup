"""Escalation policy: when a lightweight agent hands work to a stronger one.

Enforced by the runner in code, not by a prompt: the model can only ASK, through the reserved
``request_escalation`` tool, and every limit below is checked before anything is created. The
hand-over itself is the existing child-task delegation (``TaskService.delegate``), so tenancy,
depth, cycle and tool-scope rules are the same ones every delegation gets.

Loops cannot form: only tiers named in ``escalating_tiers`` are offered the tool, the target must be
STRICTLY stronger than the asker, a task escalates at most once (a retried attempt finds its child
instead of making another), delegation refuses an agent already in the chain, and ``max_depth``
caps the chain. ``token_budget`` caps the model tokens reported across a task and its ancestors."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.security.contracts import TenantPrincipal
from app.llm.contracts import Tier, ToolSpec
from app.tasks.models import MAX_DEPTH

ESCALATION_TOOL = "request_escalation"
NEXT_TIER: dict[str, Tier] = {"nano": "worker", "worker": "boss"}


class EscalationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    objective: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


ESCALATION_SPEC = ToolSpec(
    name=ESCALATION_TOOL,
    description=(
        "Hand this task to a stronger worker when it is beyond what you can do reliably. Give a "
        "short reason and a self-contained objective. Use it sparingly: it may be refused."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "reason": {"type": "string", "maxLength": 200},
            "objective": {"type": "string", "maxLength": 2000},
        },
        "required": ["reason", "objective"],
        "additionalProperties": False,
    },
)


@dataclass(frozen=True)
class EscalationPolicy:
    # which agent serves a tier for this tenant (configuration; Master Studio will own it later)
    targets: Callable[[TenantPrincipal, Tier], UUID | None]
    # the gateway alias a task of each tier asks for
    tier_aliases: Mapping[Tier, str]
    escalating_tiers: frozenset[Tier] = field(default_factory=lambda: frozenset({"nano"}))
    max_depth: int = 2  # a root is depth 0; the child of a depth-1 task would be depth 2
    max_child_attempts: int = 2
    token_budget: int = 50_000  # model tokens across the task and its ancestors
    child_max_turns: int = 4
    child_max_tokens: int = 1024
    # Escalate on a failure, not on every error: only a RETRYABLE provider failure whose code is
    # listed here, and only once the task has already been tried ``failure_after_attempts`` times.
    failure_codes: frozenset[str] = frozenset({"rate_limited", "provider_unavailable"})
    failure_after_attempts: int = 2

    def __post_init__(self) -> None:
        if not 1 <= self.max_depth <= MAX_DEPTH or self.token_budget < 1:
            raise ValueError("escalation limits out of range")
        if self.max_child_attempts < 1 or self.failure_after_attempts < 1:
            raise ValueError("escalation limits out of range")


def child_input(
    request: EscalationRequest,
    task_id: UUID,
    step_id: UUID,
    attempt: int,
    src: Tier,
    dst: Tier,
    trigger: str = "requested",
    failure_code: str | None = None,
) -> dict[str, Any]:
    """The record the child keeps of why it exists (its parent link is the task's own field)."""
    return {
        "escalation": {
            "reason": request.reason,
            "from_task_id": str(task_id),
            "from_step_id": str(step_id),
            "requested_attempt": attempt,
            "from_tier": src,
            "to_tier": dst,
            "trigger": trigger,  # "requested" by the model, or "failure" of the lower tier
            **({"failure_code": failure_code} if failure_code else {}),
        }
    }
