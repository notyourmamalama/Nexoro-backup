# ruff: noqa: E501
"""SBX-2: the sandbox boundary cannot be bypassed. A runner cannot exist or run without a valid
sandbox; production wiring accepts only a production-grade boundary; the ToolExecutor independently
rejects any call without a valid, active, matching, task-bound context; and architecture checks
keep new code from constructing runners or calling tools around the gateway."""

import ast
import inspect
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response

from app.connectors import gmail
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.execution.production import build_production_runner
from app.execution.runner import TaskRunner
from app.sandbox.backend import InProcessBackend, Profile
from app.sandbox.context import (
    ActiveSandboxes,
    LimitError,
    SandboxConfigurationError,
    SandboxContext,
    SandboxViolation,
)
from app.sandbox.models import Limits, SandboxStatus
from app.sandbox.repository import InMemoryRepository as InMemorySandbox
from app.sandbox.service import SandboxManager, SandboxOpenError
from app.tasks.models import TaskStatus
from tests.sandbox_support import build_manager, claim_holds
from tests.test_connectors import OWNER, OWNER_B
from tests.test_task_runner import GET, HOOKS, SEARCH, Rig

APP = Path(__file__).resolve().parent.parent / "app"
TESTS = Path(__file__).resolve().parent


class DurableDouble(InMemorySandbox):
    """A test double that CLAIMS to be durable, only to exercise the readiness rules."""

    durable = True


def production_parts(
    rig: Rig, *, profile: Profile = "production", repo: Any = None, enabled: bool = True
) -> tuple[SandboxManager, Any]:
    env = rig.env
    store = repo or DurableDouble(
        env.clock.now, claim_check=claim_holds(env.task_repo, env.clock.now)
    )
    return build_manager(
        env, backend=InProcessBackend(profile=profile), repo=store, enabled=enabled
    )


@pytest.fixture
def rig() -> Rig:
    HOOKS.clear()
    return Rig()


def two_steps(rig: Rig) -> list[dict[str, Any]]:
    return [rig.call(SEARCH, {"query": "is:unread"}), rig.call(GET, {"message_id": "m1"})]


def claimed(rig: Rig, **kw: Any) -> Any:
    task = rig.task(two_steps(rig), **kw)
    got = rig.tasks.claim(OWNER, "w1")
    assert got is not None and got.id == task.id
    return got


# ---------------------------------------------------------------------------- a runner needs a sandbox


def test_a_runner_cannot_be_built_without_a_valid_sandbox(rig: Rig) -> None:
    assert (
        inspect.signature(TaskRunner).parameters["sandbox"].default is inspect.Parameter.empty
    )  # no optional path
    with pytest.raises(TypeError):
        TaskRunner(rig.tasks, rig.executor)  # type: ignore[call-arg]
    for bad in (None, object(), "sandbox"):
        with pytest.raises(SandboxConfigurationError) as refused:
            TaskRunner(rig.tasks, rig.executor, bad)  # type: ignore[arg-type]
        assert refused.value.code == "sandbox_required"


def test_a_runner_refuses_a_boundary_that_does_not_enforce_at_the_executor(rig: Rig) -> None:
    unit_double = rig.env.executor  # built without a registry: it would run any call
    assert unit_double.enforcing is False and rig.executor.enforcing is True
    with pytest.raises(SandboxConfigurationError) as refused:
        TaskRunner(rig.tasks, unit_double, rig.sandbox)
    assert refused.value.code == "executor_not_enforcing"
    other_registry = rig.env.make_executor(
        sandboxes=ActiveSandboxes()
    )  # enforces, but another registry
    with pytest.raises(SandboxConfigurationError):
        TaskRunner(rig.tasks, other_registry, rig.sandbox)


def test_a_disabled_sandbox_stops_execution_before_any_task_is_claimed(rig: Rig) -> None:
    task = rig.task(two_steps(rig))
    rig.sandbox.enabled = False  # disabled after the runner was built
    with pytest.raises(SandboxConfigurationError) as refused:
        rig.runner.run_once(OWNER, "w1")
    assert refused.value.code == "sandbox_disabled"
    assert (
        rig.tasks.get(OWNER, task.id).status is TaskStatus.QUEUED
    )  # nothing was claimed, nothing failed
    assert rig.env.repo._executions == [] and rig.sandbox.registry.count() == 0
    disabled, executor = build_manager(rig.env, enabled=False)
    with pytest.raises(SandboxConfigurationError):
        TaskRunner(rig.tasks, executor, disabled)


# ---------------------------------------------------------------------------- production grade only


