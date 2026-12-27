# ruff: noqa: E501, S603
"""Stage 3 worker reliability on a REAL local PostgreSQL 17, with REAL OS worker processes.

A scripted provider that answers slowly stands in for a slow model; nothing leaves the machine.
Heartbeat, ownership fencing, atomic reclaim, SIGTERM drain, a killed worker and a database outage."""

import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.execution.lease import LeaseHeartbeat
from app.tasks.models import TaskCreate, TaskStatus
from tests.pg_support import (
    APP_PASSWORD,
    Cluster,
    Member,
    principal_of,
    provisioned_cluster,
    rows,
    scalar,
    wait_until,
)
from tests.test_pg_integration import Stack, _binaries, _worker_env, lapse, threads

pytestmark = pytest.mark.pgreal
BACKEND = Path(__file__).resolve().parents[1]
STEP = {"model": {"model": "nano", "prompt": "p", "max_tokens": 50}}
LEASE, BEAT = "6", "2"  # a short lease so a test sees several lease lengths go by


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    c = provisioned_cluster(_binaries())  # its own cluster: one test stops the server
    try:
        yield c
    finally:
        c.stop()


@pytest.fixture(scope="module")
def stack(cluster: Cluster) -> Iterator[Stack]:
    s = Stack(cluster)
    try:
        yield s
    finally:
        s.engine.dispose()


@dataclass
class Tenant:
    stack: Stack
    service: Member
    owner: Member

    def task(self) -> UUID:
        s = self.stack
        agent = (
            AgentService(s.agents)
            .create(
                principal_of(self.owner),
                AgentCreate(name="a", instructions="You work.", tier="nano"),
            )
            .id
        )
        body = TaskCreate(title="t", agent_id=agent, steps=[{"title": "s", "input": STEP}])
        return s.tasks.create(principal_of(self.owner), body).id


@pytest.fixture
def tenant(stack: Stack) -> Tenant:
    service = stack.member(role="member")  # the worker's service identity
    return Tenant(stack, service, stack.member(service.tenant))


def state(cluster: Cluster, task: UUID) -> tuple[Any, ...]:
    return rows(
        cluster, "SELECT status, attempts, claimed_by FROM nexoro.tasks WHERE id = %s", [task]
    )[0]


class Proc:
    def __init__(self, process: subprocess.Popen[bytes], log: Path) -> None:
        self.process, self.log = process, log

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def terminate(self) -> None:
        """The platform's graceful stop: Ctrl+Break to the process group on Windows, SIGTERM elsewhere."""
        self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)

    def wait(self, seconds: float) -> int:
        try:
            return self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            pytest.fail(f"the worker did not exit in {seconds}s\n{self.text()[-1500:]}")


@pytest.fixture
def launch(cluster: Cluster, tmp_path: Path) -> Iterator[Any]:
    started: list[Proc] = []

    def start(who: Tenant | list[Tenant], name: str, model_seconds: float, *flags: str) -> Proc:
        served = who if isinstance(who, list) else [who]  # one worker may serve several clients
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
        }
        env.update(
            _worker_env(cluster, [t.service for t in served], [t.service for t in served], {})
        )
        env.update(
            PYTHONPATH=str(BACKEND), NEXORO_DISABLE_DOTENV="1", IT_WORKER_NAME=name,
            IT_MODEL_SECONDS=str(model_seconds), IT_PG_PORT=str(cluster.port),
            IT_PG_PASSWORD=APP_PASSWORD,
            IT_PG_DATABASE=cluster.dbname, NEXORO_WORKER_POLL_SECONDS="0.2",
            NEXORO_TASK_LEASE_SECONDS=LEASE, NEXORO_TASK_HEARTBEAT_SECONDS=BEAT,
        )  # fmt: skip
        log = tmp_path / f"{name}.log"
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.worker_launcher", *flags],
            cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=log.open("wb"), stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )  # fmt: skip
        started.append(Proc(process, log))
        return started[-1]

    yield start
    for p in started:  # whatever a test did, never leave a worker behind
        if p.process.poll() is None:
            p.process.kill()
        p.process.wait(30)


def running(cluster: Cluster, task: UUID) -> bool:
    return bool(state(cluster, task)[0] == "running")


# ---------------------------------------------------------------------------- real worker processes


