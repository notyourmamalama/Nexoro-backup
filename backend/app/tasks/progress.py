"""The client-facing PROGRESS and RESULT of one task, built from records that already exist.

Nothing is stored or invented: a Lead's task, the children it delegated, and the consolidation
task that reports their results (plus any reassessment round) are read and summarised. The pure
builders take already-fetched, tenant-scoped rows, so they test without a database; the service
gathers the rows through the repository, so tenant isolation and the manage-role check are the
ones every other task read has.

Contract (schema_version 1):

- phase: queued -> planning (Lead working) -> working (specialists running) -> consolidating
  (Lead writing the answer) -> completed | failed | cancelled.
- mode: direct (the Lead answered itself) or delegated.
- complete / coverage / reasons / references are the ones the engine computed in code when the
  consolidation finished; a direct answer makes no completeness claim (complete is null).
- Failure is a fixed error_code; a provider's text is never carried.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.tasks.models import Step, Task, TaskStatus

SCHEMA_VERSION: Final = 1
MAX_RESULT_TEXT: Final = 6000
MAX_ROUNDS: Final = 4  # a reassessment may delegate again; bounded like the engine
TERMINAL: Final = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED})
WAITING: Final = frozenset({TaskStatus.PENDING, TaskStatus.QUEUED, TaskStatus.RETRYING})

Phase = Literal[
    "queued", "planning", "working", "consolidating", "completed", "failed", "cancelled"
]
Mode = Literal["direct", "delegated"]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChildProgress(_Out):
    task_id: UUID
    agent_id: UUID | None
    agent_name: str | None
    title: str
    status: TaskStatus
    error_code: str | None
    attempts: int
    max_attempts: int
    started_at: datetime | None
    completed_at: datetime | None


class TaskProgress(_Out):
    schema_version: int = SCHEMA_VERSION
    task_id: UUID
    mode: Mode
    phase: Phase
    status: TaskStatus
    error_code: str | None
    agent_id: UUID | None
    agent_name: str | None
    children: list[ChildProgress]
    consolidation_task_id: UUID | None
    consolidation_status: TaskStatus | None
    updated_at: datetime


class ChildResult(_Out):
    task_id: UUID
    agent_name: str | None
    title: str
    status: TaskStatus
    error_code: str | None
    text: str | None


class DocumentRef(_Out):
    id: UUID
    title: str


class TaskResult(_Out):
    schema_version: int = SCHEMA_VERSION
    task_id: UUID
    state: Literal["pending", "completed", "failed", "cancelled"]
    mode: Mode
    answer: str | None
    complete: bool | None
    coverage: str | None
    reasons: list[str]
    references: list[dict[str, Any]]
    documents: list[DocumentRef]  # company documents its agents had in front of them
    children: list[ChildResult]
    error_code: str | None


class Round:
    """One task, its delegated children and the consolidation that followed."""

    def __init__(
        self,
        task: Task,
        children: Sequence[Task],
        consolidation: Task | None,
        steps: Mapping[UUID, Sequence[Step]],
    ) -> None:
        self.task, self.children, self.consolidation, self.steps = (
            task,
            list(children),
            consolidation,
            steps,
        )


def final_text(steps: Sequence[Step]) -> str | None:
    """The last model text a task's steps produced (what the task 'said'), or None."""
    text: str | None = None
    for step in sorted(steps, key=lambda s: s.step_order):
        if step.output and isinstance(step.output.get("text"), str) and step.output["text"].strip():
            text = step.output["text"]
    return text


def _documents(rounds: Sequence[Round]) -> list[DocumentRef]:
    """Every company document the team was given for this answer, once each."""
    found: dict[str, DocumentRef] = {}
    for steps in (s for r in rounds for s in r.steps.values()):
        for step in steps:
            given = (step.output or {}).get("used_documents")
            for entry in given if isinstance(given, list) else []:
                ref = DocumentRef.model_validate(entry)
                found.setdefault(str(ref.id), ref)
    return list(found.values())


def _chain(rounds: Sequence[Round]) -> tuple[list[Task], Task | None]:
    """Every delegated child in order, and the LAST consolidation (the final answer's task)."""
    children = [c for r in rounds for c in r.children]
    last = next((r.consolidation for r in reversed(rounds) if r.consolidation is not None), None)
    return children, last


def _mode(rounds: Sequence[Round]) -> Mode:
    return "delegated" if any(r.children for r in rounds) else "direct"


