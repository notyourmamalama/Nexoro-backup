# ruff: noqa: E501, F401, F811, S101
"""The draft ledger on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): migration
``dl1_0001`` applied to an ISOLATED throwaway cluster, one provider draft per email under real
concurrency, the failed-row takeover, the unique provider id, tenant isolation and the event/channel
tie. Reuses ``test_pg_inbound``'s world; nothing here touches any other database."""

from uuid import UUID, uuid4

import pytest

from app.comms.draft_postgres import PostgresDraftLedger
from app.comms.drafts import DraftRecord, DraftState
from app.connectors.agentidentity import DraftClaim
from app.core.security.contracts import TenantNotFoundError
from app.skills.errors import ConflictError
from app.tasks.models import TaskCreate
from tests.pg_support import principal_of
from tests.test_pg_inbound import World
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)


def rig(stack: Stack) -> tuple[World, PostgresDraftLedger, UUID]:
    w = World(stack)
    return w, PostgresDraftLedger(stack.engine, stack.signer), w.event("evt-1")


def task_for(stack: Stack, w: World) -> UUID:
    return stack.tasks.create(w.po, TaskCreate(title="draft")).id


def begin(
    ledger: PostgresDraftLedger, w: World, event: UUID, task: UUID
) -> tuple[DraftRecord, bool]:
    return ledger.begin(
        w.po, event_id=event, channel_id=w.channel.id, task_id=task, agent_id=w.agent
    )


