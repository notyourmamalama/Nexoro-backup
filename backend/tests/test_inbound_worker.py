# ruff: noqa: E501
"""The scheduled inbound worker (offline, in-memory stores, a controllable clock): scheduled passes,
bounded batches, concurrent workers, crash recovery by lease, bounded exponential backoff, dead
letters and requeue, tenant isolation, missing model configuration and graceful shutdown. It drives
the SAME ``InboundRouter`` the webhook uses; nothing here routes by itself."""

import threading
from typing import Any
from uuid import uuid4

import pytest

from app.comms.inbound import InboundRouter
from app.comms.models import ChannelKind, EventStatus, NewChannel, NewChannelEvent
from app.comms.worker import InboundWorker
from app.core.security.contracts import PermissionDeniedError, TenantRole
from app.core.security.service_identity import ServiceTarget
from app.worker import Worker
from tests.inbound_support import SERVICE_A, SERVICE_B
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_agentmail import Mail
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
INBOX = "bot@agentmail.to"


class Rig:
    def __init__(self, m: Mail, aliases: dict[str, str] | None = None, **limits: Any) -> None:
        self.m = m
        self.connection = m.connect()
        self.agent = m.agent(name="desk")
        m.inbox(INBOX)
        self.channel = m.channels.provision(
            OWNER, self.connection.id, "bot", "Bot", agent_id=self.agent
        )
        self.service = m.service()
        self.router = InboundRouter(
            m.chan_repo, m.agents, m.tasks, ALIASES if aliases is None else aliases, **limits
        )
        self.targets = [ServiceTarget(TENANT_A, SERVICE_A)]
        self.worker = self.make_worker("w1")

    def make_worker(self, name: str, **kw: Any) -> InboundWorker:
        return InboundWorker(
            self.m.directory.identities(self.targets), self.router, worker=name, **kw
        )

    def deliver(self, count: int = 1, start: int = 0) -> list[Any]:
        out = []
        for i in range(start, start + count):
            message = {
                "inbox_id": INBOX,
                "message_id": f"<m{i}@x>",
                "thread_id": f"t{i}",
                "from": "Jane <j@x.co>",
                "to": [INBOX],
                "subject": f"Hello {i}",
                "text": "Please call me",
                "timestamp": "2026-11-17T11:59:00Z",
            }
            headers, body = self.m.delivery(
                self.connection.id, INBOX, event_id=f"evt-{i}", message=message
            )
            out.append(self.m.inbound.ingest(self.service, self.connection.id, headers, body))
        return out

    def tasks(self) -> list[Any]:
        return self.m.tasks.list_tasks(OWNER, limit=200)

    def events(self) -> dict[str, Any]:
        return {
            e.event_id: e
            for e in self.m.chan_repo.list_events(self.service.principal, self.channel.id, 200)
        }

    def advance(self, seconds: float) -> None:
        self.m.clock.advance(seconds=seconds)


@pytest.fixture
def m() -> Mail:
    return Mail()


@pytest.fixture
def r(m: Mail) -> Rig:
    return Rig(m)


# ---------------------------------------------------------------- scheduled passes and batches


def test_a_scheduled_pass_routes_stored_events_without_any_manual_call(r: Rig) -> None:
    r.deliver(3)  # stored, nothing routed yet (the webhook's inline attempt is not made here)
    assert {e.status for e in r.events().values()} == {EventStatus.RECEIVED} and r.tasks() == []
    [sweep] = r.worker.run_pass()
    assert (sweep.tenant_id, sweep.outcome, sweep.count(EventStatus.ROUTED)) == (
        TENANT_A,
        "swept",
        3,
    )
    assert len(r.tasks()) == 3 and {e.status for e in r.events().values()} == {EventStatus.ROUTED}
    assert r.worker.run_pass()[0].results == []  # idempotent: nothing left to do