def test_a_model_call_longer_than_the_lease_keeps_its_claim_and_runs_exactly_once(
    cluster: Cluster, tenant: Tenant, launch: Any
) -> None:
    a = launch(tenant, "w-a", 12)  # twice the 6 s lease
    b = launch(tenant, "w-b", 12)  # one of the two looks for work the whole time
    for p in (a, b):  # both up before there is work; a stop during start-up is not a clean exit
        assert wait_until(lambda p=p: "worker started" in p.text(), 60, 0.1), p.text()[-1500:]
    task = tenant.task()
    assert wait_until(lambda: running(cluster, task), 60, 0.1), a.text()[-1500:]
    time.sleep(8)  # past the ORIGINAL lease
    assert state(cluster, task)[:2] == ("running", 1)
    assert (
        scalar(cluster, "SELECT claim_expires_at > now() FROM nexoro.tasks WHERE id = %s", [task])
        is True
    )
    assert wait_until(lambda: state(cluster, task)[0] == "completed", 60, 0.2), a.text()[-1500:]
    assert state(cluster, task) == ("completed", 1, None)  # one claim, never two
    for p in (a, b):
        p.terminate()
        assert p.wait(30) == 0


def test_a_sigterm_during_active_work_drains_it_with_the_heartbeat_running(
    cluster: Cluster, tenant: Tenant, launch: Any
) -> None:
    task = tenant.task()
    w = launch(tenant, "w-drain", 10)  # the drain outlasts one lease: only the heartbeat keeps it
    assert wait_until(lambda: running(cluster, task), 60, 0.1), w.text()[-1500:]
    w.terminate()
    assert w.wait(60) == 0
    assert state(cluster, task) == ("completed", 1, None)
    assert "worker stopped" in w.text()


def test_a_killed_worker_is_recovered_by_lease_expiry_and_another_worker_finishes(
    cluster: Cluster, tenant: Tenant, launch: Any
) -> None:
    task = tenant.task()
    dead = launch(tenant, "w-dead", 60)
    assert wait_until(lambda: running(cluster, task), 60, 0.1), dead.text()[-1500:]
    dead.process.kill()  # no SIGTERM, no cleanup: the claim just stops being renewed
    dead.process.wait(30)
    assert state(cluster, task)[:2] == ("running", 1)  # nobody has noticed yet
    rescuer = launch(tenant, "w-rescue", 0.2)
    assert wait_until(lambda: state(cluster, task)[0] == "completed", 60, 0.2), rescuer.text()[
        -1500:
    ]
    assert state(cluster, task) == ("completed", 2, None)  # reclaimed once, finished once
    rescuer.terminate()
    assert rescuer.wait(30) == 0


# ---------------------------------------------------------------------------- ownership fencing


def claimed(stack: Stack, who: Member, task: UUID, worker: str, lease: int = 60) -> Any:
    got = stack.claim(who, worker, lease)
    assert got is not None and got.id == task
    return got


def test_a_stale_worker_can_neither_heartbeat_nor_finish_once_another_worker_owns_the_task(
    stack: Stack, tenant: Tenant
) -> None:
    task = tenant.task()
    me = principal_of(tenant.service)
    first = claimed(stack, tenant.service, task, "w1")
    repo = stack.tasks_repo
    assert repo.renew_lease(me, task, attempt=1, worker="w1", lease_seconds=60) is True
    lapse(stack, tenant.service, first)
    assert (
        repo.renew_lease(me, task, attempt=1, worker="w1", lease_seconds=60) is False
    )  # never revived
    second = claimed(stack, tenant.service, task, "w2")  # sweeps w1's claim and takes over
    assert second.attempts == 2
    assert (
        repo.renew_lease(me, task, attempt=1, worker="w1", lease_seconds=60) is False
    )  # stale generation
    assert (
        repo.renew_lease(me, task, attempt=2, worker="w1", lease_seconds=60) is False
    )  # not the holder
    stale_end: dict[str, Any] = dict(
        attempt=1,
        worker="w1",
        output={"by": "w1"},
        error_code=None,
        error_message=None,
        retry_in=None,
    )
    assert (
        repo.finish(me, task, new=TaskStatus.COMPLETED, **stale_end) is None
    )  # the late result is refused
    assert repo.renew_lease(me, task, attempt=2, worker="w2", lease_seconds=60) is True
    fresh: dict[str, Any] = dict(stale_end, attempt=2, worker="w2", output={"by": "w2"})
    done = repo.finish(me, task, new=TaskStatus.COMPLETED, **fresh)
    assert done is not None and done.output == {"by": "w2"}
    assert (
        repo.renew_lease(me, task, attempt=2, worker="w2", lease_seconds=60) is False
    )  # finished tasks hold no lease


def test_concurrent_workers_reclaiming_an_expired_task_produce_exactly_one_owner(
    stack: Stack, tenant: Tenant
) -> None:
    task = tenant.task()
    first = claimed(stack, tenant.service, task, "w0")
    lapse(stack, tenant.service, first)
    results = threads(8, lambda i: stack.claim(tenant.service, f"racer-{i}"))
    assert not [r for r in results if isinstance(r, BaseException)]
    winners = [r for r in results if r is not None]
    assert (
        len(winners) == 1 and winners[0].attempts == 2
    )  # FOR UPDATE SKIP LOCKED: one lease, one holder
    status, attempts, holder = state(stack.cluster, task)
    assert (status, attempts, holder) == ("running", 2, winners[0].claimed_by)


