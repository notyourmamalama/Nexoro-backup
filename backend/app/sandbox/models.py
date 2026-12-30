# ruff: noqa: E501 - prose
"""Sandbox execution isolation: the models.

A worker execution (one attempt at a task) runs inside a ``SandboxSession``. The session holds no
credential and no repository: only a CAPABILITY SET fixed when it was opened (this tenant, this task,
this agent and pinned version, exactly the tools in the task's declared scope) and RESOURCE LIMITS.
``SandboxExecution`` is the append-mostly audit record of that boundary: who ran, under which agent
version and limits, what it consumed and how it ended."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.sandbox.isolation import IsolationLevel

Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.:-]{0,99}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SandboxStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"  # ended with an error code (a retry may follow)
    TIMED_OUT = "timed_out"  # the wall-clock deadline passed
    PAUSED = "paused"  # waiting for a human approval; nothing ran
    LOST_CLAIM = "lost_claim"  # the worker no longer held the task
    ABANDONED = "abandoned"  # never closed (a crash); marked by the reaper


class Limits(_Strict):
    """Per-attempt resource limits. The wall clock is further capped by the task lease, so an
    execution can never outlive the claim that authorises it."""

    wall_seconds: Annotated[int, Field(ge=1, le=3600)] = 300
    max_steps: Annotated[int, Field(ge=1, le=500)] = 100
    max_tool_calls: Annotated[int, Field(ge=1, le=500)] = 100
    max_output_bytes: Annotated[int, Field(ge=1, le=10_000_000)] = 1_000_000  # one tool result


class SandboxSpec(_Strict):
    """Everything a backend is told: identities, tool ids and limits. Never a credential, a token,
    a connection secret or a payload."""

    tenant_id: UUID
    task_id: UUID
    attempt: int
    agent_id: UUID
    agent_version: int
    tools: tuple[str, ...]
    limits: Limits
    isolation_required: IsolationLevel = "logical"  # from the tools in scope, never from the model
    egress_allow: tuple[str, ...] = ()  # the resolved hosts (deny all when empty); server-side only
    egress_digest: str = ""  # of the policy above; the environment refuses a credential for another
    desktop: bool = False  # a machine with a screen: the browser runs in a window on it


class SandboxExecution(_Strict):
    id: UUID
    tenant_id: UUID
    task_id: UUID
    attempt: int
    worker: str
    agent_id: UUID
    agent_version: int
    backend: Code
    isolation: Code  # how strong the boundary really is, e.g. "logical" (shared process)
    limits: Limits
    status: SandboxStatus
    outcome_code: str | None
    opened_at: datetime
    closed_at: datetime | None
    wall_ms: int
    steps_run: int
    tool_calls: int
    denied_calls: int
    output_bytes: int
    cleanup: Literal["pending", "done", "failed"]
    created_by: UUID


class SandboxOut(_Strict):
    id: UUID
    task_id: UUID
    attempt: int
    worker: str
    agent_id: UUID
    agent_version: int
    backend: str
    isolation: str
    limits: Limits
    status: SandboxStatus
    outcome_code: str | None
    opened_at: datetime
    closed_at: datetime | None
    wall_ms: int
    steps_run: int
    tool_calls: int
    denied_calls: int
    output_bytes: int
    cleanup: Literal["pending", "done", "failed"]