def test_production_accepts_only_a_production_profile_backend_with_a_durable_audit_store(
    rig: Rig,
) -> None:
    for kwargs, why in (
        ({"profile": "test"}, "test profile"),
        ({"profile": "local"}, "local profile"),
        ({"repo": InMemorySandbox(rig.env.clock.now)}, "an in-memory audit store"),
    ):
        manager, executor = production_parts(rig, **kwargs)
        assert manager.production_capable is False, why
        with pytest.raises(SandboxConfigurationError) as refused:
            build_production_runner(rig.tasks, executor, manager)
        assert refused.value.code == "sandbox_not_production_capable", why
    assert InProcessBackend().profile == "local"  # production must be asked for, never defaulted to
    manager, executor = production_parts(rig)
    assert manager.production_capable is True
    runner = build_production_runner(rig.tasks, executor, manager)
    assert isinstance(runner, TaskRunner)
    assert not rig.sandbox.production_capable  # the shared test wiring is never production


def test_the_production_runner_rechecks_the_boundary_on_every_run(rig: Rig) -> None:
    manager, executor = production_parts(rig)
    runner = build_production_runner(rig.tasks, executor, manager)
    manager._backend.profile = "local"  # downgraded after construction
    with pytest.raises(SandboxConfigurationError) as refused:
        runner.run_once(OWNER, "w1")
    assert refused.value.code == "sandbox_not_production_capable"


def test_production_runners_are_built_only_by_the_one_factory_the_composition_root_calls() -> None:
    calls: dict[str, set[str]] = {}
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                calls.setdefault(node.func.id, set()).add(path.relative_to(APP).as_posix())
    assert calls.get("TaskRunner") == {
        "execution/production.py"
    }  # nothing else constructs a runner
    roots = {"db/composition.py", "execution/runtime.py"}  # the TEST root and the production root
    assert roots <= calls["build_production_runner"] and roots <= calls["ActiveSandboxes"]
    assert calls["ToolExecutor"] <= {
        *roots,
        "api/client/connectors.py",
    }  # the API one only lists a tool catalogue
    # nothing in the application calls a tool on an EXECUTOR except the sandbox session
    invokers = {
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "invoke"
        and "executor" in ast.unparse(node.func.value)
    }
    assert invokers == {"sandbox/service.py"}


def test_no_application_module_builds_an_executor_without_the_sandbox_registry_in_the_composition_root() -> (
    None
):
    for root in (APP / "db" / "composition.py", APP / "execution" / "runtime.py"):
        tree = ast.parse(root.read_text("utf-8"))
        builds = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "ToolExecutor"
        ]
        assert builds and all(any(k.arg == "sandboxes" for k in c.keywords) for c in builds), root


# ---------------------------------------------------------------------------- the executor enforces on its own


def test_a_direct_executor_call_without_a_context_is_rejected_and_records_nothing(rig: Rig) -> None:
    task = claimed(rig)
    request = InvokeRequest(
        tool_id=SEARCH,
        connection_id=rig.connection.id,
        agent_id=rig.agent,
        skill_id=rig.skill,
        task_id=task.id,
        input={"query": "x"},
    )
    with pytest.raises(SandboxViolation) as refused:
        rig.executor.invoke(OWNER, request)
    assert refused.value.code == "sandbox_required"
    assert rig.env.repo._executions == []
    with pytest.raises(SandboxViolation):
        rig.executor.invoke(OWNER, request, None)


def request_for(rig: Rig, task: Any, **over: Any) -> InvokeRequest:
    values: dict[str, Any] = dict(
        tool_id=SEARCH,
        connection_id=rig.connection.id,
        agent_id=rig.agent,
        skill_id=rig.skill,
        task_id=task.id,
        input={"query": "x"},
    )
    return InvokeRequest(**{**values, **over})