def _phase(task: Task, rounds: Sequence[Round]) -> Phase:
    if task.status is TaskStatus.FAILED:
        return "failed"
    if task.status is TaskStatus.CANCELLED:
        return "cancelled"
    if task.status in WAITING:
        return "queued"
    if task.status is not TaskStatus.COMPLETED:
        return "planning"
    children, consolidation = _chain(rounds)
    if not children:
        return "completed"  # the Lead answered itself
    if consolidation is None:  # the Lead has delegated; specialists work, then the Lead is told
        return "consolidating" if all(c.status in TERMINAL for c in children) else "working"
    if consolidation.status is TaskStatus.COMPLETED:
        # a reassessment may have started more work after this consolidation: that is the next round
        later = rounds[-1]
        if later.children and later.consolidation is None:
            return (
                "consolidating" if all(c.status in TERMINAL for c in later.children) else "working"
            )
        return "completed"
    if consolidation.status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
        return "failed" if consolidation.status is TaskStatus.FAILED else "cancelled"
    return "consolidating"


def build_progress(rounds: Sequence[Round], names: Mapping[UUID, str]) -> TaskProgress:
    task = rounds[0].task
    children, consolidation = _chain(rounds)
    every = [task, *children, *[r.consolidation for r in rounds if r.consolidation is not None]]
    return TaskProgress(
        task_id=task.id,
        mode=_mode(rounds),
        phase=_phase(task, rounds),
        status=task.status,
        error_code=task.error_code,
        agent_id=task.agent_id,
        agent_name=names.get(task.agent_id) if task.agent_id else None,
        children=[
            ChildProgress(
                task_id=c.id,
                agent_id=c.agent_id,
                agent_name=names.get(c.agent_id) if c.agent_id else None,
                title=c.title,
                status=c.status,
                error_code=c.error_code,
                attempts=c.attempts,
                max_attempts=c.max_attempts,
                started_at=c.started_at,
                completed_at=c.completed_at,
            )
            for c in children
        ],
        consolidation_task_id=consolidation.id if consolidation else None,
        consolidation_status=consolidation.status if consolidation else None,
        updated_at=max(t.updated_at for t in every),
    )


def build_result(rounds: Sequence[Round], names: Mapping[UUID, str]) -> TaskResult:
    task = rounds[0].task
    children, consolidation = _chain(rounds)
    steps = {k: v for r in rounds for k, v in r.steps.items()}
    phase = _phase(task, rounds)
    results = [
        ChildResult(
            task_id=c.id,
            agent_name=names.get(c.agent_id) if c.agent_id else None,
            title=c.title,
            status=c.status,
            error_code=c.error_code,
            text=(final_text(steps.get(c.id, ())) or "")[:MAX_RESULT_TEXT] or None
            if c.status is TaskStatus.COMPLETED
            else None,
        )
        for c in children
    ]
    base: dict[str, Any] = {
        "task_id": task.id,
        "mode": _mode(rounds),
        "children": results,
        "error_code": None,
        "answer": None,
        "complete": None,
        "coverage": None,
        "reasons": [],
        "references": [],
        "documents": [],
    }
    if phase in ("failed", "cancelled"):
        failed = (
            consolidation
            if consolidation and consolidation.status is not TaskStatus.COMPLETED
            else task
        )
        return TaskResult(**{**base, "state": phase, "error_code": failed.error_code})
    if phase != "completed":
        return TaskResult(**{**base, "state": "pending"})
    base["documents"] = _documents(rounds)
    if consolidation is None:  # a direct answer: the Lead's own words, no completeness claim
        text = final_text(steps.get(task.id, ()))
        return TaskResult(
            **{**base, "state": "completed", "answer": text[:MAX_RESULT_TEXT] if text else None}
        )
    out: dict[str, Any] = {}
    for step in sorted(steps.get(consolidation.id, ()), key=lambda s: s.step_order):
        if step.output:
            out = step.output
    text = final_text(steps.get(consolidation.id, ()))
    reasons = out.get("reasons")
    references = out.get("references")
    return TaskResult(
        **{
            **base,
            "state": "completed",
            "answer": text[:MAX_RESULT_TEXT] if text else None,
            "complete": out["complete"] if isinstance(out.get("complete"), bool) else None,
            "coverage": out["coverage"] if isinstance(out.get("coverage"), str) else None,
            "reasons": [r for r in reasons if isinstance(r, str)]
            if isinstance(reasons, list)
            else [],
            "references": [r for r in references if isinstance(r, dict)]
            if isinstance(references, list)
            else [],
        }
    )
