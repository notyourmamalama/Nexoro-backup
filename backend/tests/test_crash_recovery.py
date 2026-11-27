# ruff: noqa: E501
"""Crash recovery of sandboxes and their execution records, offline: the real manager, runner, dispatcher,
executor and E2B adapter over a fake provider SDK. Nothing reaches E2B; a real database is not involved, so
this verifies the logic, not the PostgreSQL path."""

from typing import Any

import pytest

from app.core.security.infrastructure import InfrastructureUnavailableError
from app.execution.dispatcher import Target
from app.memory.repository import StaleClaimError
from app.sandbox.context import SandboxViolation
from app.sandbox.models import SandboxStatus
from tests.test_browser_environment import HOME, Rig
from tests.test_connectors import OWNER
from tests.test_e2b_wiring import DriverSdk, wired


def crashed_first_attempt(max_attempts: int = 3) -> tuple[Rig, DriverSdk, Any, Any]:
    """Attempt 1 opened its sandbox, then its worker died: no close, no destroy."""
    backend, sdk = wired()
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=max_attempts)
    first = rig.tasks.claim(OWNER, "w1", 60)
    assert first is not None and first.id == task.id and first.attempts == 1
    rig.sandbox.open(OWNER, first, "w1", 60)
    assert sdk.created and not sdk.killed
    return rig, sdk, backend, task


def rows(rig: Rig, task: Any) -> dict[int, Any]:
    return {r.attempt: r for r in rig.sandbox.list_executions(OWNER, task.id)}


def test_the_execution_record_exists_before_the_provider_is_called() -> None:
    seen: list[list[Any]] = []

    class Peek(DriverSdk):
        rig: Any = None
        task: Any = None

        def create(self, **kw: Any) -> str:
            seen.append(self.rig.sandbox.list_executions(OWNER, self.task.id))
            return super().create(**kw)

    sdk = Peek()
    from app.execution.runtime import build_sandbox_backend
    from tests.test_e2b_wiring import ENV

    backend, _ = build_sandbox_backend({**ENV}, sdk, lambda host: ["93.184.216.34"])
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)])
    sdk.rig, sdk.task = rig, task
    rig.run()
    [before] = seen
    assert (
        len(before) == 1
        and before[0].status is SandboxStatus.RUNNING
        and before[0].cleanup == "pending"
    )
    assert (
        rows(rig, task)[1].status is SandboxStatus.COMPLETED
    )  # and the same row was closed afterwards


def test_a_lost_claim_provisions_nothing() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    claimed = rig.tasks.claim(OWNER, "w1", 60)
    assert claimed is not None
    rig.env.clock.advance(seconds=3600)  # the claim lapses before the sandbox is opened
    with pytest.raises(StaleClaimError):
        rig.sandbox.open(OWNER, claimed, "w1", 60)
    assert (
        sdk.created == []
    )  # the row is fenced on the claim and comes first: no claim, no provider call


def test_a_failed_provision_closes_its_record_and_leaves_nothing_running() -> None:
    backend, sdk = wired()
    sdk.fail_on = "env.json"  # the bootstrap fails after the sandbox exists
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    report = rig.run()
    assert report.outcome == "failed"
    row = rows(rig, task)[1]
    assert (row.status, row.outcome_code, row.cleanup) == (
        SandboxStatus.FAILED,
        "sandbox_open_failed",
        "done",
    )
    assert sdk.killed == ["sbx1"] and backend.live() == 0


def test_an_interrupted_provision_whose_handle_never_arrived_is_still_destroyed_by_identity() -> (
    None
):
    backend, sdk = wired()
    sdk.interrupt_in_create = (
        True  # created at the provider; the interrupt hit before the id came back
    )
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    with pytest.raises(KeyboardInterrupt):
        rig.run()
    row = rows(rig, task)[1]
    assert (row.status, row.cleanup) == (SandboxStatus.FAILED, "done")
    assert sdk.killed == ["sbx1"]  # found by task metadata, not by a handle anyone held


