# ruff: noqa: E501, F811
"""The unattended dispatcher (offline): one verified tenant identity at a time, then the existing
TaskRunner. Fake directories, in-memory stores, mocked Google; no database, no key, no network."""

import logging
import threading
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

import app.core.env_files as env_files
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantRole,
    UserRecord,
)
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db import composition
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.wiring import (
    DISPATCHER_KEY_ID_VARIABLE,
    DISPATCHER_KEY_VARIABLE,
    KEY_ID_VARIABLE,
    KEY_VARIABLE,
    load_dispatcher_key,
)
from app.execution.dispatcher import (
    TARGETS_VARIABLE,
    Dispatcher,
    StaticTargetSource,
    Target,
    TenantResult,
)
from app.execution.runner import RunReport, TaskRunner
from app.tasks.models import TaskCreate, TaskStatus
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_bootstrap_tool import _no_network, backend_dir  # noqa: F401 - shared fixtures
from tests.test_composition import SECRET_B64, _with_key
from tests.test_connectors import OWNER, OWNER_B
from tests.test_task_runner import GET, HOOKS, SEARCH, Rig

SVC_A = UUID("00000000-0000-4000-8000-0000000005a1")
SVC_B = UUID("00000000-0000-4000-8000-0000000005b2")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class World:
    """Tenants A and B, each with a gmail connection, a granted agent and a service identity."""

    def __init__(self) -> None:
        HOOKS.clear()
        self.rig = Rig()
        e = self.rig.env
        self.clock = Clock()
        self.users, self.members = e.w.users, e.w.memberships
        self.a = (self.rig.connection, self.rig.agent, self.rig.skill)
        conn_b = e.connect(OWNER_B)
        agent_b = e.agent(OWNER_B)
        skill_b = e.skill(agent_b, [SEARCH, GET], who=OWNER_B)
        e.service.grant(OWNER_B, conn_b.id, agent_b)
        self.b = (conn_b, agent_b, skill_b)
        for user, tenant in ((SVC_A, TENANT_A), (SVC_B, TENANT_B)):
            self.users.add(user)
            self.members.add(user, tenant, TenantRole.MEMBER)
        self.runner = self.rig.runner

    def task(self, who: Any, side: tuple[Any, UUID, UUID], n: int = 1) -> list[Any]:
        connection, agent, skill = side
        step = {
            "tool_call": {
                "tool_id": SEARCH,
                "connection_id": str(connection.id),
                "skill_id": str(skill),
                "input": {"query": "q"},
            }
        }
        return [
            self.rig.tasks.create(
                who,
                TaskCreate(
                    title="t",
                    agent_id=agent,
                    tool_scope=[SEARCH],
                    steps=[{"title": "s", "input": step}],
                ),
            )
            for _ in range(n)
        ]

    def dispatcher(self, targets: list[Target], worker: str = "d1", **kw: Any) -> Dispatcher:
        return Dispatcher(
            StaticTargetSource(targets),
            self.users,
            self.members,
            self.runner,
            worker=worker,
            clock=self.clock,
            **kw,
        )

    def status(self, who: Any, task: Any) -> TaskStatus:
        return self.rig.tasks.get(who, task.id).status


BOTH = [Target(TENANT_A, SVC_A), Target(TENANT_B, SVC_B)]


@pytest.fixture
def w() -> World:
    return World()


def by_tenant(results: list[TenantResult]) -> dict[UUID, TenantResult]:
    return {r.tenant_id: r for r in results}


# ---------------------------------------------------------------------------- isolation


def test_each_tenant_runs_only_under_its_own_identity_and_its_own_connection(w: World) -> None:
    [ta] = w.task(OWNER, w.a)
    [tb] = w.task(OWNER_B, w.b)
    results = by_tenant(w.dispatcher(BOTH).run_pass())
    assert results[TENANT_A].outcome == results[TENANT_B].outcome == "ran"
    assert w.status(OWNER, ta) is w.status(OWNER_B, tb) is TaskStatus.COMPLETED
    executions = w.rig.env.repo._executions
    assert {(e.tenant_id, e.created_by, e.connection_id) for e in executions} == {
        (TENANT_A, SVC_A, w.a[0].id),
        (TENANT_B, SVC_B, w.b[0].id),
    }
    run_events = [
        (e.tenant_id, e.actor_id)
        for t, who in ((ta, OWNER), (tb, OWNER_B))
        for e in w.rig.tasks.events(who, t.id)
        if e.type.value not in {"task.created", "task.assigned", "task.queued"}  # made by people
    ]
    assert set(run_events) == {
        (TENANT_A, SVC_A),
        (TENANT_B, SVC_B),
    }  # execution: service identities only


