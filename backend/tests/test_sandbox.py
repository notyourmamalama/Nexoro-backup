# ruff: noqa: E501
"""Sandbox and execution isolation (offline): every worker attempt runs inside a session that is a
capability gateway with limits; its lifecycle is fenced on the claim, always cleaned up and audited.
In-memory stores; the SQL is reviewed in ``test_sandbox_sql.py``. Isolation here is LOGICAL (the
audit record says so): nothing executes untrusted code yet, see ``app.sandbox.backend``."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response

from app.connectors import gmail
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.execution.runner import TaskRunner
from app.memory.repository import StaleClaimError
from app.sandbox.backend import InProcessBackend
from app.sandbox.context import LimitError
from app.sandbox.models import Limits, SandboxSpec, SandboxStatus
from app.sandbox.repository import InMemoryRepository as InMemorySandbox
from app.sandbox.repository import NewSandbox, SandboxClose
from app.sandbox.service import SandboxManager
from app.skills.errors import ConflictError
from app.tasks.models import TaskCreate, TaskStatus
from app.usage.repository import InMemoryRepository as InMemoryUsage
from app.usage.service import UsageService
from tests.rbac_support import TENANT_A
from tests.sandbox_support import build_manager, claim_holds
from tests.test_connectors import OWNER, OWNER_B, VIEWER
from tests.test_task_runner import GET, HOOKS, SEARCH, Rig
from tests.test_tasks import OWNER as TASK_OWNER
from tests.test_tasks import Env as TaskEnv


class Tick:
    """A controllable monotonic clock for the limits."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Harness:
    def __init__(self, limits: Limits | None = None, backend: Any = None, repo: Any = None) -> None:
        HOOKS.clear()
        self.rig = Rig()
        e = self.rig.env
        self.tick = Tick()
        self.backend = backend or InProcessBackend(profile="test")
        self.repo = repo or InMemorySandbox(
            e.clock.now, claim_check=claim_holds(e.task_repo, e.clock.now)
        )
        self.manager, self.executor = build_manager(
            e, limits=limits, backend=self.backend, repo=self.repo, clock=self.tick
        )
        self.usage_repo = InMemoryUsage(
            e.clock.now, claim_check=claim_holds(e.task_repo, e.clock.now)
        )
        self.runner = TaskRunner(
            self.rig.tasks,
            self.executor,
            self.manager,
            usage=UsageService(self.usage_repo, e.task_repo),
        )

    def task(self, steps: list[dict[str, Any]] | None = None, **kw: Any) -> Any:
        both = [
            self.rig.call(SEARCH, {"query": "is:unread"}),
            self.rig.call(GET, {"message_id": "m1"}),
        ]
        return self.rig.task(steps if steps is not None else both, **kw)

    def run(self, worker: str = "w1", lease: int = 60) -> Any:
        return self.runner.run_once(OWNER, worker, lease)

    def audit(self, task: Any) -> list[Any]:
        return sorted(self.repo.list_executions(OWNER, task.id, 50), key=lambda r: r.attempt)


@pytest.fixture
def h() -> Harness:
    return Harness()


# ---------------------------------------------------------------------------- a run inside the boundary


def test_a_task_runs_inside_its_sandbox_and_the_execution_is_audited_and_cleaned_up(
    h: Harness,
) -> None:
    task = h.task()
    assert h.run().outcome == "completed"
    [row] = h.audit(task)
    assert (row.status, row.outcome_code, row.cleanup) == (SandboxStatus.COMPLETED, None, "done")
    assert (row.tenant_id, row.task_id, row.attempt, row.worker) == (TENANT_A, task.id, 1, "w1")
    assert (row.agent_id, row.agent_version, row.backend, row.isolation) == (
        h.rig.agent,
        1,
        "in_process",
        "logical",
    )
    assert (
        (row.steps_run, row.tool_calls, row.denied_calls) == (2, 2, 0)
        and row.output_bytes > 0
        and row.closed_at is not None
    )
    assert (
        row.limits.wall_seconds == Limits().wall_seconds
    )  # the heartbeat renews the claim, so the configured wall limit is the bound
    assert h.backend.live() == 0  # the environment was destroyed


