# ruff: noqa: E501
"""The desktop lifecycle over the in-memory repository and the fake backend (no provider, no database)."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope
from app.sandbox.desktop import (
    MAX_MISSES,
    Desktop,
    DesktopError,
    DesktopManager,
    DesktopState,
    FakeDesktopBackend,
    InMemoryDesktops,
)
from app.skills.errors import ConflictError
from tests.test_memory_postgres import principal


@pytest.fixture
def rig() -> tuple[DesktopManager, FakeDesktopBackend, InMemoryDesktops]:
    backend, repo = FakeDesktopBackend(), InMemoryDesktops()
    return DesktopManager(repo, backend, max_live=2), backend, repo


def test_each_agent_gets_its_own_desktop_and_ensure_is_idempotent(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, _ = rig
    p, a, b = principal(), uuid4(), uuid4()
    first, again, second = manager.ensure(p, a), manager.ensure(p, a), manager.ensure(p, b)
    assert first.id == again.id != second.id
    assert first.state is DesktopState.READY and len(backend.live) == 2
    assert {who[1] for who in backend.live.values()} == {a, b}


def test_a_second_task_waits_and_attaches_after_release(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, _ = rig
    p, agent = principal(), uuid4()
    desktop = manager.ensure(p, agent)
    busy = manager.attach(p, desktop, uuid4())
    assert busy is not None and busy.state is DesktopState.BUSY
    assert manager.attach(p, desktop, uuid4()) is None  # queued, not failed
    handle = next(iter(backend.live))
    backend.dirty.add(handle)
    ready = manager.release(p, busy)
    assert ready is not None and ready.state is DesktopState.READY and handle not in backend.dirty
    assert manager.attach(p, ready, uuid4()) is not None


def test_a_failed_reset_destroys_the_desktop_instead_of_reusing_it(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, repo = rig
    p, agent = principal(), uuid4()
    busy = manager.attach(p, manager.ensure(p, agent), uuid4())
    backend.fail_reset = True
    assert busy is not None and manager.release(p, busy) is None
    assert backend.live == {} and repo.get_live(p, agent) is None


def test_two_missed_health_checks_replace_the_desktop(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, repo = rig
    p, agent = principal(), uuid4()
    old = manager.ensure(p, agent)
    handle = next(iter(backend.live))
    row: Desktop | None = manager.check(p, old)
    assert row is not None and row.health_misses == 0 and row.last_health_at is not None
    backend.unhealthy.add(handle)
    for _ in range(MAX_MISSES - 1):
        assert manager.check(p, old) is not None
    assert manager.check(p, old) is None and backend.live == {}
    new = manager.ensure(p, agent)
    assert new.id != old.id and new.state is DesktopState.READY


def test_shutdown_kills_exactly_once_and_is_idempotent(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, repo = rig
    p, agent = principal(), uuid4()
    manager.ensure(p, agent)
    assert manager.shutdown(p, agent, "agent_stopped") is True
    assert manager.shutdown(p, agent, "agent_stopped") is False
    assert len(backend.kills) == 1 and repo.get_live(p, agent) is None


def test_tenant_shutdown_ends_every_desktop_and_recovery_finds_an_orphan(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, _ = rig
    p, agent = principal(), uuid4()
    manager.ensure(p, agent)
    manager.ensure(p, uuid4())
    assert manager.shutdown_tenant(p, "tenant_suspended") == 2 and backend.live == {}
    orphan = backend.provision(
        p.tenant.tenant_id, agent
    )  # a desktop a dead worker left, with no row
    assert manager.shutdown(p, agent, "recover") is False and orphan not in backend.live


def test_the_cap_refuses_an_extra_desktop_and_a_provider_failure_leaves_no_live_row(rig) -> None:  # type: ignore[no-untyped-def]
    manager, backend, repo = rig
    p = principal()
    manager.ensure(p, uuid4())
    manager.ensure(p, uuid4())
    with pytest.raises(DesktopError) as capped:
        manager.ensure(p, uuid4())
    assert capped.value.code == "desktop_cap_reached"
    manager.shutdown_tenant(p, "done")
    backend.fail_provision = True
    agent = uuid4()
    with pytest.raises(DesktopError) as failed:
        manager.ensure(p, agent)
    assert failed.value.code == "provision_failed" and repo.get_live(p, agent) is None


def test_the_repository_refuses_a_second_live_desktop_and_other_tenants_cannot_move_one() -> None:
    repo, agent = InMemoryDesktops(), uuid4()
    mine, other = (
        principal(),
        TenantPrincipal(user_id=uuid4(), tenant=TenantScope(uuid4(), TenantRole.MEMBER)),
    )
    row = repo.create(mine, agent, "fake")
    with pytest.raises(ConflictError):
        repo.create(mine, agent, "fake")
    assert repo.move(other, row.id, (DesktopState.PROVISIONING,), DesktopState.READY) is None
    assert datetime.now(UTC) >= row.created_at


def test_the_sweep_ends_stopped_idle_and_overage_desktops_but_not_busy_or_fresh_ones() -> None:
    from datetime import timedelta

    now = [datetime(2026, 12, 9, tzinfo=UTC)]
    backend, repo = FakeDesktopBackend(), InMemoryDesktops(clock=lambda: now[0])
    manager = DesktopManager(
        repo, backend, idle=timedelta(minutes=5), max_age=timedelta(hours=1), clock=lambda: now[0]
    )
    p, stopped, idle, working = principal(), uuid4(), uuid4(), uuid4()
    for agent in (stopped, idle, working):
        manager.ensure(p, agent)
    manager.attach(p, manager.ensure(p, working), uuid4())
    assert manager.sweep(p) == 0  # nothing is old yet; the idle grace starts here
    assert manager.sweep(p, lambda a: "agent_stopped" if a == stopped else None) == 1
    now[0] += timedelta(minutes=6)
    assert manager.sweep(p) == 1  # the unused one is idle; the busy one is not
    assert repo.get_live(p, idle) is None and repo.get_live(p, working) is not None
    now[0] += timedelta(hours=2)
    assert manager.sweep(p) == 1 and backend.live == {}  # max lifetime ends even a busy one


def test_the_clients_plan_limit_lowers_the_cap_and_zero_means_none(rig) -> None:  # type: ignore[no-untyped-def]
    manager, _, repo = rig  # platform cap is 2
    p = principal()
    repo.limits[p.tenant.tenant_id] = 1
    manager.ensure(p, uuid4())
    with pytest.raises(DesktopError) as capped:
        manager.ensure(p, uuid4())
    assert capped.value.code == "desktop_cap_reached"
    repo.limits[p.tenant.tenant_id] = None  # no plan limit: only the platform cap applies
    manager.ensure(p, uuid4())
    repo.limits[p.tenant.tenant_id] = 0
    manager.shutdown_tenant(p, "x")
    with pytest.raises(DesktopError):
        manager.ensure(p, uuid4())