def test_concurrent_attempts_for_one_email_admit_exactly_one(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    tasks = [task_for(stack, w) for _ in range(8)]
    results = threads(8, lambda i: begin(ledger, w, event, tasks[i])[1])
    assert sorted(results) == [False] * 7 + [True]  # one writes the intent, the rest find it
    row = ledger.get(w.po, event)
    assert row is not None and row.state is DraftState.CREATING and row.task_id in tasks


def test_only_the_holder_can_close_an_attempt_and_a_created_row_is_final(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    mine, theirs = task_for(stack, w), task_for(stack, w)
    assert begin(ledger, w, event, mine)[1] is True
    assert (
        ledger.finish(w.po, event, theirs, state=DraftState.CREATED, provider_draft_id="d1") is None
    )
    done = ledger.finish(
        w.po, event, mine, state=DraftState.CREATED, provider_draft_id="d1", thread_id="t1"
    )
    assert done is not None and (done.state, done.provider_draft_id, done.thread_id) == (
        DraftState.CREATED,
        "d1",
        "t1",
    )
    again, proceed = begin(ledger, w, event, theirs)
    assert proceed is False and again.state is DraftState.CREATED
    assert (
        ledger.finish(w.po, event, mine, state=DraftState.FAILED, error_code="x") is None
    )  # not creating


def test_a_failed_row_is_taken_over_by_exactly_one_retry(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    first = task_for(stack, w)
    assert begin(ledger, w, event, first)[1] is True
    assert (
        ledger.finish(w.po, event, first, state=DraftState.FAILED, error_code="bad_request")
        is not None
    )
    retries = [task_for(stack, w) for _ in range(6)]
    results = threads(6, lambda i: begin(ledger, w, event, retries[i])[1])
    assert sorted(results) == [False] * 5 + [True]
    row = ledger.get(w.po, event)
    assert row is not None and row.state is DraftState.CREATING and row.error_code is None


def test_an_uncertain_row_is_never_taken_over(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    first, later = task_for(stack, w), task_for(stack, w)
    begin(ledger, w, event, first)
    ledger.finish(w.po, event, first, state=DraftState.UNCERTAIN, error_code="provider_unavailable")
    assert begin(ledger, w, event, later)[1] is False
    row = ledger.get(w.po, event)
    assert row is not None and row.state is DraftState.UNCERTAIN


def test_one_provider_draft_belongs_to_one_email_and_reconciliation_records_it_once(
    stack: Stack,
) -> None:
    w, ledger, event = rig(stack)
    other = w.event("evt-2")
    t1, t2 = task_for(stack, w), task_for(stack, w)
    done = ledger.record_reconciled(
        w.po, event_id=event, channel_id=w.channel.id, task_id=t1, agent_id=w.agent,
        provider_draft_id="d9", thread_id="t1",
    )  # fmt: skip
    assert done is not None and (done.state, done.source) == (DraftState.CREATED, "reconciled")
    assert ledger.record_reconciled(  # already recorded: nothing changes
        w.po, event_id=event, channel_id=w.channel.id, task_id=t2, agent_id=w.agent,
        provider_draft_id="d10", thread_id=None,
    ) is None  # fmt: skip
    with pytest.raises(ConflictError):  # the same provider draft for a DIFFERENT email
        ledger.record_reconciled(
            w.po, event_id=other, channel_id=w.channel.id, task_id=t2, agent_id=w.agent,
            provider_draft_id="d9", thread_id=None,
        )  # fmt: skip
    row = ledger.get(w.po, event)
    assert row is not None and row.provider_draft_id == "d9" and row.task_id == t1


def test_the_ledger_is_tenant_isolated_and_an_event_must_belong_to_its_channel(
    stack: Stack,
) -> None:
    w, ledger, event = rig(stack)
    begin(ledger, w, event, task_for(stack, w))
    stranger = World(stack)  # another tenant entirely
    assert ledger.get(stranger.po, event) is None  # RLS: not visible
    with pytest.raises(TenantNotFoundError):  # an event of this tenant under ANOTHER channel
        ledger.begin(
            w.po, event_id=w.event("evt-3"), channel_id=stranger.channel.id,
            task_id=task_for(stack, w), agent_id=w.agent,
        )  # fmt: skip


# ---------------------------------------------------------------- the provider boundary on real PostgreSQL


def claim_for(w: World, ledger: PostgresDraftLedger, event: UUID, task: UUID) -> DraftClaim:
    record, proceed = begin(ledger, w, event, task)
    assert proceed is True
    return DraftClaim(
        principal=w.po, operation_id=record.id, task_id=task, event_id=event,
        channel_id=w.channel.id, inbox_id=w.channel.external_id,
    )  # fmt: skip


def test_the_claim_is_spent_by_exactly_one_of_many_concurrent_callers(stack: Stack) -> None:
    from app.comms.drafts import LedgerDraftGate

    w, ledger, event = rig(stack)
    claim = claim_for(w, ledger, event, task_for(stack, w))
    gate = LedgerDraftGate(w.repo, ledger)
    results = threads(8, lambda i: gate.authorize(claim))
    assert sorted(results) == [False] * 7 + [True]  # committed compare-and-set: one winner, ever
    row = ledger.get(w.po, event)
    assert row is not None and (row.state, row.error_code) == (DraftState.UNCERTAIN, "dispatched")
    assert gate.authorize(claim) is False  # spent: the same operation cannot send twice


def test_the_gate_reads_committed_state_and_refuses_everything_that_is_not_creating(
    stack: Stack,
) -> None:
    from dataclasses import replace

    from app.comms.drafts import LedgerDraftGate

    w, ledger, event = rig(stack)
    task = task_for(stack, w)
    claim = claim_for(w, ledger, event, task)
    gate = LedgerDraftGate(w.repo, ledger)
    stranger = World(stack)
    for bad in (
        replace(claim, operation_id=uuid4()),
        replace(claim, task_id=task_for(stack, w)),
        replace(claim, channel_id=uuid4()),
        replace(claim, inbox_id="other@x.dev"),
        replace(claim, principal=stranger.po),
    ):
        assert gate.authorize(bad) is False
    row = ledger.get(w.po, event)
    assert row is not None and row.state is DraftState.CREATING  # none of that spent anything
    assert gate.authorize(claim) is True  # the exact claim passes, from a fresh transaction
    ledger.finish(w.po, event, task, state=DraftState.CREATED, provider_draft_id="d1")
    assert gate.authorize(claim) is False  # created: never again