def test_the_attempt_usage_record_names_the_sandbox_and_how_isolated_it_was(h: Harness) -> None:
    task = h.task()
    h.run()
    [row] = h.audit(task)
    attempts = [r for r in h.usage_repo._records if r.category.value == "task_execution"]
    assert [(r.provenance["sandbox_id"], r.provenance["isolation"]) for r in attempts] == [
        (str(row.id), "logical")
    ]


def test_the_wall_limit_not_the_lease_bounds_the_deadline_and_a_retry_gets_its_own_sandbox() -> (
    None
):
    h = Harness(Limits(wall_seconds=1000))
    url = f"{gmail.API}/messages/m1"
    good = h.rig.env.google.responses[url]
    task = h.task(max_attempts=3)
    h.rig.env.google.responses[url] = Response(503, text="down")
    first = h.run(lease=10)
    assert first.outcome == "retrying"
    h.rig.env.google.responses[url] = good
    h.rig.env.clock.advance(seconds=60)
    assert h.run("w2", lease=100).outcome == "completed"
    one, two = h.audit(task)
    assert (one.attempt, one.status, one.outcome_code, one.limits.wall_seconds) == (
        1,
        SandboxStatus.FAILED,
        "provider_unavailable",
        1000,
    )
    assert (two.attempt, two.status, two.limits.wall_seconds, two.worker) == (
        2,
        SandboxStatus.COMPLETED,
        1000,
        "w2",
    )
    assert (
        one.id != two.id and h.backend.live() == 0 and one.agent_version == two.agent_version == 1
    )


# ---------------------------------------------------------------------------- capabilities and limits


def test_a_tool_outside_the_declared_scope_is_an_audited_denial_and_ends_the_attempt(
    h: Harness,
) -> None:
    task = h.task(scope=[SEARCH])  # the second step needs GET
    report = h.run()
    assert (report.outcome, report.error_code) == ("failed", "tool_outside_task_scope")
    [row] = h.audit(task)
    assert (row.status, row.outcome_code, row.tool_calls, row.denied_calls) == (
        SandboxStatus.FAILED,
        "tool_outside_task_scope",
        2,
        1,
    )
    assert [(e.tool_id, e.status.value) for e in h.rig.env.repo._executions] == [
        (SEARCH, "succeeded"),
        (GET, "denied"),
    ]


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        (Limits(max_tool_calls=1), "sandbox_tool_limit"),
        (Limits(max_steps=1), "sandbox_step_limit"),
        (Limits(max_output_bytes=5), "sandbox_output_limit"),
    ],
)
def test_resource_limits_end_the_attempt_with_a_fixed_non_retryable_code(
    limits: Limits, code: str
) -> None:
    h = Harness(limits)
    task = h.task(max_attempts=3)
    report = h.run()
    assert (report.outcome, report.error_code) == (
        "failed",
        code,
    )  # not retried: it would fail the same way
    [row] = h.audit(task)
    assert row.status is SandboxStatus.FAILED and row.outcome_code == code and h.backend.live() == 0
    assert h.rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED


def test_the_deadline_stops_work_between_steps_is_retryable_and_resumes_in_a_new_sandbox() -> None:
    h = Harness(Limits(wall_seconds=30))
    task = h.task(max_attempts=3)
    HOOKS.append(
        lambda: setattr(h.tick, "t", h.tick.t + 1000)
    )  # the first provider call takes "too long"
    first = h.run()
    assert (first.outcome, first.error_code) == ("retrying", "sandbox_timeout")
    HOOKS.clear()
    h.rig.env.clock.advance(seconds=60)
    assert h.run("w2").outcome == "completed"
    one, two = h.audit(task)
    assert (one.status, one.outcome_code, one.steps_run) == (
        SandboxStatus.TIMED_OUT,
        "sandbox_timeout",
        1,
    )
    assert (
        two.status is SandboxStatus.COMPLETED and two.steps_run == 1
    )  # only the unfinished step ran again
    assert h.backend.live() == 0