# ---------------------------------------------------------------------------- the database goes away


def pump(stack: Stack, who: Member, task: UUID, worker: str, attempt: int, lease: int) -> Any:
    me = principal_of(who)
    return lambda: stack.tasks.renew_lease(
        me, task, attempt=attempt, worker=worker, lease_seconds=lease
    )


def test_a_short_database_outage_is_survived_and_a_long_one_loses_the_claim(
    cluster: Cluster, stack: Stack, tenant: Tenant
) -> None:
    task = tenant.task()
    claimed(stack, tenant.service, task, "w1")  # lease 60 from the claim
    renew = pump(stack, tenant.service, task, "w1", 1, 60)
    with LeaseHeartbeat(renew, lease_seconds=30, interval=0.5) as beat:
        cluster.stop_server()
        time.sleep(1.5)  # far shorter than the lease (stop and start add seconds on a busy machine)
        cluster.start_server()
        assert wait_until(lambda: scalar(cluster, "SELECT 1") == 1, 30)
        time.sleep(1.5)  # it renews again once the database is back
        assert not beat.lost
        beat.require()
    # now an outage longer than the lease the worker believes it holds
    other = tenant.task()
    claimed(stack, tenant.service, other, "w2", 3)
    renew = pump(stack, tenant.service, other, "w2", 1, 3)
    with LeaseHeartbeat(renew, lease_seconds=3, interval=0.5) as beat:
        cluster.stop_server()
        time.sleep(4.5)
        assert beat.lost  # it must assume another worker may already hold the task
        cluster.start_server()
        assert wait_until(lambda: scalar(cluster, "SELECT 1") == 1, 30)
    assert renew() is False  # and the database agrees: that 3 second lease is long gone


# ---------------------------------------------------------------------------- many clients, several workers (S8-T08)

CLIENTS, TASKS_EACH, WORKERS = 6, 5, 3


def test_several_workers_run_every_task_of_many_clients_exactly_once_and_never_mix_clients(
    cluster: Cluster, stack: Stack, launch: Any
) -> None:
    clients = []
    for _ in range(CLIENTS):
        service = stack.member(role="member")
        clients.append(Tenant(stack, service, stack.member(service.tenant)))
    wanted = {c.service.tenant: [c.task() for _ in range(TASKS_EACH)] for c in clients}
    everything = [task for tasks in wanted.values() for task in tasks]
    started = time.monotonic()
    procs = [launch(clients, f"pool-{i}", 0.3) for i in range(WORKERS)]

    def finished() -> bool:
        done = scalar(
            cluster,
            "SELECT count(*) FROM nexoro.tasks WHERE id = ANY(%s) AND status = 'completed'",
            [everything],
        )
        return bool(done == len(everything))

    assert wait_until(finished, 120, 0.25), [p.text()[-600:] for p in procs]
    elapsed = time.monotonic() - started
    print(f"POOL {len(everything)} tasks, {CLIENTS} clients, {WORKERS} workers: {elapsed:.1f}s")

    # every task completed once: one attempt, no leftover claim
    tasks = rows(
        cluster,
        "SELECT status, attempts, claimed_by, tenant_id FROM nexoro.tasks WHERE id = ANY(%s)",
        [everything],
    )
    assert {(s, a, c) for s, a, c, _ in tasks} == {("completed", 1, None)}
    # one model call per task: every task has the same usage rows, each category once (a second run would double them)
    per_task = rows(
        cluster,
        "SELECT task_id, category, count(*) FROM nexoro.usage_records WHERE task_id = ANY(%s) GROUP BY task_id, category",
        [everything],
    )
    assert {n for _, _, n in per_task} == {1}
    assert {t for t, _, _ in per_task} == set(everything)  # none missing
    assert len({frozenset(c for t, c, _ in per_task if t == task) for task in everything}) == 1
    # each task's usage names the task's own tenant
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM nexoro.usage_records u JOIN nexoro.tasks t ON t.id = u.task_id "
            "WHERE u.task_id = ANY(%s) AND u.tenant_id <> t.tenant_id",
            [everything],
        )
        == 0
    )
    for proc in procs:
        proc.terminate()
    assert [proc.wait(30) for proc in procs] == [0] * WORKERS
    shares = [sum(int(n) for n in re.findall(r"runs=(\d+)", proc.text())) for proc in procs]
    print("POOL runs per worker:", shares)
    assert sum(shares) == len(everything) and min(shares) > 0  # the work was shared, none run twice
