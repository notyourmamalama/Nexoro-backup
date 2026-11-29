# ruff: noqa: E501, F401, F811
"""The scheduled inbound worker's persistence and concurrency on a REAL PostgreSQL 17 (skipped unless
NEXORO_IT_PG_BIN is set): SKIP LOCKED leasing, lease expiry, persisted backoff, claim rules, tenant
isolation and many concurrent workers converging on exactly one task per event."""

import time
from typing import Any
from uuid import UUID

import pytest

from app.comms.inbound import InboundRouter
from app.comms.models import EventStatus
from app.comms.worker import InboundWorker
from app.core.security.contracts import TenantRole
from app.core.security.service_identity import ServiceIdentities, ServiceTarget
from tests.inbound_support import Directory
from tests.test_pg_inbound import ALIASES, World
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)


def identities_for(w: World) -> ServiceIdentities:
    d = Directory()
    d.service(w.owner.tenant, w.service.user_id, TenantRole.VIEWER)
    return d.identities([ServiceTarget(w.owner.tenant, w.service.user_id)])


def make_worker(
    w: World, name: str, router: InboundRouter | None = None, **kw: Any
) -> InboundWorker:
    return InboundWorker(identities_for(w), router or w.router, worker=name, **kw)


def test_concurrent_claims_take_disjoint_events_and_leases_expire(stack: Stack) -> None:
    w = World(stack)
    ids = {w.event(f"evt-{i}") for i in range(40)}
    taken: list[UUID] = []

    def claim(i: int) -> list[UUID]:
        got: list[UUID] = []
        while True:
            batch = w.repo.claim_pending(w.service.principal, f"w{i}", 5, 300)
            if not batch:
                return got
            got.extend(e.id for e in batch)

    for part in threads(8, claim):
        taken.extend(part)
    assert len(taken) == 40 and set(taken) == ids  # every event leased exactly once, none twice
    assert (
        w.repo.claim_pending(w.service.principal, "late", 5, 300) == []
    )  # all held by live leases
    # a short lease lapses on its own (a crashed worker): the events return to the pool
    other = World(stack)
    short = other.event("short")
    assert [e.id for e in other.repo.claim_pending(other.service.principal, "crashed", 1, 1)] == [
        short
    ]
    assert other.repo.claim_pending(other.service.principal, "w", 1, 300) == []
    time.sleep(1.6)
    [again] = other.repo.claim_pending(other.service.principal, "w", 1, 300)
    assert again.id == short and again.claimed_by == "w"


def test_backoff_and_claim_rules_are_enforced_by_the_database(stack: Stack) -> None:
    w = World(stack)
    event = w.event()
    failed = w.repo.mark_event(
        w.service.principal,
        event,
        status=EventStatus.FAILED,
        task_id=None,
        error_code="model_unconfigured",
        allowed_from=frozenset({EventStatus.RECEIVED}),
        retry_in_seconds=3600,
    )
    assert (
        failed is not None
        and (failed.attempts, failed.claimed_by) == (1, None)
        and failed.next_attempt_at is not None
    )
    assert w.repo.claim_pending(w.service.principal, "w", 5, 60) == []  # not due for an hour
    stack.sql(
        w.owner,
        "UPDATE nexoro.channel_events SET next_attempt_at = now() - interval '1 second' WHERE id = %s",
        (event,),
    )
    [due] = w.repo.claim_pending(w.service.principal, "w", 5, 60)
    assert due.id == event and due.claimed_by == "w" and due.claim_expires_at is not None
    with pytest.raises(DbError):  # a lease needs both halves
        stack.sql(
            w.owner,
            "UPDATE nexoro.channel_events SET claimed_by = 'x', claim_expires_at = NULL WHERE id = %s",
            (event,),
        )
    w.repo.release_claims(
        w.service.principal, "someone-else", [event]
    )  # not the holder: nothing happens
    held = w.repo.get_event(w.service.principal, event)
    assert held is not None and held.claimed_by == "w"
    w.repo.release_claims(w.service.principal, "w", [event])
    free = w.repo.get_event(w.service.principal, event)
    assert free is not None and free.claimed_by is None and free.claim_expires_at is None
    dead = w.repo.mark_event(
        w.service.principal,
        event,
        status=EventStatus.DEAD,
        task_id=None,
        error_code="model_unconfigured",
        allowed_from=frozenset({EventStatus.FAILED}),
    )
    assert dead is not None and dead.next_attempt_at is None and dead.attempts == 2
    assert w.repo.event_counts(w.po) == {"dead": 1}
    assert [e.id for e in w.repo.list_events_by_status(w.po, EventStatus.DEAD, 10)] == [event]
    revived = w.repo.mark_event(
        w.po,
        event,
        status=EventStatus.FAILED,
        task_id=None,
        error_code=None,
        allowed_from=frozenset({EventStatus.DEAD}),
        retry_in_seconds=0,
        reset_attempts=True,
    )
    assert revived is not None and (revived.status, revived.attempts) == (EventStatus.FAILED, 0)