def test_the_executor_accepts_only_the_registered_active_context(rig: Rig) -> None:
    task = claimed(rig)
    session = rig.sandbox.open(OWNER, task, "w1", 60)
    ok = rig.executor.invoke(OWNER, request_for(rig, task), session.context)
    assert ok.execution.status is ExecutionStatus.SUCCEEDED
    ctx = session.context
    forged = SandboxContext(
        execution_id=ctx.execution_id,
        tenant_id=ctx.tenant_id,
        task_id=ctx.task_id,
        agent_id=ctx.agent_id,
        agent_version=ctx.agent_version,
        worker="w1",
        attempt=1,
        tools=frozenset({SEARCH, GET}),
        limits=Limits(),
        deadline=1e18,
        clock=lambda: 0.0,
    )
    for bad in (
        forged,
        SandboxContext(
            execution_id=uuid4(),
            tenant_id=ctx.tenant_id,
            task_id=ctx.task_id,
            agent_id=ctx.agent_id,
            agent_version=1,
            worker="w1",
            attempt=1,
            tools=frozenset({SEARCH}),
            limits=Limits(),
            deadline=1e18,
            clock=lambda: 0.0,
        ),
    ):
        with pytest.raises(SandboxViolation) as refused:
            rig.executor.invoke(
                OWNER, request_for(rig, task), bad
            )  # same ids, but never registered by the manager
        assert refused.value.code == "sandbox_inactive"
    session._close("completed")
    with pytest.raises(SandboxViolation) as closed:
        rig.executor.invoke(OWNER, request_for(rig, task), ctx)  # a closed context is dead
    assert closed.value.code == "sandbox_inactive" and ctx.active is False
    assert len(rig.env.repo._executions) == 1  # only the one valid call ran


def test_an_expired_context_is_refused(rig: Rig) -> None:
    ticks = [1000.0]
    manager, executor = build_manager(rig.env, clock=lambda: ticks[0])
    task = claimed(rig)
    session = manager.open(OWNER, task, "w1", 60)
    ticks[0] += 600  # past this attempt's deadline, inside the session's 25 minutes
    with pytest.raises(LimitError) as late:
        executor.invoke(OWNER, request_for(rig, task), session.context)
    assert late.value.code == "sandbox_timeout" and rig.env.repo._executions == []
    session._close("failed", "sandbox_timeout")


def test_a_context_cannot_be_reused_across_tenants_tasks_or_agents(rig: Rig) -> None:
    task = claimed(rig)
    other = rig.task(two_steps(rig))  # another task of the same tenant
    session = rig.sandbox.open(OWNER, task, "w1", 60)
    ctx = session.context
    with pytest.raises(SandboxViolation) as wrong_tenant:
        rig.executor.invoke(OWNER_B, request_for(rig, task), ctx)
    with pytest.raises(SandboxViolation) as wrong_task:
        rig.executor.invoke(OWNER, request_for(rig, other), ctx)
    with pytest.raises(SandboxViolation) as wrong_agent:
        rig.executor.invoke(OWNER, request_for(rig, task, agent_id=uuid4()), ctx)
    with pytest.raises(SandboxViolation) as no_task:
        rig.executor.invoke(OWNER, request_for(rig, task, task_id=None), ctx)
    assert {e.value.code for e in (wrong_tenant, wrong_task, wrong_agent, no_task)} == {
        "sandbox_mismatch"
    }
    assert (
        rig.env.repo._executions == [] and ctx.calls == 0
    )  # refused before anything was counted or recorded
    session._close("completed")


def test_the_context_tool_set_is_enforced_by_the_executors_own_audited_denial(rig: Rig) -> None:
    task = claimed(rig)  # the task's scope allows SEARCH and GET
    narrow = SandboxContext(
        execution_id=uuid4(),
        tenant_id=task.tenant_id,
        task_id=task.id,
        agent_id=rig.agent,
        agent_version=1,
        worker="w1",
        attempt=1,
        tools=frozenset({SEARCH}),
        limits=Limits(),
        deadline=1e18,
        clock=lambda: 0.0,
    )
    rig.active.register(narrow)  # a context with a narrower capability set than the task scope
    denied = rig.executor.invoke(
        OWNER, request_for(rig, task, tool_id=GET, input={"message_id": "m1"}), narrow
    )
    assert (denied.execution.status, denied.execution.error_code) == (
        ExecutionStatus.DENIED,
        "tool_outside_task_scope",
    ) and narrow.denied == 1
    allowed = rig.executor.invoke(OWNER, request_for(rig, task), narrow)
    assert allowed.execution.status is ExecutionStatus.SUCCEEDED
    rig.active.release(narrow)


def test_direct_calls_share_the_sessions_call_budget_and_the_claim_must_still_be_held(
    rig: Rig,
) -> None:
    manager, executor = build_manager(rig.env, limits=Limits(max_tool_calls=1))
    task = claimed(rig)
    session = manager.open(OWNER, task, "w1", 60)
    assert (
        executor.invoke(OWNER, request_for(rig, task), session.context).execution.status
        is ExecutionStatus.SUCCEEDED
    )
    with pytest.raises(LimitError) as spent:
        executor.invoke(
            OWNER, request_for(rig, task), session.context
        )  # not through the runner: still counted
    assert spent.value.code == "sandbox_tool_limit"
    session._close("failed", "sandbox_tool_limit")