def test_a_tenant_is_dispatched_only_while_it_is_listed(w: World) -> None:
    [ta] = w.task(OWNER, w.a)
    [tb] = w.task(OWNER_B, w.b)
    results = w.dispatcher([Target(TENANT_B, SVC_B)]).run_pass()  # A never opted in
    assert [r.tenant_id for r in results] == [TENANT_B]
    assert (
        w.status(OWNER, ta) is TaskStatus.QUEUED and w.status(OWNER_B, tb) is TaskStatus.COMPLETED
    )
    assert w.dispatcher([]).run_pass() == []  # opted out again: nothing runs
    [tb2] = w.task(OWNER_B, w.b)
    w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass()
    assert w.status(OWNER_B, tb2) is TaskStatus.QUEUED  # A's identity never touches B's work


def test_an_identity_of_one_tenant_cannot_be_used_for_another(w: World) -> None:
    w.task(OWNER_B, w.b)
    result = w.dispatcher([Target(TENANT_B, SVC_A)]).run_pass()[0]  # SVC_A has no membership in B
    assert (result.outcome, result.reason) == ("skipped", "membership_inactive")
    assert w.rig.env.repo._executions == []


def test_one_identity_for_two_tenants_or_a_tenant_listed_twice_is_refused_as_ambiguous(
    w: World,
) -> None:
    w.members.add(SVC_A, TENANT_B, TenantRole.MEMBER)  # a cross-tenant service identity
    w.task(OWNER, w.a)
    w.task(OWNER_B, w.b)
    shared = w.dispatcher([Target(TENANT_A, SVC_A), Target(TENANT_B, SVC_A)]).run_pass()
    assert [(r.outcome, r.reason) for r in shared] == [("skipped", "ambiguous_target")] * 2
    twice = w.dispatcher([Target(TENANT_A, SVC_A), Target(TENANT_A, SVC_B)]).run_pass()
    assert {r.reason for r in twice} == {"ambiguous_target"}
    assert w.rig.env.repo._executions == []


# ---------------------------------------------------------------------------- identity state


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("user_inactive", "identity_inactive"),
        ("membership_revoked", "membership_inactive"),
        ("tenant_suspended", "membership_inactive"),
        ("platform_admin", "identity_is_admin"),
        ("owner_role", "role_not_member"),
        ("viewer_role", "role_not_member"),
    ],
)
def test_an_identity_that_is_not_an_active_plain_member_runs_nothing(
    w: World, change: str, reason: str
) -> None:
    [ta] = w.task(OWNER, w.a)
    if change == "user_inactive":
        w.users.add(SVC_A, active=False)
    elif change == "membership_revoked":
        w.members.add(SVC_A, TENANT_A, TenantRole.MEMBER, active=False)
    elif change == "tenant_suspended":
        w.members.suspended_tenants.add(TENANT_A)
    elif change == "platform_admin":
        w.users.add(SVC_A, admin=True)
    else:
        w.members.add(
            SVC_A, TENANT_A, TenantRole.OWNER if change == "owner_role" else TenantRole.VIEWER
        )
    result = w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass()[0]
    assert (result.outcome, result.reason) == ("skipped", reason)
    assert w.status(OWNER, ta) is TaskStatus.QUEUED and w.rig.env.gmail_calls() == []


def test_revoking_the_membership_stops_the_next_pass_and_reinstating_resumes_it(w: World) -> None:
    [first] = w.task(OWNER, w.a)
    d = w.dispatcher([Target(TENANT_A, SVC_A)])
    assert d.run_pass()[0].outcome == "ran"
    w.members.add(SVC_A, TENANT_A, TenantRole.MEMBER, active=False)  # the off switch
    [second] = w.task(OWNER, w.a)
    w.clock.now += 400  # past any backoff
    assert (
        d.run_pass()[0].reason == "membership_inactive"
        and w.status(OWNER, second) is TaskStatus.QUEUED
    )
    w.members.add(SVC_A, TENANT_A, TenantRole.MEMBER)
    w.clock.now += 400
    assert d.run_pass()[0].outcome == "ran" and w.status(OWNER, second) is TaskStatus.COMPLETED
    assert w.status(OWNER, first) is TaskStatus.COMPLETED


# ---------------------------------------------------------------------------- failures


