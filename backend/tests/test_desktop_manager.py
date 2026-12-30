# ruff: noqa: E501
"""The agent's desktop through the real sandbox manager, runner and executor, over a scripted machine (S7-T01)."""

from typing import Any
from uuid import uuid4

import pytest

from app.sandbox import service
from app.sandbox.desktop import DesktopError, DesktopState, InMemoryDesktops
from app.sandbox.service import SandboxOpenError
from app.skills.errors import ConflictError
from app.tasks.models import TaskCancel, TaskCreate
from tests.test_computer_environment import CLICK, SHOT, TOOL_IDS, Rig, desktop
from tests.test_connectors import MEMBER, OWNER, OWNER_B


def desk() -> tuple[Rig, InMemoryDesktops]:
    rig, repo = desktop(), InMemoryDesktops()
    rig.sandbox._desktops = repo
    return rig, repo


def ends(repo: InMemoryDesktops) -> list[tuple[str, str | None]]:
    return [(r.state.value, r.close_reason) for r in repo.rows.values()]


def paused() -> tuple[Rig, InMemoryDesktops, Any]:
    rig, repo = desk()
    task = rig.task([rig.step(SHOT), rig.step(CLICK, x=1, y=1)])
    assert rig.run().outcome == "awaiting_approval"
    return rig, repo, task


def test_every_task_gets_a_new_machine_that_belongs_to_its_agent_and_is_gone_after_it() -> None:
    rig, repo = desk()
    seen: list[tuple[Any, Any]] = []
    provision = rig.backend.provision

    def watch(spec: Any) -> str:
        [live] = repo.list_live(OWNER)  # the owner is on record before the machine exists
        seen.append((live.agent_id, live.attached_task_id))
        assert spec.desktop
        return str(provision(spec))

    rig.backend.provision = watch
    first, second = rig.task([rig.step(SHOT)]), rig.task([rig.step(SHOT)])
    assert [rig.run().outcome, rig.run().outcome] == ["completed", "completed"]
    assert {agent for agent, _ in seen} == {rig.agent}
    assert {task for _, task in seen} == {first.id, second.id}
    assert rig.backend.provisioned == 2 and rig.backend.live() == 0
    assert ends(repo) == [("closed", "task_ended")] * 2


def test_a_task_without_computer_tools_takes_no_desktop() -> None:
    rig, repo = desk()
    rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=rig.agent, steps=[{"title": "a"}]))
    rig.run()
    assert rig.backend.provisioned == 1 and repo.rows == {}


def test_two_agents_never_share_and_one_agent_has_one() -> None:
    repo, one, other, task = InMemoryDesktops(), uuid4(), uuid4(), uuid4()
    mine, theirs = repo.open(OWNER, one, task, "x"), repo.open(OWNER, other, uuid4(), "x")
    assert mine.id != theirs.id and mine.state is DesktopState.BUSY
    with pytest.raises(DesktopError, match="desktop_busy"):
        repo.open(OWNER, one, uuid4(), "x")
    again = repo.open(OWNER, one, task, "x")  # a retry of the same task replaces its own
    assert again.id != mine.id and repo.rows[mine.id].close_reason == "replaced"
    assert repo.list_live(OWNER_B) == [] and not repo.close(OWNER_B, task, "x")


def test_a_taken_desktop_starts_no_machine_and_the_task_is_tried_again() -> None:
    rig, repo = desk()
    repo.open(OWNER, rig.agent, uuid4(), "x")
    rig.task([rig.step(SHOT)], max_attempts=2)
    report = rig.run()
    assert (report.outcome, report.error_code) == ("retrying", "desktop_busy")
    assert rig.backend.provisioned == 0 and len(repo.list_live(OWNER)) == 1  # the other's stays


