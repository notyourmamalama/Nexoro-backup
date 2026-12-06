"""What the runtime needs from a language model, independent of any vendor.

A provider turns one ``ModelRequest`` into one ``ModelResponse`` or raises ``ModelError``. It holds
no tenant data, opens no tool and keeps no conversation: the runner owns all of that and passes the
whole exchange each time. Token counts are the provider's own report; nothing estimates them."""

from typing import Annotated, Any, Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Tier = Literal["nano", "worker", "boss"]
TIER_RANK: dict[str, int] = {"nano": 0, "worker": 1, "boss": 2}  # stronger = higher
MAX_TURNS = 8
MAX_OUTPUT_TOKENS = 4096
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,99}$")]
WireName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelStepSpec(_Strict):
    """The ``model`` entry of a step: what to ask and how much it may cost. Tools are NOT named
    here: the model is offered exactly the tools the agent can really use for this task."""

    # exactly one of: a gateway alias, or a tier whose alias the escalation policy configures
    model: ModelName | None = None
    tier: Tier | None = None
    prompt: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    max_turns: Annotated[int, Field(ge=1, le=MAX_TURNS)] = 4
    max_tokens: Annotated[int, Field(ge=1, le=MAX_OUTPUT_TOKENS)] = 1024
    # most times the SAME tool may be asked with the SAME input in one step; one more ends the step
    # (``repeated_action``). None keeps the old behaviour: only the turn limit applies.
    max_repeats: Annotated[int, Field(ge=1, le=MAX_TURNS)] | None = None

    @model_validator(mode="after")
    def _alias_or_tier(self) -> Self:
        if (self.model is None) == (self.tier is None):
            raise ValueError("a model step names a model alias or a tier, not both and not neither")
        return self


class ToolSpec(_Strict):
    name: WireName  # the vendor-safe name; the runner maps it back to a registered tool id
    description: str
    input_schema: dict[str, Any]


class ToolUse(_Strict):
    id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    name: str
    input: dict[str, Any]


class Image(_Strict):
    """A picture a tool returned (a screenshot): sent to the model, never stored with the task."""

    media_type: Literal["image/png"] = "image/png"
    data: Annotated[str, StringConstraints(min_length=1, max_length=800_000)]  # base64
    width: Annotated[int, Field(ge=1)]
    height: Annotated[int, Field(ge=1)]


class Turn(_Strict):
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_uses: tuple[ToolUse, ...] = ()  # assistant turns: what the model asked for
    tool_use_id: str | None = None  # tool turns: which request this answers
    is_error: bool = False
    image: Image | None = None  # tool turns only


class ModelRequest(_Strict):
    model: ModelName
    system: str
    turns: tuple[Turn, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_tokens: int
    tenant_id: UUID | None = None  # who is asking: the gateway's per-tenant policy needs it
    max_tier: Tier | None = None  # the strongest tier the asking agent's pinned version may use


class Usage(_Strict):
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]


class ModelResponse(_Strict):
    text: str
    tool_uses: tuple[ToolUse, ...] = ()
    stop_reason: Literal["end_turn", "tool_use", "max_tokens"]
    usage: Usage
    model: str
    provider: str = ""  # who served it (set by the gateway); empty for a direct provider


class ModelError(Exception):
    """A fixed, safe code (never a provider body or a credential). ``retryable`` marks conditions
    that may pass by themselves: the same values the tool path uses."""

    def __init__(self, code: str, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class ModelProvider(Protocol):
    name: str

    def complete(self, request: ModelRequest) -> ModelResponse: ...