def test_batches_are_bounded_and_drain_the_backlog_over_passes(m: Mail) -> None:
    r = Rig(m)
    r.worker = r.make_worker("w1", batch=2)
    r.deliver(5)
    sizes = [len(r.worker.run_pass()[0].results) for _ in range(4)]
    assert sizes == [2, 2, 1, 0] and len(r.tasks()) == 5
    with pytest.raises(ValueError):
        r.make_worker("w", batch=0)


# ---------------------------------------------------------------- concurrency and crash recovery


def test_concurrent_workers_never_process_the_same_event(m: Mail) -> None:
    r = Rig(m)
    r.deliver(12)
    workers = [r.make_worker(f"w{i}", batch=3) for i in range(4)]
    barrier = threading.Barrier(len(workers))
    handled: list[Any] = []

    def loop(w: InboundWorker) -> None:
        barrier.wait()
        for _ in range(6):
            handled.extend(w.run_pass()[0].results)

    threads = [threading.Thread(target=loop, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(r.tasks()) == 12 and len(handled) == 12  # each event handled exactly once
    assert len({t.id for t in r.tasks()}) == 12 and {e.status for e in r.events().values()} == {
        EventStatus.ROUTED
    }


def test_a_crashed_workers_events_return_to_the_pool_when_its_lease_lapses(m: Mail) -> None:
    r = Rig(m)
    r.deliver(2)
    stolen = m.chan_repo.claim_pending(
        r.service.principal, "crashed", 10, 60
    )  # leased, then the worker dies
    assert len(stolen) == 2
    assert r.worker.run_pass()[0].results == [] and r.tasks() == []  # a live lease is respected
    r.advance(59)
    assert r.worker.run_pass()[0].results == []
    r.advance(2)  # the lease lapsed
    assert [x.status for x in r.worker.run_pass()[0].results] == [EventStatus.ROUTED] * 2
    assert len(r.tasks()) == 2


def test_a_crash_between_creating_the_task_and_recording_it_never_duplicates(m: Mail) -> None:
    r = Rig(m)
    [stored] = r.deliver()
    real = m.chan_repo.mark_event
    state = {"crash": True}

    def dying(*args: Any, **kwargs: Any) -> Any:
        if state["crash"]:
            state["crash"] = False
            raise RuntimeError("the worker died here")  # after the task exists, before the link
        return real(*args, **kwargs)

    m.chan_repo.mark_event = dying  # type: ignore[method-assign]
    sweep = r.worker.run_pass()[0]
    assert (
        sweep.outcome == "error" and len(r.tasks()) == 1
    )  # the tenant rests; the lease still holds the event
    assert r.events()["evt-0"].status is EventStatus.RECEIVED  # the link was never written
    r.advance(
        121
    )  # lease and rest both lapse (the worker's rest is wall-clock; use a fresh worker)
    again = r.make_worker("w2").run_pass()[0]
    assert [x.status for x in again.results] == [EventStatus.ROUTED] and len(
        r.tasks()
    ) == 1  # same task, replayed
    assert r.events()["evt-0"].task_id == r.tasks()[0].id and stored.event_id is not None


# ---------------------------------------------------------------- backoff, dead letters, missing model


def test_missing_model_configuration_retries_with_doubling_backoff_and_recovers(m: Mail) -> None:
    r = Rig(m, aliases={})  # nothing configured
    r.deliver()
    expected = [30, 60, 120, 240]
    for attempt, delay in enumerate(expected, start=1):
        sweep = r.worker.run_pass()[0]
        assert [(x.status, x.reason) for x in sweep.results] == [
            (EventStatus.FAILED, "model_unconfigured")
        ]
        event = r.events()["evt-0"]
        assert event.attempts == attempt and event.claimed_by is None
        assert (event.next_attempt_at - m.clock.now()).total_seconds() == delay
        r.advance(delay - 1)
        assert r.worker.run_pass()[0].results == []  # not due yet: no busy retry
        r.advance(1)
    assert r.tasks() == [] and m.channels.inbound_summary(OWNER) == {
        "failed": 1
    }  # visible, never dropped
    r.router._aliases = ALIASES  # the model gets configured (a temporary outage ends)
    assert [x.status for x in r.worker.run_pass()[0].results] == [EventStatus.ROUTED] and len(
        r.tasks()
    ) == 1


def test_the_backoff_is_bounded_by_its_cap(r: Rig) -> None:
    router = InboundRouter(
        r.m.chan_repo, r.m.agents, r.m.tasks, {}, backoff_base=30, backoff_cap=300
    )
    assert [router.retry_delay(n) for n in range(6)] == [30, 60, 120, 240, 300, 300]
    for bad in ({"max_attempts": 0}, {"backoff_base": 0}, {"backoff_base": 60, "backoff_cap": 30}):
        with pytest.raises(ValueError):
            InboundRouter(r.m.chan_repo, r.m.agents, r.m.tasks, {}, **bad)


def test_events_end_dead_after_the_limit_are_visible_and_an_owner_can_requeue(m: Mail) -> None:
    r = Rig(m, aliases={}, max_attempts=3)
    [stored] = r.deliver()
    for _ in range(3):
        r.worker.run_pass()
        r.advance(3600)
    event = r.events()["evt-0"]
    assert (event.status, event.attempts, event.next_attempt_at) == (EventStatus.DEAD, 3, None)
    r.advance(86_400)
    assert r.worker.run_pass()[0].results == []  # dead is final: never retried indefinitely
    assert m.channels.inbound_summary(MEMBER) == {"dead": 1}
    assert [e.event_id for e in m.channels.inbound_events(MEMBER, EventStatus.DEAD)] == ["evt-0"]
    with pytest.raises(PermissionDeniedError):
        m.channels.inbound_summary(VIEWER)
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.channels.requeue_event(who, stored.event_id)
    revived = m.channels.requeue_event(OWNER, stored.event_id)
    assert (revived.status, revived.attempts) == (EventStatus.FAILED, 0)
    r.router._aliases = ALIASES
    assert [x.status for x in r.worker.run_pass()[0].results] == [EventStatus.ROUTED]
    from app.skills.errors import ConflictError

    with pytest.raises(ConflictError):  # only a dead event can be requeued
        m.channels.requeue_event(OWNER, stored.event_id)
    with pytest.raises(ConflictError):
        m.channels.requeue_event(OWNER_B, stored.event_id)  # and never across tenants


def test_unroutable_events_are_final_not_retried(m: Mail) -> None:
    r = Rig(m)
    m.agents.update(
        OWNER,
        r.agent,
        __import__("app.agents.models", fromlist=["AgentUpdate"]).AgentUpdate(enabled=False),
    )
    r.deliver()
    assert [(x.status, x.reason) for x in r.worker.run_pass()[0].results] == [
        (EventStatus.SKIPPED, "agent_unavailable")
    ]
    r.advance(10_000)
    assert r.worker.run_pass()[0].results == [] and r.tasks() == []


# ---------------------------------------------------------------- tenant isolation


def test_a_sweep_touches_only_its_own_tenants_events_and_identities_are_rechecked(m: Mail) -> None:
    r = Rig(m)
    r.deliver(2)
    b_service = m.service(TENANT_B)
    b_connection = m.repo.insert_connection if False else None  # noqa: F841 - B needs no real connection to hold an event
    from app.connectors.models import AuthType
    from app.connectors.repository import NewConnection

    sealed = m.cipher.seal(
        b'{"access_token": "k"}', purpose="connection", tenant_id=TENANT_B, record_id="x"
    )
    b_conn = uuid4()
    m.repo.insert_connection(
        OWNER_B,
        NewConnection(b_conn, "agentmail", "b", AuthType.API_KEY, ["agentmail.mailbox"]),
        sealed,
    )
    b_channel = m.chan_repo.insert_channel(
        OWNER_B,
        NewChannel(
            uuid4(),
            b_conn,
            ChannelKind.EMAIL,
            "agentmail",
            "b@agentmail.to",
            "b@agentmail.to",
            True,
        ),
    )
    b_event, _ = m.chan_repo.insert_event(
        b_service.principal,
        NewChannelEvent(
            uuid4(), b_channel.id, "b-1", "<b>", "t", "x@y.co", "s", "t", m.clock.now()
        ),
    )
    r.targets = [ServiceTarget(TENANT_A, SERVICE_A), ServiceTarget(TENANT_B, SERVICE_B)]
    worker = r.make_worker("w1")
    sweeps = {s.tenant_id: s for s in worker.run_pass()}
    assert sweeps[TENANT_A].count(EventStatus.ROUTED) == 2
    assert (
        sweeps[TENANT_B].outcome == "swept" and sweeps[TENANT_B].count(EventStatus.SKIPPED) == 1
    )  # B had no agent: its own event, its own outcome
    assert (
        all(t.tenant_id == TENANT_A for t in r.tasks())
        and m.tasks.list_tasks(OWNER_B, limit=10) == []
    )
    stored_b = m.chan_repo.get_event(b_service.principal, b_event.id)
    assert (
        stored_b is not None and stored_b.status is EventStatus.SKIPPED and stored_b.task_id is None
    )
    # the identity is re-verified every pass: a changed role or a revoked membership stops that tenant
    m.directory.memberships.add(SERVICE_B, TENANT_B, TenantRole.MEMBER)
    revoked = {s.tenant_id: s for s in worker.run_pass()}
    assert revoked[TENANT_B].outcome in ("skipped", "resting")


def test_one_tenants_failure_does_not_stop_the_others(m: Mail) -> None:
    r = Rig(m)
    r.deliver(1)
    m.service(TENANT_B)
    r.targets = [ServiceTarget(TENANT_B, SERVICE_B), ServiceTarget(TENANT_A, SERVICE_A)]
    real = r.router.sweep

    def flaky(service: Any, *args: Any, **kwargs: Any) -> Any:
        if service.tenant_id == TENANT_B:
            raise RuntimeError("boom")
        return real(service, *args, **kwargs)

    r.router.sweep = flaky  # type: ignore[method-assign]
    sweeps = {s.tenant_id: s for s in r.make_worker("w1").run_pass()}
    assert sweeps[TENANT_B].outcome == "error" and sweeps[TENANT_A].count(EventStatus.ROUTED) == 1


# ---------------------------------------------------------------- graceful shutdown


def test_a_stop_request_finishes_cleanly_and_releases_unprocessed_leases(r: Rig) -> None:
    r.deliver(4)
    calls = {"n": 0}

    def stop_after_first() -> bool:
        calls["n"] += 1
        return calls["n"] > 2  # the first event goes through, then a stop arrives

    sweeps = r.worker.run_pass(stop_after_first)
    handled = sum(len(s.results) for s in sweeps)
    assert 1 <= handled < 4 and len(r.tasks()) == handled
    pending = [e for e in r.events().values() if e.status is EventStatus.RECEIVED]
    assert len(pending) == 4 - handled and all(
        e.claimed_by is None and e.claim_expires_at is None for e in pending
    )  # nothing stuck
    assert r.worker.run_pass(lambda: True) == []  # a stop before the pass does no work
    r.worker.run_pass()  # the next process picks up exactly the remainder
    assert len(r.tasks()) == 4


def test_the_worker_loop_runs_scheduled_passes_and_stops_on_request(r: Rig) -> None:
    r.deliver(2)

    class NoTasks:
        def run_pass(self, should_stop: Any = None) -> list[Any]:
            return []

    stop = threading.Event()
    loop = Worker(NoTasks(), 0.01, stop, inbound=r.worker)  # type: ignore[arg-type]
    result: list[int] = []
    thread = threading.Thread(target=lambda: result.append(loop.run()))
    thread.start()
    deadline = threading.Event()
    for _ in range(200):
        if len(r.tasks()) == 2:
            break
        deadline.wait(0.02)
    assert len(r.tasks()) == 2  # processed with no manual call
    loop.stop()
    thread.join(timeout=5)
    assert not thread.is_alive() and result == [0]
