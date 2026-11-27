"""Hierarchical token budgets and their atomic reservations (migration ``bg1_0001``).

Scopes narrow from PLATFORM to TENANT to AGENT to EXECUTION. Limits are TOKENS for the lifetime of
the scope (no period, so a denial is never ``resumable``). A reservation holds the tokens of one
model call before it is made; it is committed with the actual tokens afterwards, or released.
TENANT and AGENT usage is read from the existing usage ledger, never duplicated; the PLATFORM limit
is configuration and its counters are one aggregate row. EXECUTION limits stay with the runner."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.usage.models import _Strict

MAX_TOKEN_LIMIT = 10**12
MAX_RESERVATION_TOKENS = 10**9
MAX_TTL_SECONDS = 3600
BudgetKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,200}$")]


class BudgetScope(StrEnum):
    PLATFORM = "platform"
    TENANT = "tenant"
    AGENT = "agent"
    EXECUTION = "execution"


class ReservationStatus(StrEnum):
    RESERVED = "reserved"
    COMMITTED = "committed"
    RELEASED = "released"


class BudgetLimit(_Strict):
    """A stored limit: scope tenant (``agent_id`` None) or agent."""

    scope: BudgetScope
    agent_id: UUID | None = None
    token_limit: int = Field(ge=1, le=MAX_TOKEN_LIMIT)

    @model_validator(mode="after")
    def _scope_rule(self) -> Self:
        if self.scope not in (BudgetScope.TENANT, BudgetScope.AGENT) or (
            (self.scope is BudgetScope.AGENT) != (self.agent_id is not None)
        ):
            raise ValueError("a stored limit is a tenant limit, or an agent limit with its agent")
        return self


class ReservationRequest(_Strict):
    key: BudgetKey
    task_id: UUID
    agent_id: UUID
    step_id: UUID
    attempt: int = Field(ge=1)
    turn: int = Field(ge=0)
    tokens: int = Field(ge=1, le=MAX_RESERVATION_TOKENS)
    platform_limit: int | None = Field(default=None, ge=1, le=MAX_TOKEN_LIMIT)
    ttl_seconds: int = Field(default=300, ge=1, le=MAX_TTL_SECONDS)


class Reservation(_Strict):
    id: UUID
    tenant_id: UUID
    key: str
    task_id: UUID
    agent_id: UUID
    tokens: int
    actual_tokens: int | None = None
    status: ReservationStatus
    platform: bool
    created_at: datetime
    expires_at: datetime
    settled_at: datetime | None = None
    release_reason: str | None = None


class BudgetDenied(_Strict):
    """The FIRST scope that cannot hold the request (checked agent, tenant, platform)."""

    scope: BudgetScope
    limit: int
    used: int
    reserved: int
    remaining: int  # max(0, limit - used - reserved)
    requested: int
    resumable: bool = False
    resets_at: datetime | None = None


def validate_budget(scope: BudgetScope, agent_id: UUID | None, token_limit: int | None) -> None:
    """Shared by the repositories: a tenant limit has no agent, an agent limit has one; ``None``
    removes the limit. Raises ``ValueError`` (pydantic's ``ValidationError`` is one)."""
    if token_limit is not None:
        BudgetLimit(scope=scope, agent_id=agent_id, token_limit=token_limit)
    elif scope not in (BudgetScope.TENANT, BudgetScope.AGENT) or (
        (scope is BudgetScope.AGENT) != (agent_id is not None)
    ):
        raise ValueError("a stored limit is a tenant limit, or an agent limit with its agent")


def denied(
    scope: BudgetScope, limit: int, used: int, reserved: int, requested: int
) -> BudgetDenied:
    return BudgetDenied(
        scope=scope, limit=limit, used=used, reserved=reserved,
        remaining=max(0, limit - used - reserved), requested=requested,
    )  # fmt: skip


def validate_settlement(key: str, actual_tokens: int | None, reason: str | None) -> None:
    """Shared by ``commit`` (actual tokens >= 0) and ``release`` (reason of 1..100 characters)."""
    if not 1 <= len(key) <= 200 or (actual_tokens is not None and actual_tokens < 0):
        raise ValueError(
            "a reservation key has 1 to 200 characters; actual tokens are not negative"
        )
    if reason is not None and not 1 <= len(reason) <= 100:
        raise ValueError("a release reason has 1 to 100 characters")


class ReserveResult(_Strict):
    """Exactly one of: ``budgeted`` False (no budget applies, nothing reserved), ``reservation``
    (granted), or ``denied``. ``replayed``: the key was already reserved, whatever its status."""

    budgeted: bool
    reservation: Reservation | None = None
    denied: BudgetDenied | None = None
    replayed: bool = False