def test_the_gateway_refuses_work_after_the_deadline(h: Harness) -> None:
    h.task()
    claimed = h.rig.tasks.claim(OWNER, "w1")
    assert claimed is not None
    session = h.manager.open(OWNER, claimed, "w1", 60)
    h.tick.t += 600  # past this attempt's deadline, inside the session's 25 minutes
    with pytest.raises(LimitError) as late:
        session.begin_step()
    assert late.value.code == "sandbox_timeout"
    step = h.rig.tasks.steps(OWNER, claimed.id)[0]
    with pytest.raises(LimitError):  # and no tool call either
        session.invoke(
            tool=SEARCH, connection_id=uuid4(), skill_id=uuid4(), step_id=step.id, input={}
        )
    session._close("failed", "sandbox_timeout")
    [row] = h.repo.list_executions(OWNER, claimed.id, 5)
    assert (
        row.status is SandboxStatus.TIMED_OUT
        and h.backend.live() == 0
        and h.rig.env.repo._executions == []
    )


# ---------------------------------------------------------------------------- tenants, identity, credentials


def test_a_sandbox_belongs_to_one_tenant_and_cannot_be_opened_or_read_across_tenants(
    h: Harness,
) -> None:
    task = h.task()
    claimed = h.rig.tasks.claim(OWNER, "w1")
    assert claimed is not None and claimed.id == task.id
    with pytest.raises(TenantNotFoundError):
        h.manager.open(OWNER_B, claimed, "w1", 60)  # tenant B principal, tenant A task
    assert h.backend.live() == 0 and h.repo.list_executions(OWNER, None, 10) == []
    session = h.manager.open(OWNER, claimed, "w1", 60)
    assert (
        h.repo.get(OWNER_B, session.id) is None and h.repo.list_executions(OWNER_B, None, 10) == []
    )
    assert (
        h.manager.list_executions(OWNER_B, None) == []
        and h.manager.reap(OWNER_B, h.rig.env.clock.now() + timedelta(days=1)) == 0
    )
    with pytest.raises(PermissionDeniedError):
        h.manager.open(VIEWER, claimed, "w1", 60)
    session._close("completed")


def test_the_session_holds_no_credential_and_the_backend_is_told_only_identities_and_limits(
    h: Harness,
) -> None:
    task = h.task()
    claimed = h.rig.tasks.claim(OWNER, "w1")
    assert claimed is not None
    session = h.manager.open(OWNER, claimed, "w1", 60)
    assert sorted(a for a in dir(session) if not a.startswith("_")) == [
        "active",
        "begin_step",
        "context",
        "id",
        "invoke",
        "isolation",
        "require_active",
    ]
    assert "token" not in repr(session).lower() and str(task.id) not in repr(session)
    [spec] = h.backend._live.values()
    assert isinstance(spec, SandboxSpec) and set(SandboxSpec.model_fields) == {
        "tenant_id",
        "task_id",
        "attempt",
        "agent_id",
        "agent_version",
        "tools",
        "limits",
        "isolation_required",
        "egress_allow",
        "egress_digest",
        "desktop",
    }
    assert spec.tools == (SEARCH, GET) and spec.agent_version == 1 and spec.tenant_id == TENANT_A
    session._close("completed")
    dumped = " ".join(r.model_dump_json() for r in h.repo.list_executions(OWNER, None, 10)).lower()
    assert "token" not in dumped and "secret" not in dumped and "credential" not in dumped


def test_without_a_pinned_agent_version_nothing_runs_in_a_sandbox(h: Harness) -> None:
    task = h.rig.tasks.create(OWNER, TaskCreate(title="t"))  # no agent: pending, cannot be claimed
    assert task.agent_version is None
    claimed = task.model_copy(update={"status": TaskStatus.RUNNING})
    with pytest.raises(ConflictError):
        h.manager.open(OWNER, claimed, "w1", 60)
    assert h.backend.live() == 0


# ---------------------------------------------------------------------------- the claim fence