def test_a_newer_attempt_revokes_the_stale_workers_context_at_the_executor(rig: Rig) -> None:
    task2 = rig.task(two_steps(rig))
    first = rig.tasks.claim(OWNER, "w1")
    assert first is not None and first.id == task2.id
    live = rig.sandbox.open(OWNER, first, "w1", 60)
    rig.env.clock.advance(seconds=3600)
    second = rig.tasks.claim(OWNER, "w2")
    assert second is not None and second.attempts == 2
    successor = rig.sandbox.open(
        OWNER, second, "w2", 60
    )  # the newer attempt revokes the older context
    assert (
        live.context.active is False
        and successor.context.active is True
        and rig.active.count() == 1
    )
    with pytest.raises(SandboxViolation):
        rig.executor.invoke(OWNER, request_for(rig, first), live.context)
    successor._close("completed")


# ---------------------------------------------------------------------------- one owner, every exit cleans up


def test_one_sandbox_per_attempt_and_the_context_is_bound_to_its_audit_row(rig: Rig) -> None:
    task = claimed(rig)
    session = rig.sandbox.open(OWNER, task, "w1", 60)
    ctx = session.context
    assert (
        ctx.tenant_id,
        ctx.task_id,
        ctx.agent_id,
        ctx.agent_version,
        ctx.worker,
        ctx.attempt,
    ) == (task.tenant_id, task.id, rig.agent, 1, "w1", 1)
    assert ctx.execution_id == session.id  # the unique execution id IS the audit row id
    duplicate = SandboxContext(
        execution_id=uuid4(),
        tenant_id=ctx.tenant_id,
        task_id=ctx.task_id,
        agent_id=ctx.agent_id,
        agent_version=1,
        worker="w9",
        attempt=1,
        tools=frozenset(),
        limits=Limits(),
        deadline=1e18,
        clock=lambda: 0.0,
    )
    with pytest.raises(SandboxViolation) as nested:
        rig.active.register(duplicate)  # nested or duplicate: refused
    assert nested.value.code == "sandbox_already_active"
    session._close("completed")
    assert rig.active.count() == 0


def test_every_exit_path_closes_the_sandbox_through_the_one_owner(rig: Rig) -> None:
    task = claimed(rig)

    class BoomError(Exception):
        pass

    def explode(session: Any) -> Any:
        raise BoomError

    with pytest.raises(
        BoomError
    ):  # an unexpected error: still closed, still audited, then re-raised
        rig.sandbox.run(OWNER, task, "w1", 60, explode, lambda r: ("completed", None))
    [row] = rig.sandbox._repo.list_executions(OWNER, task.id, 5)
    assert (row.status, row.outcome_code, row.cleanup) == (
        SandboxStatus.FAILED,
        "internal_error",
        "done",
    )
    assert rig.active.count() == 0 and rig.sandbox._backend.live() == 0  # type: ignore[attr-defined]


def test_provisioning_failures_fail_closed_without_a_leaked_environment_or_a_claimed_task_left_running() -> (
    None
):
    class Broken(InProcessBackend):
        def provision(self, spec: Any) -> str:
            raise OSError("no room")

    HOOKS.clear()
    rig = Rig()
    manager, executor = build_manager(rig.env, backend=Broken(profile="test"))
    runner = TaskRunner(rig.tasks, executor, manager)
    task = rig.task(two_steps(rig), max_attempts=3)
    report = runner.run_once(OWNER, "w1")
    assert (report.outcome, report.error_code) == ("retrying", "sandbox_unavailable")
    assert rig.env.repo._executions == [] and manager.registry.count() == 0
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.RETRYING
    with pytest.raises(SandboxOpenError):
        manager.run(
            OWNER,
            rig.tasks.get(OWNER, task.id),
            "w1",
            60,
            lambda s: None,
            lambda r: ("completed", None),
        )


# ---------------------------------------------------------------------------- every real entry path