def test_a_provider_that_cannot_be_asked_leaves_the_failed_cleanup_on_the_record() -> None:
    backend, sdk = wired()
    sdk.interrupt_in_create = True
    sdk.list_error = "environment_unavailable"
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    with pytest.raises(KeyboardInterrupt):
        rig.run()
    assert rows(rig, task)[1].cleanup == "failed"  # never "done" when it could not be checked
    assert sdk.killed == []


def test_a_reclaimed_task_destroys_the_sandbox_of_the_attempt_that_died() -> None:
    rig, sdk, backend, task = crashed_first_attempt()
    rig.env.clock.advance(seconds=61)  # the first worker's lease lapses; it never comes back
    second = rig.tasks.claim(OWNER, "w2", 60)
    assert second is not None
    assert second is not None and second.attempts == 2
    rig.sandbox.open(OWNER, second, "w2", 60)
    old, new = rows(rig, task)[1], rows(rig, task)[2]
    assert (old.status, old.outcome_code, old.cleanup) == (
        SandboxStatus.ABANDONED,
        "worker_lost",
        "done",
    )
    assert new.status is SandboxStatus.RUNNING
    assert sdk.killed == ["sbx1"] and len(sdk.created) == 2  # the old one gone, the new one up


def test_recovery_is_idempotent_and_never_touches_the_current_attempt() -> None:
    rig, sdk, backend, task = crashed_first_attempt()
    rig.env.clock.advance(seconds=61)
    second = rig.tasks.claim(OWNER, "w2", 60)
    assert second is not None
    rig.sandbox.open(OWNER, second, "w2", 60)
    assert rig.sandbox.recover_earlier_attempts(OWNER, second) == 0  # nothing left to recover
    assert sdk.killed == ["sbx1"] and rows(rig, task)[2].status is SandboxStatus.RUNNING


def test_an_old_workers_context_is_revoked_when_the_new_attempt_registers() -> None:
    rig, sdk, backend, task = crashed_first_attempt()
    first_context = next(iter(rig.sandbox.registry._live.values()))
    rig.env.clock.advance(seconds=61)
    second = rig.tasks.claim(OWNER, "w2", 60)
    assert second is not None
    rig.sandbox.open(OWNER, second, "w2", 60)
    assert first_context.active is False  # the stale worker is cut off at the executor
    with pytest.raises(SandboxViolation):
        rig.sandbox.registry.require(first_context)


def test_the_sweep_destroys_the_sandbox_of_a_task_that_ran_out_of_attempts() -> None:
    rig, sdk, backend, task = crashed_first_attempt(max_attempts=1)
    rig.env.clock.advance(seconds=61)
    assert (
        rig.runner.sweep(OWNER) == 1
    )  # no worker will ever claim it again: the sweep does the cleanup
    assert rig.tasks.get(OWNER, task.id).status.value == "failed"
    row = rows(rig, task)[1]
    assert (row.status, row.outcome_code, row.cleanup) == (
        SandboxStatus.ABANDONED,
        "worker_lost",
        "done",
    )
    assert sdk.killed == ["sbx1"]
    assert rig.runner.sweep(OWNER) == 0  # idempotent


def test_the_sweep_leaves_the_sandbox_of_a_task_that_is_still_running() -> None:
    rig, sdk, backend, task = (
        crashed_first_attempt()
    )  # attempt 1 is still the live claim: no lease lapse
    assert rig.runner.sweep(OWNER) == 0
    assert sdk.killed == [] and rows(rig, task)[1].status is SandboxStatus.RUNNING


def test_an_unreadable_task_state_means_the_sandbox_is_left_alone() -> None:
    rig, sdk, backend, task = crashed_first_attempt(max_attempts=1)
    rig.env.clock.advance(seconds=61)

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("database hiccup")

    rig.tasks.get = broken  # type: ignore[method-assign]
    rig.tasks.settle_expired = lambda principal: 0  # type: ignore[method-assign]
    assert rig.runner.sweep(OWNER) == 0  # destroyed only on proof, never on doubt
    assert sdk.killed == []