def test_a_worker_that_lost_the_claim_cannot_open_a_sandbox_and_nothing_leaks(h: Harness) -> None:
    h.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=h.rig.agent, max_attempts=3))
    first = h.rig.tasks.claim(OWNER, "w1")
    assert first is not None
    h.rig.env.clock.advance(seconds=3600)
    second = h.rig.tasks.claim(OWNER, "w2")
    assert second is not None
    for stale, worker in ((first, "w1"), (second, "w1")):
        with pytest.raises(StaleClaimError):
            h.manager.open(OWNER, stale, worker, 60)
    assert h.repo.list_executions(OWNER, None, 10) == [] and h.backend.live() == 0
    session = h.manager.open(OWNER, second, "w2", 60)
    with pytest.raises(ConflictError):  # one sandbox per (task, attempt)
        h.manager.open(OWNER, second, "w2", 60)
    assert h.backend.live() == 1  # the failed second open created nothing that stays
    session._close("completed")
    assert h.backend.live() == 0


def test_the_runner_reports_a_lost_claim_when_the_sandbox_cannot_be_opened_for_that_reason(
    h: Harness,
) -> None:
    task = h.task()
    claimed = h.rig.tasks.claim(OWNER, "w1")
    assert claimed is not None and claimed.id == task.id
    h.rig.env.clock.advance(seconds=3600)  # the claim lapses before the runner opens the sandbox
    report = h.runner._run_claimed(OWNER, claimed, "w1")
    assert report.outcome == "lost_claim" and h.repo.list_executions(OWNER, task.id, 5) == []
    assert h.rig.env.repo._executions == []  # no tool ran outside the boundary


# ---------------------------------------------------------------------------- lifecycle and failure paths


def test_an_unexpected_error_still_closes_and_cleans_the_sandbox(h: Harness) -> None:
    task = h.task()

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a bug in the runner's own collaborator")

    h.rig.tasks.complete = boom  # type: ignore[method-assign]  # fails after the steps ran
    with pytest.raises(RuntimeError):
        h.run()
    [row] = h.audit(task)
    assert (row.status, row.outcome_code, row.cleanup) == (
        SandboxStatus.FAILED,
        "internal_error",
        "done",
    ) and h.backend.live() == 0


def test_a_failed_cleanup_is_recorded_and_a_failed_audit_save_never_changes_the_task() -> None:
    class Leaky(InProcessBackend):
        def destroy(self, handle: str) -> None:
            raise OSError("could not remove the environment")

    h = Harness(backend=Leaky())
    task = h.task()
    assert h.run().outcome == "completed"
    [row] = h.audit(task)
    assert row.cleanup == "failed" and row.status is SandboxStatus.COMPLETED

    class Flaky(InMemorySandbox):
        def close(self, *args: Any, **kwargs: Any) -> Any:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    h2 = Harness(repo=Flaky(claim_check=None))
    h2.repo._claim_check = claim_holds(h2.rig.env.task_repo, h2.rig.env.clock.now)
    task2 = h2.task()
    assert (
        h2.run().outcome == "completed"
        and h2.rig.tasks.get(OWNER, task2.id).status is TaskStatus.COMPLETED
    )
    assert h2.backend.live() == 0


def test_when_the_sandbox_cannot_be_opened_the_attempt_fails_closed_without_running_anything() -> (
    None
):
    class Down(InMemorySandbox):
        def open(self, *args: Any, **kwargs: Any) -> Any:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    h = Harness(repo=Down())
    task = h.task(max_attempts=3)
    report = h.run()
    assert (report.outcome, report.error_code) == ("retrying", "sandbox_unavailable")
    assert h.rig.env.repo._executions == [] and h.backend.live() == 0  # nothing ran, nothing leaked
    assert h.rig.tasks.get(OWNER, task.id).status is TaskStatus.RETRYING


def test_a_closed_execution_cannot_be_rewritten_and_the_reaper_only_touches_open_ones(
    h: Harness,
) -> None:
    task = h.task()
    h.run()
    [done] = h.audit(task)
    assert (
        h.manager.reap(OWNER, h.rig.env.clock.now() + timedelta(days=1)) == 0
    )  # closed rows are left alone
    assert (
        h.repo.close(
            OWNER,
            done.id,
            SandboxClose(
                status=SandboxStatus.FAILED,
                outcome_code="x",
                wall_ms=1,
                steps_run=0,
                tool_calls=0,
                denied_calls=0,
                output_bytes=0,
                cleanup="done",
            ),
        )
        is None
    )
    again = h.repo.get(OWNER, done.id)
    assert (
        again is not None and again.status is SandboxStatus.COMPLETED and again.outcome_code is None
    )
    other = h.task()
    claimed = h.rig.tasks.claim(OWNER, "w9")
    assert claimed is not None and claimed.id == other.id
    crashed = h.manager.open(OWNER, claimed, "w9", 60)  # a worker that dies before closing
    assert h.manager.reap(OWNER, h.rig.env.clock.now() + timedelta(days=1)) == 1
    row = h.repo.get(OWNER, crashed.id)
    assert row is not None and (row.status, row.cleanup) == (SandboxStatus.ABANDONED, "failed")
    assert crashed._close("completed") is None  # the late close finds it already ended