def test_retries_and_delegated_children_each_run_in_their_own_sandbox_with_their_own_attribution(
    rig: Rig,
) -> None:
    from app.agents.models import AgentVersionCreate
    from app.agents.service import AgentService
    from app.tasks.models import DelegateCreate

    url = f"{gmail.API}/messages/m1"
    good = rig.env.google.responses[url]
    task = rig.task(two_steps(rig), max_attempts=3)
    rig.env.google.responses[url] = Response(503, text="down")
    assert rig.run("w1").outcome == "retrying"
    rig.env.google.responses[url] = good
    rig.env.clock.advance(seconds=60)
    assert rig.run("w2").outcome == "completed"
    rows = sorted(rig.sandbox._repo.list_executions(OWNER, task.id, 10), key=lambda r: r.attempt)
    assert [(r.attempt, r.worker, r.status) for r in rows] == [
        (1, "w1", SandboxStatus.FAILED),
        (2, "w2", SandboxStatus.COMPLETED),
    ]
    assert rows[0].id != rows[1].id and rows[0].agent_version == rows[1].agent_version == 1
    # a delegated child: its own task, agent version and sandbox
    b = rig.env.agent()
    AgentService(rig.env.agents).create_version(
        OWNER, b, AgentVersionCreate(instructions="specialist", publish=True)
    )
    parent = rig.task([rig.call(SEARCH, {"query": "p"})])
    parent_claim = rig.tasks.claim(OWNER, "w-parent")
    assert parent_claim is not None and parent_claim.id == parent.id
    child = rig.tasks.delegate(OWNER, parent.id, DelegateCreate(title="child", agent_id=b))
    ran = rig.run("w-child")
    assert ran.task_id == child.id
    [child_row] = rig.sandbox._repo.list_executions(OWNER, child.id, 5)
    assert (child_row.agent_id, child_row.agent_version, child_row.task_id) == (b, 2, child.id)
    assert (
        rig.sandbox._repo.list_executions(OWNER, parent.id, 5) == []
    )  # the parent's claim is not a sandbox run
    assert rig.active.count() == 0


def test_the_usage_attempt_record_points_at_its_own_sandbox_for_every_attempt(rig: Rig) -> None:
    from app.usage.repository import InMemoryRepository as InMemoryUsage
    from app.usage.service import UsageService

    usage_repo = InMemoryUsage(
        rig.env.clock.now, claim_check=claim_holds(rig.env.task_repo, rig.env.clock.now)
    )
    runner = TaskRunner(
        rig.tasks, rig.executor, rig.sandbox, usage=UsageService(usage_repo, rig.env.task_repo)
    )
    url = f"{gmail.API}/messages/m1"
    good = rig.env.google.responses[url]
    task = rig.task(two_steps(rig), max_attempts=3)
    rig.env.google.responses[url] = Response(503, text="down")
    runner.run_once(OWNER, "w1")
    rig.env.google.responses[url] = good
    rig.env.clock.advance(seconds=60)
    runner.run_once(OWNER, "w2")
    rows = {r.attempt: r.id for r in rig.sandbox._repo.list_executions(OWNER, task.id, 10)}
    attempts = {
        r.provenance["attempt"]: r.provenance["sandbox_id"]
        for r in usage_repo._records
        if r.category.value == "task_execution"
    }
    assert attempts == {1: str(rows[1]), 2: str(rows[2])} and len(set(attempts.values())) == 2
    assert all(
        r.provenance["isolation"] == "logical"
        for r in usage_repo._records
        if r.category.value == "task_execution"
    )


def test_the_dispatcher_only_ever_executes_through_run_once_of_its_runner() -> None:
    source = (APP / "execution" / "dispatcher.py").read_text("utf-8")
    tree = ast.parse(source)
    called = {
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert "run_once" in called and not (
        {"invoke", "_run_claimed", "_execute", "_run_steps"} & called
    )
    assert not any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id in {"TaskRunner", "ToolExecutor"}
        for n in ast.walk(tree)
    )


def test_the_executor_rechecks_the_claim_even_for_a_registered_active_context(rig: Rig) -> None:
    task = claimed(rig)
    session = rig.sandbox.open(OWNER, task, "w1", 60)
    rig.env.clock.advance(
        seconds=3600
    )  # the lease lapses and another worker takes the task over...
    taken = rig.tasks.claim(OWNER, "w2")
    assert taken is not None and taken.attempts == 2
    assert (
        session.context.active is True
    )  # ...but w1's context was never revoked (no sandbox opened for w2)
    with pytest.raises(SandboxViolation) as stale:
        rig.executor.invoke(OWNER, request_for(rig, task), session.context)
    assert stale.value.code == "claim_not_held" and rig.env.repo._executions == []
    session._close("lost_claim")


def test_a_disabled_manager_cannot_open_a_sandbox_directly_either(rig: Rig) -> None:
    task = claimed(rig)
    disabled, _ = build_manager(rig.env, enabled=False)
    with pytest.raises(SandboxConfigurationError) as refused:
        disabled.open(OWNER, task, "w1", 60)
    assert refused.value.code == "sandbox_disabled" and disabled.registry.count() == 0