class Flaky(TaskRunner):
    def __init__(self, inner: TaskRunner, fail: dict[UUID, Exception]) -> None:
        self._inner, self._fail = inner, fail

    def run_once(self, principal: Any, worker: str, lease_seconds: int | None = None) -> RunReport:
        error = self._fail.get(principal.tenant.tenant_id)
        if error is not None:
            raise error
        return self._inner.run_once(principal, worker, lease_seconds)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            InfrastructureUnavailableError(InfrastructureReason.PRINCIPAL_REJECTED),
            "principal_context_rejected",
        ),
        (InfrastructureUnavailableError(InfrastructureReason.DATABASE), "database_unavailable"),
        (PermissionDeniedError(), "forbidden"),
        (RuntimeError("boom SECRET-DETAIL"), "error"),
    ],
)
def test_one_tenants_failure_rests_that_tenant_only_and_never_stops_the_pass(
    w: World, error: Exception, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    [tb] = w.task(OWNER_B, w.b)
    d = Dispatcher(
        StaticTargetSource(BOTH),
        w.users,
        w.members,
        Flaky(w.runner, {TENANT_A: error}),
        worker="d1",
        clock=w.clock,
    )
    results = by_tenant(d.run_pass())
    assert (results[TENANT_A].outcome, results[TENANT_A].reason) == ("backoff", reason)
    assert results[TENANT_B].outcome == "ran" and w.status(OWNER_B, tb) is TaskStatus.COMPLETED
    assert "SECRET-DETAIL" not in caplog.text and "SECRET-DETAIL" not in repr(results)
    assert by_tenant(d.run_pass())[TENANT_A].reason == "resting"  # not hammered
    w.clock.now += 301
    assert by_tenant(d.run_pass())[TENANT_A].reason == reason  # tried again after the backoff


def test_a_per_pass_limit_bounds_the_work_one_tenant_gets(w: World) -> None:
    tasks = w.task(OWNER, w.a, 5)
    result = w.dispatcher([Target(TENANT_A, SVC_A)], max_runs_per_tenant=2).run_pass()[0]
    assert len(result.reports) == 2
    assert sorted(w.status(OWNER, t).value for t in tasks) == ["completed"] * 2 + ["queued"] * 3
    with pytest.raises(ValueError):
        w.dispatcher([], max_runs_per_tenant=0)


def test_a_failed_task_is_a_normal_result_not_a_dispatcher_failure(w: World) -> None:
    w.rig.env.google.responses["https://gmail.googleapis.com/gmail/v1/users/me/messages"] = (
        __import__("httpx").Response(403)
    )
    [t] = w.task(OWNER, w.a)
    result = w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass()[0]
    assert result.outcome == "ran" and result.reports[0].error_code == "forbidden"
    assert w.status(OWNER, t) is TaskStatus.FAILED


# ---------------------------------------------------------------------------- concurrency and fencing


def test_two_dispatchers_at_once_run_every_task_exactly_once(w: World) -> None:
    tasks = w.task(OWNER, w.a, 12)
    barrier = threading.Barrier(2)
    done: list[list[TenantResult]] = []

    def go(name: str) -> None:
        d = w.dispatcher([Target(TENANT_A, SVC_A)], worker=name, max_runs_per_tenant=20)
        barrier.wait()
        done.append(d.run_pass())

    threads = [threading.Thread(target=go, args=(n,)) for n in ("d1", "d2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(w.status(OWNER, t) is TaskStatus.COMPLETED for t in tasks)
    assert all(w.rig.tasks.get(OWNER, t.id).attempts == 1 for t in tasks)  # never run twice
    ran = sum(len(r.reports) for results in done for r in results)
    assert ran == 12
    assert len(w.rig.env.repo._executions) == 12


def test_a_dispatcher_whose_claim_lapsed_writes_nothing_and_the_other_one_finishes(
    w: World,
) -> None:
    [t] = w.task(OWNER, w.a)
    d2 = w.dispatcher([Target(TENANT_A, SVC_A)], worker="d2")
    took_over: list[list[TenantResult]] = []

    def lapse() -> None:
        HOOKS.clear()
        w.rig.env.clock.advance(seconds=61)  # d1 went quiet past its lease
        took_over.append(d2.run_pass())

    HOOKS.append(lapse)
    first = w.dispatcher([Target(TENANT_A, SVC_A)], worker="d1").run_pass()[0]
    assert [r.outcome for r in first.reports] == ["lost_claim"]
    assert [r.outcome for r in took_over[0][0].reports] == ["completed"]
    final = w.rig.tasks.get(OWNER, t.id)
    assert (final.status, final.attempts) == (TaskStatus.COMPLETED, 2)
    kinds = [e.type.value for e in w.rig.tasks.events(OWNER, t.id)]
    assert kinds.count("task.completed") == 1  # only the current claim wrote the result


# ---------------------------------------------------------------------------- targets and the key


def test_the_static_allow_list_is_strict_and_never_echoes_a_bad_value() -> None:
    a, b = uuid4(), uuid4()
    ok = StaticTargetSource.from_environ({TARGETS_VARIABLE: f"{a}:{b}, {b}:{a}"})
    assert [(t.tenant_id, t.service_user_id) for t in ok.targets()] == [(a, b), (b, a)]
    assert StaticTargetSource.from_environ({}).targets() == ()
    for bad in ("not-a-uuid", f"{a}", f"{a}:{b}:x", f"{a}:nope"):
        with pytest.raises(DatabaseConfigError) as raised:
            StaticTargetSource.from_environ({TARGETS_VARIABLE: bad})
        assert bad not in str(raised.value) or bad == ""


def test_the_dispatcher_key_is_its_own_and_loading_never_names_a_value() -> None:
    env = {DISPATCHER_KEY_ID_VARIABLE: "d-1", DISPATCHER_KEY_VARIABLE: SECRET_B64}
    key = load_dispatcher_key(env, "api-1")
    assert key is not None and key.kid == "d-1" and SECRET_B64 not in repr(key)
    assert load_dispatcher_key({}, "api-1") is None
    with pytest.raises(DatabaseConfigError, match="must differ"):
        load_dispatcher_key(env, "d-1")  # the API's key id may not be reused
    for bad in ({DISPATCHER_KEY_ID_VARIABLE: "d-1"}, {**env, DISPATCHER_KEY_VARIABLE: "AAAA"}):
        with pytest.raises(DatabaseConfigError) as raised:
            load_dispatcher_key(bad)
        assert SECRET_B64 not in str(raised.value)


def test_the_test_dispatcher_composition_refuses_before_building_anything(
    backend_dir: Path,
) -> None:
    with pytest.raises(DatabaseConfigError, match=DISPATCHER_KEY_VARIABLE):
        composition.build_test_dispatcher(backend_dir)  # no dispatcher key: no dispatcher
    _with_key(
        backend_dir,
        f"{KEY_ID_VARIABLE}=same",
        f"{DISPATCHER_KEY_ID_VARIABLE}=same",
        f"{DISPATCHER_KEY_VARIABLE}={SECRET_B64}",
    )
    with pytest.raises(DatabaseConfigError, match="must differ"):
        composition.build_test_dispatcher(backend_dir)
    env_files_path = env_files.env_file_path("test", backend_dir)
    env_files_path.write_text(
        env_files_path.read_text("utf-8") + f"\n{TARGETS_VARIABLE}=broken\n", "utf-8"
    )
    with pytest.raises(DatabaseConfigError):
        composition.build_test_dispatcher(backend_dir)


def test_the_test_dispatcher_builds_without_connecting_and_never_reads_the_api_secret(
    backend_dir: Path,
) -> None:
    tenant, user = uuid4(), uuid4()
    _with_key(
        backend_dir,
        f"{KEY_ID_VARIABLE}=api-1",
        f"{DISPATCHER_KEY_ID_VARIABLE}=disp-1",
        f"{DISPATCHER_KEY_VARIABLE}={SECRET_B64}",
        f"{TARGETS_VARIABLE}={tenant}:{user}",
    )
    seen: list[tuple[str, ...]] = []
    real = env_files.read_env_file

    def spy(kind: str, bdir: Path, keys: tuple[str, ...]) -> dict[str, str]:
        seen.append(tuple(keys))
        return real(kind, bdir, keys)  # type: ignore[arg-type]

    from unittest.mock import patch

    with patch("app.db.composition.read_env_file", spy):
        dispatcher = composition.build_test_dispatcher(backend_dir, worker="d-test")
    assert isinstance(dispatcher, Dispatcher)
    assert KEY_VARIABLE not in {
        name for names in seen for name in names
    }  # the API secret stays out
    assert "api-1" not in repr(dispatcher) and SECRET_B64 not in repr(dispatcher)
    with pytest.raises(TestIsolationError):  # and the Part C guard still comes first
        env_files.env_file_path("test", backend_dir).unlink()
        composition.build_test_dispatcher(backend_dir)


def test_the_user_record_type_is_what_the_dispatcher_expects() -> None:
    assert UserRecord(user_id=SVC_A, is_active=True, is_platform_admin=False).is_active