def test_the_new_backend_seam_is_a_protocol_a_real_boundary_can_implement() -> None:
    backend = InProcessBackend()
    spec = SandboxSpec(
        tenant_id=uuid4(),
        task_id=uuid4(),
        attempt=1,
        agent_id=uuid4(),
        agent_version=1,
        tools=(),
        limits=Limits(),
    )
    handle = backend.provision(spec)
    assert backend.live() == 1 and (backend.name, backend.isolation) == ("in_process", "logical")
    backend.destroy(handle)
    backend.destroy(handle)  # safe twice
    assert backend.live() == 0
    assert NewSandbox.__dataclass_fields__.keys() >= {"isolation", "backend", "limits"}


# ---------------------------------------------------------------------------- API


class ToolExecutor_double:  # noqa: N801
    def required_isolation(self, tool_ids: Any) -> str:
        return "logical"

    def needs_egress(self, tool_ids: Any) -> bool:
        return False


def test_the_audit_api_is_read_only_tenant_scoped_and_role_guarded() -> None:
    env = TaskEnv()
    repo = InMemorySandbox(env.clock.now, claim_check=lambda p, f: True)
    env.w.app.state.sandbox_repository = repo
    agent = env.agent()
    task = env.task(agent_id=agent)
    claimed = env.svc.claim(TASK_OWNER, "w1")
    assert claimed is not None
    # a bare executor double: this test opens one sandbox only to have an audit row to read
    SandboxManager(repo, ToolExecutor_double(), InProcessBackend()).open(  # type: ignore[arg-type]
        TASK_OWNER, claimed, "w1", 60
    )
    send = env.send
    rows = send("GET", TENANT_A, f"/sandbox/executions?task_id={task.id}", "owner_a")
    assert rows.status_code == 200 and len(rows.json()) == 1
    body = rows.json()[0]
    assert (body["status"], body["isolation"], body["agent_version"], body["attempt"]) == (
        "running",
        "logical",
        1,
        1,
    )
    assert "tenant_id" not in body and "created_by" not in body
    assert send("GET", TENANT_A, "/sandbox/executions", "member_a").status_code == 200
    assert (
        send("GET", TENANT_A, "/sandbox/executions", "viewer_a").status_code == 403
        and send("GET", TENANT_A, "/sandbox/executions", None).status_code == 401
    )
    from tests.rbac_support import TENANT_B

    assert send("GET", TENANT_B, "/sandbox/executions", "viewer_a").json() == []
    assert send("GET", TENANT_A, "/sandbox/executions?limit=0", "owner_a").status_code == 422
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert send(method, TENANT_A, "/sandbox/executions", "owner_a", {}).status_code == 405
    env.w.app.state.sandbox_repository = None
    assert send("GET", TENANT_A, "/sandbox/executions", "owner_a").status_code == 503


def test_closing_twice_destroys_the_environment_once_and_records_one_outcome() -> None:
    class Counting(InProcessBackend):
        destroyed = 0

        def destroy(self, handle: str) -> None:
            Counting.destroyed += 1
            super().destroy(handle)

    h = Harness(backend=Counting())
    h.task()
    claimed = h.rig.tasks.claim(OWNER, "w1")
    assert claimed is not None
    session = h.manager.open(OWNER, claimed, "w1", 60)
    first = session._close("completed")
    assert first is not None and session._close("failed", "late") is None
    assert Counting.destroyed == 1
    [row] = h.repo.list_executions(OWNER, claimed.id, 5)
    assert row.status is SandboxStatus.COMPLETED and row.outcome_code is None