def test_the_plan_decides_how_many_and_none_fails_for_good() -> None:
    rig, repo = desk()
    repo.limits[OWNER.tenant.tenant_id] = 1
    repo.open(OWNER, uuid4(), uuid4(), "x")
    with pytest.raises(DesktopError, match="desktop_cap_reached"):
        repo.open(OWNER, uuid4(), uuid4(), "x")
    repo.limits[OWNER.tenant.tenant_id] = 0
    rig.task([rig.step(SHOT)], max_attempts=3)
    report = rig.run()
    assert (report.outcome, report.error_code) == ("failed", "desktops_not_enabled")


@pytest.mark.parametrize(
    ("fault", "end"),
    [("provision", ("closed", "task_ended")), ("destroy", ("failed", "cleanup_failed"))],
)
def test_a_provider_fault_never_leaves_the_agent_without_a_desktop(
    fault: str, end: tuple[str, str]
) -> None:
    rig, repo = desk()

    def broken(_: Any) -> Any:
        raise RuntimeError("provider down")

    setattr(rig.backend, fault, broken)
    rig.task([rig.step(SHOT)], max_attempts=1)
    rig.run()
    assert repo.list_live(OWNER) == []
    assert ends(repo) == [end]  # "failed" when there is no proof that the machine is gone


def test_the_desktop_waits_with_its_task_for_the_person() -> None:
    rig, repo, task = paused()
    rig.runner.sweep(MEMBER)
    assert [d.attached_task_id for d in repo.list_live(OWNER)] == [task.id]
    rig.tasks.cancel(OWNER, task.id, TaskCancel())
    rig.runner.sweep(MEMBER)
    assert rig.backend.live() == 0 and ends(repo) == [("closed", "task_ended")]


@pytest.mark.parametrize("stop", ["agent", "everything"])
def test_a_staff_stop_ends_a_waiting_desktop_at_the_next_sweep(stop: str) -> None:
    rig, repo, _ = paused()
    if stop == "agent":
        rig.env.task_repo.stopped_agents.add(rig.agent)
    else:
        rig.env.task_repo.halted = True
    rig.runner.sweep(MEMBER)
    assert rig.backend.live() == 0 and repo.list_live(OWNER) == []


def test_a_suspended_tenant_keeps_no_machine_even_when_its_records_cannot_be_reached() -> None:
    rig, repo, _ = paused()
    assert rig.runner.drop_tenant(OWNER_B.tenant.tenant_id) == 0 and rig.backend.live() == 1
    assert rig.runner.drop_tenant(OWNER.tenant.tenant_id) == 1 and rig.backend.live() == 0
    assert len(repo.list_live(OWNER)) == 1  # settled by the sweep once the tenant is served again


def test_two_missed_health_checks_end_a_waiting_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    rig, repo, _ = paused()
    monkeypatch.setattr(service, "HEALTH_SECONDS", 0)
    rig.runner.sweep(MEMBER)
    [row] = repo.list_live(OWNER)
    assert row.health_misses == 0 and row.last_health_at is not None
    rig.backend.answers = False
    rig.runner.sweep(MEMBER)
    assert rig.backend.live() == 1  # one miss is not enough
    rig.runner.sweep(MEMBER)
    assert rig.backend.live() == 0 and ends(repo) == [("failed", "health_failed")]


def test_a_desktop_of_a_dead_worker_is_freed_by_the_sweep() -> None:
    rig, repo = desk()
    repo.open(OWNER, rig.agent, uuid4(), "x")  # no sandbox record says its task runs
    rig.runner.sweep(MEMBER)
    assert ends(repo) == [("failed", "worker_lost")]


def test_a_refused_attachment_opens_nothing() -> None:
    rig, repo = desk()

    def refuse(*_: Any) -> Any:
        raise ConflictError  # as the database does for another agent's task

    repo.open = refuse  # type: ignore[method-assign,assignment]
    rig.task([rig.step(SHOT)])
    task = rig.tasks.claim(OWNER, "w1", 60)
    assert task is not None and task.tool_scope == TOOL_IDS
    with pytest.raises(SandboxOpenError):
        rig.sandbox.run(OWNER, task, "w1", 60, lambda s: None, lambda r: ("completed", None))
    assert rig.backend.provisioned == 0