def test_claims_and_counts_never_cross_tenants(stack: Stack) -> None:
    a, b = World(stack), World(stack)
    a.event("a-1")
    assert b.repo.claim_pending(b.service.principal, "w", 10, 60) == []
    assert b.repo.event_counts(b.po) == {} and a.repo.event_counts(a.po) == {"received": 1}
    a.repo.release_claims(b.service.principal, "w", [])  # another tenant's identity: no effect
    [mine] = a.repo.claim_pending(a.service.principal, "w", 10, 60)
    assert (
        b.repo.mark_event(
            b.service.principal,
            mine.id,
            status=EventStatus.SKIPPED,
            task_id=None,
            error_code="x",
            allowed_from=frozenset({EventStatus.RECEIVED}),
        )
        is None
    )
    still = a.repo.get_event(a.po, mine.id)
    assert still is not None and still.status is EventStatus.RECEIVED and still.claimed_by == "w"


def test_many_concurrent_workers_route_every_event_to_exactly_one_task(stack: Stack) -> None:
    w = World(stack)
    for i in range(24):
        w.event(f"evt-{i}")
    workers = [make_worker(w, f"w{i}", batch=4) for i in range(6)]

    def loop(i: int) -> int:
        handled = 0
        for _ in range(8):
            for sweep in workers[i].run_pass():
                handled += len(sweep.results)
        return handled

    totals = threads(6, loop)
    assert sum(totals) == 24  # each event handled by exactly one worker
    tasks = w.connector_tasks()
    assert len(tasks) == 24 and len({t[0] for t in tasks}) == 24 and all(t[2] == [] for t in tasks)
    counts = w.repo.event_counts(w.po)
    assert counts == {"routed": 24}


def test_a_missing_model_retries_on_a_database_schedule_and_recovers(stack: Stack) -> None:
    w = World(stack)
    event = w.event()
    router = InboundRouter(w.repo, stack.agents, stack.tasks, {}, backoff_base=1, backoff_cap=2)
    worker = make_worker(w, "w1", router)
    [first] = worker.run_pass()
    assert [r.reason for r in first.results] == ["model_unconfigured"] and w.connector_tasks() == []
    assert worker.run_pass()[0].results == []  # inside the 1 s backoff
    time.sleep(1.3)
    [second] = worker.run_pass()
    assert (
        second.results[0].status is EventStatus.FAILED
    )  # retried, failed again, delay doubled to the cap
    saved = w.repo.get_event(w.po, event)
    assert saved is not None and saved.attempts == 2 and saved.status is EventStatus.FAILED
    router._aliases = ALIASES  # the model is configured: the next due retry succeeds
    time.sleep(2.2)
    [third] = worker.run_pass()
    assert [r.status for r in third.results] == [EventStatus.ROUTED] and len(
        w.connector_tasks()
    ) == 1
    done = w.repo.get_event(w.po, event)
    assert done is not None and (done.status, done.claimed_by, done.next_attempt_at) == (
        EventStatus.ROUTED,
        None,
        None,
    )


def test_the_database_leases_each_channels_events_to_its_owner_only(stack: Stack) -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    from app.comms.models import ChannelKind, EventOwner, NewChannel, NewChannelEvent

    w = World(stack)
    router_event = w.event("mail-1")  # an agentmail channel: owned by the router
    ai = w.repo.insert_channel(
        w.po,
        NewChannel(
            uuid4(), w.connection, ChannelKind.EMAIL, "agentidentity", "idn-1", "r@x.dev", False
        ),
    )
    stored, _ = w.repo.insert_event(
        w.service.principal,
        NewChannelEvent(
            uuid4(), ai.id, "ai-1", "m1", "t1", "j@x.co", "Hi", "text", datetime.now(UTC)
        ),
    )
    mine = w.repo.claim_pending(w.po, "planner", 10, 300, owner=EventOwner.PLANNER)
    assert [e.id for e in mine] == [stored.id]  # the planner never gets the router's event
    theirs = w.repo.claim_pending(w.po, "router", 10, 300)
    assert [e.id for e in theirs] == [router_event]  # and the router never gets the planner's
    # a blocked event waits out its backoff for a scheduled pass, but a person asking now does not wait
    w.repo.release_claims(w.po, "planner", [stored.id])
    w.repo.mark_event(
        w.po, stored.id, status=EventStatus.FAILED, task_id=None, error_code="tool_unavailable",
        allowed_from=frozenset({EventStatus.RECEIVED}), retry_in_seconds=3600,
    )  # fmt: skip
    assert w.repo.claim_pending(w.po, "p", 10, 300, owner=EventOwner.PLANNER) == []
    [now] = w.repo.claim_pending(w.po, "p", 10, 300, owner=EventOwner.PLANNER, ignore_backoff=True)
    assert now.id == stored.id and now.error_code == "tool_unavailable" and now.attempts == 1