def test_another_tenant_cannot_sweep_this_tenants_executions() -> None:
    from tests.test_connectors import OWNER_B

    rig, sdk, backend, task = crashed_first_attempt(max_attempts=1)
    rig.env.clock.advance(seconds=61)
    rig.tasks.settle_expired(OWNER)
    assert (
        rig.sandbox.recover_orphans(OWNER_B, lambda *_: False) == 0
    )  # tenant B sees no rows of tenant A
    assert sdk.killed == [] and rows(rig, task)[1].status is SandboxStatus.RUNNING


def test_a_provider_failure_during_recovery_is_recorded_and_never_blocks_the_new_attempt() -> None:
    rig, sdk, backend, task = crashed_first_attempt()
    rig.env.clock.advance(seconds=61)
    sdk.list_error = "environment_unavailable"
    second = rig.tasks.claim(OWNER, "w2", 60)
    assert second is not None
    rig.sandbox.open(OWNER, second, "w2", 60)  # the new attempt still opens
    assert (
        rows(rig, task)[1].cleanup == "failed"
        and rows(rig, task)[2].status is SandboxStatus.RUNNING
    )


def test_the_dispatcher_sweeps_before_running_and_a_failing_sweep_never_stops_the_tenant() -> None:
    from tests.rbac_support import TENANT_A
    from tests.test_dispatcher import SVC_A, World

    w = World()
    calls: list[str] = []
    original = w.runner.sweep

    def broken(principal: Any) -> int:
        calls.append("sweep")
        raise RuntimeError("recovery bug")

    w.runner.sweep = broken  # type: ignore[method-assign]
    w.task(OWNER, w.a)
    d = w.dispatcher([Target(TENANT_A, SVC_A)])
    result = d.run_pass()[0]
    assert calls == ["sweep"] and result.outcome == "ran"  # the task still ran
    w.runner.sweep = original  # type: ignore[method-assign]


def test_a_database_outage_during_the_sweep_rests_the_tenant_like_any_other_call() -> None:
    from app.core.security.infrastructure import InfrastructureReason
    from tests.rbac_support import TENANT_A
    from tests.test_dispatcher import SVC_A, World

    w = World()

    def down(principal: Any) -> int:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    w.runner.sweep = down  # type: ignore[method-assign]
    result = w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass()[0]
    assert result.outcome == "backoff"


def test_duplicate_delivery_cannot_create_a_second_execution_for_one_attempt() -> None:
    rig, sdk, backend, task = crashed_first_attempt()
    claimed_again = rig.tasks.claim(
        OWNER, "w1-twin", 60
    )  # a second worker asking while the claim is live
    assert claimed_again is None  # one active claim: nothing is delivered twice
    assert len(rows(rig, task)) == 1 and len(sdk.created) == 1


def test_the_in_process_backend_forgets_only_earlier_attempts_of_the_named_task() -> None:
    from uuid import uuid4

    from app.sandbox.backend import InProcessBackend
    from app.sandbox.models import Limits, SandboxSpec

    backend = InProcessBackend(profile="production")
    task, other = uuid4(), uuid4()

    def spec(task_id: Any, attempt: int) -> SandboxSpec:
        return SandboxSpec(
            tenant_id=uuid4(), task_id=task_id, attempt=attempt, agent_id=uuid4(), agent_version=1,
            tools=(), limits=Limits(),
        )  # fmt: skip

    first, second = backend.provision(spec(task, 1)), backend.provision(spec(task, 2))
    elsewhere = backend.provision(spec(other, 1))
    assert backend.live() == 3
    assert backend.destroy_task(task, 2) == 1  # attempt 1 of this task only
    assert backend.live() == 2 and backend.destroy_task(task, 2) == 0  # idempotent
    backend.destroy(first)  # a later destroy of a forgotten handle is harmless
    assert backend.destroy_task(task, 3) == 1 and backend.live() == 1  # now attempt 2 as well
    backend.destroy(second)
    backend.destroy(elsewhere)
    assert backend.live() == 0
