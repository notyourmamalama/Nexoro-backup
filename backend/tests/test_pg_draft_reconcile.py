# ruff: noqa: E501, F401, F811, S101
"""S4-T11 on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the unresolved list, the audit columns of
migration ``dl2_0001`` (who confirmed, when), tenant isolation, concurrent confirmations, the migration's grants and
rollback guard, and that the draft path still works on a database without it. Throwaway clusters only."""

from typing import Any

import pytest

from app.comms.draft_postgres import PostgresDraftLedger
from app.comms.drafts import DraftState
from app.core.security.contracts import TenantNotFoundError
from app.db.migrate import BASE, HEAD, rollback_statements
from tests.pg_support import Cluster, principal_of, rows, scalar
from tests.test_pg_draft_ledger import begin, rig, task_for
from tests.test_pg_inbound import World
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)

AUDIT = "SELECT state, source, reconciled_by, reconciled_at IS NOT NULL FROM nexoro.channel_drafts WHERE tenant_id = %s"


def record(ledger: PostgresDraftLedger, w: World, event: Any, task: Any, who: Any = None) -> Any:
    return ledger.record_reconciled(
        who or w.po,
        event_id=event,
        channel_id=w.channel.id,
        task_id=task,
        agent_id=w.agent,
        provider_draft_id="draft_9",
        thread_id="t1",
    )


def test_only_open_rows_of_this_tenant_are_listed_oldest_first(stack: Stack) -> None:
    w, ledger, first = rig(stack)
    second, failed, created = w.event("evt-2"), w.event("evt-3"), w.event("evt-4")
    tasks = {e: task_for(stack, w) for e in (first, second, failed, created)}
    for event, task in tasks.items():
        begin(ledger, w, event, task)
    row = ledger.get(w.po, second)
    assert row is not None and ledger.dispatch(w.po, second, row.id, tasks[second])  # uncertain
    ledger.finish(
        w.po, failed, tasks[failed], state=DraftState.FAILED, error_code="provider_rejected"
    )
    ledger.finish(w.po, created, tasks[created], state=DraftState.CREATED, provider_draft_id="d1")
    assert [(r.event_id, r.state.value) for r in ledger.list_unresolved(w.po, 10)] == [
        (first, "creating"),
        (second, "uncertain"),
    ]
    assert [r.event_id for r in ledger.list_unresolved(w.po, 1)] == [first]
    other = World(stack)
    assert ledger.list_unresolved(other.po, 10) == []


def test_a_confirmation_records_who_and_when_exactly_once_even_concurrently(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    task = task_for(stack, w)
    begin(ledger, w, event, task)
    assert rows(stack.cluster, AUDIT, [w.owner.tenant]) == [("creating", "created", None, False)]
    second = stack.member(w.owner.tenant)  # another owner of the same tenant
    owners = [w.po, principal_of(second)]
    results = threads(8, lambda i: record(ledger, w, event, task, owners[i % 2]) is not None)
    assert sorted(results) == [False] * 7 + [True]
    [(state, source, who, stamped)] = rows(stack.cluster, AUDIT, [w.owner.tenant])
    assert (state, source, stamped) == ("created", "reconciled", True) and who in (
        w.owner.user,
        second.user,
    )
    assert record(ledger, w, event, task) is None and ledger.list_unresolved(w.po, 10) == []
    assert (
        rows(stack.cluster, AUDIT, [w.owner.tenant])[0][2] == who
    )  # a later try does not rewrite the actor
    with pytest.raises(DbError):  # an actor without a time is refused
        stack.sql(
            w.owner,
            "UPDATE nexoro.channel_drafts SET reconciled_at = NULL WHERE event_id = %s",
            (event,),
        )


def test_another_tenant_cannot_record_or_see_the_audit(stack: Stack) -> None:
    w, ledger, event = rig(stack)
    task = task_for(stack, w)
    begin(ledger, w, event, task)
    other = World(stack)
    try:
        assert (
            ledger.record_reconciled(
                other.po,
                event_id=event,
                channel_id=w.channel.id,
                task_id=task,
                agent_id=w.agent,
                provider_draft_id="draft_9",
                thread_id="t1",
            )
            is None
        )
    except TenantNotFoundError:
        pass  # the insert half refuses a foreign event outright
    assert (
        stack.read(
            other.owner, "SELECT count(*) FROM nexoro.channel_drafts WHERE event_id = %s", (event,)
        )[0][0]
        == 0
    )
    assert rows(stack.cluster, AUDIT, [w.owner.tenant]) == [("creating", "created", None, False)]


def test_dl2_grants_exactly_the_two_columns_guards_its_rollback_and_the_draft_path_works_without_it(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    cluster.add_signing_key()
    may = "SELECT has_column_privilege('nexoro_app', 'nexoro.channel_drafts', %s, 'UPDATE')"
    assert [
        scalar(cluster, may, [c])
        for c in ("reconciled_by", "reconciled_at", "event_id", "created_by")
    ] == [True, True, False, False]
    s = Stack(cluster)
    try:
        w, ledger, event = rig(s)
        task = task_for(s, w)
        begin(ledger, w, event, task)
        assert record(ledger, w, event, task) is not None
        with pytest.raises(Exception, match="dl2 downgrade refused"):
            cluster.run_statements(rollback_statements(HEAD, "dl1_0001"))
        assert (
            scalar(
                cluster,
                "SELECT count(*) FROM nexoro.channel_drafts WHERE reconciled_by IS NOT NULL",
                [],
            )
            == 1
        )
    finally:
        s.engine.dispose()


def test_without_dl2_the_draft_path_still_works_and_only_a_confirmation_fails(
    fresh_cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = fresh_cluster
    # this older schema has no entitlements table (ad11_0001), which agent creation now reads
    monkeypatch.setattr("app.agents.postgres.require_agent_room", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.comms.postgres.require_mailboxes", lambda *args, **kwargs: None)
    cluster.migrate(BASE, "dl1_0001")  # a database that has not had the new revision applied
    with (
        cluster.admin() as conn
    ):  # the agent row now carries the stop flag (ad3_0001), which this older schema lacks
        conn.execute(
            "ALTER TABLE nexoro.agents ADD COLUMN staff_stopped boolean NOT NULL DEFAULT false"
        )
    cluster.add_signing_key()
    s = Stack(cluster)
    try:
        w, ledger, event = rig(s)
        task = task_for(s, w)
        assert begin(ledger, w, event, task)[1] is True
        assert [r.event_id for r in ledger.list_unresolved(w.po, 10)] == [event]
        with pytest.raises(Exception):  # noqa: B017 - fails closed: no column to write the actor into
            record(ledger, w, event, task)
        row = ledger.get(w.po, event)
        assert row is not None and row.state is DraftState.CREATING  # nothing changed
        done = ledger.finish(w.po, event, task, state=DraftState.CREATED, provider_draft_id="d1")
        assert done is not None and done.state is DraftState.CREATED
    finally:
        s.engine.dispose()
