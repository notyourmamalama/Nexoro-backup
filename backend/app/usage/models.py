# ruff: noqa: E501 - prose
"""Provider-independent usage accounting.

A USAGE RECORD is a measurement: how much of what was consumed, by whom, when, and how it is known
(``measurement``: actual or estimated). It carries a cost ONLY when a provider reported one
(``cost_basis='actual'``); an unknown cost is None, never zero. A COST ESTIMATE is a separate,
append-only record derived from a record and a named price-book version; a new price creates a new
estimate and never changes an old one. Money is ``Decimal`` in the currency it was priced in, and
amounts of different currencies are never added or converted."""

import json
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Quantity = Annotated[Decimal, Field(max_digits=20, decimal_places=6)]
Money = Annotated[Decimal, Field(ge=0, max_digits=24, decimal_places=10)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.:-]{0,99}$")]
Ident = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,199}$")]
Key = Annotated[
    str,
    StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@/#-]*$"),
]
MAX_PROVENANCE_BYTES = 2_000


def _small_scalars(value: dict[str, Any]) -> dict[str, Any]:
    if any(isinstance(v, float) or not isinstance(v, str | int | bool) for v in value.values()):
        raise ValueError("provenance values are short strings, integers or booleans")
    if any(isinstance(v, str) and len(v) > 200 for v in value.values()):
        raise ValueError("provenance strings are limited to 200 characters")
    if len(json.dumps(value, separators=(",", ":"))) > MAX_PROVENANCE_BYTES:
        raise ValueError("provenance is limited to 2000 bytes")
    return value


Provenance = Annotated[dict[str, Any], AfterValidator(_small_scalars)]


class Category(StrEnum):
    TASK_EXECUTION = "task_execution"  # one attempt at running a task
    TOOL_EXECUTION = "tool_execution"  # one tool call that reached its provider
    EXTERNAL_API = "external_api"  # a provider's own metered usage (reserved)
    MODEL_INPUT_TOKENS = "model_input_tokens"  # tokens a model call reported
    MODEL_OUTPUT_TOKENS = "model_output_tokens"


class Measurement(StrEnum):
    ACTUAL = "actual"  # counted or reported by the system that consumed it
    ESTIMATED = "estimated"  # approximated, never presented as counted


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UsageCreate(_Strict):
    """What the accounting code reports. Internal: there is no API to write usage, and the service
    takes tenant, task and agent attribution from stored records, not from here."""

    category: Category
    resource_id: Ident | None = None  # the tool id or metered resource
    provider: Code | None = None
    quantity: Quantity
    unit: Code
    measurement: Measurement = Measurement.ACTUAL
    source: Code  # who measured it, e.g. tool_executor, task_runner
    idempotency_key: Key
    occurred_at: datetime | None = None
    task_id: UUID | None = None
    step_id: UUID | None = None
    execution_id: UUID | None = None
    agent_id: UUID | None = None
    agent_version: Annotated[int, Field(ge=1)] | None = None
    cost_amount: Money | None = None  # ONLY a provider-reported charge
    currency: Currency | None = None
    corrects_usage_id: UUID | None = None  # a correction is a new record pointing at the old one
    provenance: Provenance = {}

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.cost_amount is None) != (self.currency is None):
            raise ValueError("a cost needs its currency, and a currency needs its cost")
        if self.agent_version is not None and self.agent_id is None:
            raise ValueError("an agent version needs its agent")
        if self.quantity < 0 and self.corrects_usage_id is None:
            raise ValueError("only a correction may be negative")
        return self

    @field_validator("occurred_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value


class UsageRecord(_Strict):
    id: UUID
    tenant_id: UUID
    category: Category
    resource_id: str | None
    provider: str | None
    quantity: Decimal
    unit: str
    measurement: Measurement
    source: str
    idempotency_key: str
    occurred_at: datetime
    task_id: UUID | None
    step_id: UUID | None
    execution_id: UUID | None
    agent_id: UUID | None
    agent_version: int | None
    cost_amount: Decimal | None
    currency: str | None
    cost_basis: Literal["actual"] | None  # set exactly when a provider reported the cost
    corrects_usage_id: UUID | None
    provenance: dict[str, Any]
    created_by: UUID
    created_at: datetime


class UsageRecordOut(_Strict):
    id: UUID
    category: Category
    resource_id: str | None
    provider: str | None
    quantity: Decimal
    unit: str
    measurement: Measurement
    source: str
    occurred_at: datetime
    task_id: UUID | None
    step_id: UUID | None
    execution_id: UUID | None
    agent_id: UUID | None
    agent_version: int | None
    cost_amount: Decimal | None
    currency: str | None
    cost_basis: Literal["actual"] | None
    corrects_usage_id: UUID | None
    provenance: dict[str, Any]
    created_at: datetime


class UsageEstimate(_Strict):
    seq: int
    tenant_id: UUID
    usage_id: UUID
    amount: Decimal
    currency: str
    unit_price: Decimal
    pricing_version: str
    pricing_source: str
    created_at: datetime


class PricePoint(_Strict):
    category: Category
    unit: Code
    unit_price: Money
    currency: Currency
    provider: Code | None = None  # None: any provider
    resource_id: Ident | None = None  # None: any resource


class PriceBook(_Strict):
    """An immutable, named price list. ``version`` and ``source`` are copied into every estimate made
    from it, so a historical estimate always says which prices produced it."""

    version: Code
    source: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    prices: tuple[PricePoint, ...] = ()


class UsageFilter(_Strict):
    task_id: UUID | None = None
    agent_id: UUID | None = None
    agent_version: int | None = None
    category: Category | None = None
    provider: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    limit: Annotated[int, Field(ge=1, le=500)] = 100


GROUPS = ("provider", "resource_id", "task_id", "agent_id", "agent_version")


class CostTotal(_Strict):
    basis: Literal["actual", "estimated"]
    currency: str
    amount: Decimal


class SummaryRow(_Strict):
    category: Category
    unit: str
    group: dict[str, str | None]
    records: int
    quantity: Decimal
    unpriced_records: int  # no provider-reported cost and no estimate: unknown, not zero
    costs: list[CostTotal]  # per currency and basis; never summed across them
