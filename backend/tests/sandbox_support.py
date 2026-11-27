"""Explicit TEST sandbox wiring. Every runner in the tests is built from these, never from a silent
default: the backend profile is "test", the audit store is in memory, and neither would ever be
accepted by the production wiring (``SandboxManager.production_capable`` is False)."""

from collections.abc import Callable
from typing import Any

from app.sandbox.backend import InProcessBackend
from app.sandbox.context import ActiveSandboxes
from app.sandbox.models import Limits
from app.sandbox.repository import InMemoryRepository
from app.sandbox.service import SandboxManager
from app.tasks.models import TaskStatus


def claim_holds(task_repo: Any, now: Callable[[], Any]) -> Callable[[Any, Any], bool]:
    """The claim check PostgreSQL does inside the insert transaction, for the in-memory doubles."""

    def holds(principal: Any, fence: Any) -> bool:
        task = task_repo.get_task(principal, fence.task_id)
        return bool(
            task is not None
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker
            and task.attempts == fence.attempt
            and task.claim_expires_at is not None
            and task.claim_expires_at > now()
        )

    return holds


def build_manager(
    env: Any,
    *,
    limits: Limits | None = None,
    backend: Any = None,
    repo: Any = None,
    clock: Callable[[], float] | None = None,
    enabled: bool = True,
) -> tuple[SandboxManager, Any]:
    """(manager, enforcing executor) sharing one registry, over ``env``'s in-memory stores."""
    active = ActiveSandboxes()
    executor = env.make_executor(sandboxes=active)
    store = repo or InMemoryRepository(
        env.clock.now, claim_check=claim_holds(env.task_repo, env.clock.now)
    )
    kwargs: dict[str, Any] = {"clock": clock} if clock else {}
    manager = SandboxManager(
        store,
        executor,
        backend or InProcessBackend(profile="test"),
        limits,
        registry=active,
        enabled=enabled,
        **kwargs,
    )
    return manager, executor
