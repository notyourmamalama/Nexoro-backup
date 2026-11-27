# ruff: noqa: E501, S608, F811
"""Conversation turns and the conversation event log on a REAL PostgreSQL 17 (disposable local
cluster; skipped unless NEXORO_IT_PG_BIN is set). Written against the agreed spec
(conversation-spec.md): migration objects, forced RLS, exact grants, append-only history, one
transaction for a message and its event, idempotency under real concurrency, cross-tenant
refusals by the database itself, and the production worker answering a conversation end to end."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.migrate import BASE, rollback_statements
from app.memory.models import (
    ConversationCreate,
    ConversationEventType,
    MessageCreate,
    MessageRole,
    TurnCreate,
)
from app.memory.repository import StaleClaimError
from app.memory.turns import TurnService
from app.skills.errors import ConflictError
from app.tasks.models import TaskCancel
from tests.pg_support import Cluster, Member, principal_of, rows, scalar
from tests.test_pg_integration import (  # noqa: F401 - fixtures are imported so pytest finds them here
    DbError,
    Stack,
    _scripted,
    _worker_env,
    expect_sqlstate,
    fresh_cluster,
    lapse,
    pg_cluster,
    stack,
    threads,
)

pytestmark = pytest.mark.pgreal

ALIASES = {"nano": "nano", "worker": "worker", "boss": "boss"}
EVENT_INSERT = {
    "tenant_id",
    "conversation_id",
    "type",
    "message_id",
    "task_id",
    "actor_id",
    "data",
    "dedupe_key",
}
MESSAGE_INSERT = {
    "id", "tenant_id", "conversation_id", "seq", "role", "agent_id", "content", "created_by",
    "task_id", "step_id", "idempotency_key",
}  # fmt: skip
TYPES = ["conversation.created", "message.added", "turn.requested", "turn.replied", "turn.failed"]


def turns_of(stack: Stack) -> TurnService:
    return TurnService(stack.memory, stack.tasks)


def conversation(stack: Stack, who: Member, agent: UUID | None = None) -> UUID:
    made = stack.memory.create_conversation(
        principal_of(who), ConversationCreate(agent_id=agent, subject_ref="cust-1")
    )
    return made.id


def event_rows(cluster: Cluster, cid: UUID) -> list[tuple[Any, ...]]:
    return rows(
        cluster,
        "SELECT type, message_id, task_id, actor_id, data FROM nexoro.conversation_events WHERE conversation_id = %s ORDER BY seq",
        [cid],
    )


def kinds(cluster: Cluster, cid: UUID) -> list[str]:
    return [r[0] for r in event_rows(cluster, cid)]


def count(cluster: Cluster, sql: str, *params: Any) -> int:
    return int(scalar(cluster, sql, list(params)))


@contextmanager
def outage(stack: Stack, table: str) -> Iterator[None]:
    """Make every INSERT that touches ``table`` fail as a database outage would."""

    def hook(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        text = " ".join(statement.split())
        if text.upper().startswith(("INSERT", "WITH")) and f"nexoro.{table}" in text:
            raise OperationalError(statement, parameters, Exception("injected outage"))

    event.listen(stack.engine, "before_cursor_execute", hook)
    try:
        yield
    finally:
        event.remove(stack.engine, "before_cursor_execute", hook)


# ---------------------------------------------------------------------------- migration objects


def test_the_event_log_has_forced_rls_exact_grants_policies_and_indexes(
    pg_cluster: Cluster,
) -> None:
    table = "nexoro.conversation_events"
    assert rows(
        pg_cluster,
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
        [table],
    ) == [(True, True)]
    assert (
        scalar(pg_cluster, "SELECT has_table_privilege('nexoro_app', %s, 'SELECT')", [table])
        is True
    )
    for privilege in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
        assert (
            scalar(
                pg_cluster, "SELECT has_table_privilege('nexoro_app', %s, %s)", [table, privilege]
            )
            is False
        ), privilege

    def columns(privilege: str, relation: str) -> set[str]:
        return {
            r[0]
            for r in rows(
                pg_cluster,
                "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, %s)",
                [relation, privilege],
            )
        }

    assert columns("INSERT", table) == EVENT_INSERT  # never seq or created_at
    assert columns("UPDATE", table) == set()
    # forced RLS on the signed tenant context: one policy per command, only for the application role
    policies = rows(
        pg_cluster,
        "SELECT cmd, roles::text FROM pg_policies WHERE schemaname = 'nexoro' AND tablename = 'conversation_events' ORDER BY cmd",
    )
    assert sorted(p[0] for p in policies) == ["INSERT", "SELECT"]
    assert all("nexoro_app" in p[1] for p in policies)
    indexes = " ".join(
        r[0]
        for r in rows(
            pg_cluster,
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'nexoro' AND tablename = 'conversation_events'",
        )
    )
    assert "(tenant_id, seq)" in indexes and "(tenant_id, conversation_id, seq)" in indexes
    assert (
        scalar(
            pg_cluster,
            "SELECT a.attidentity FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attname = 'seq'",
            [table],
        )
        == "a"
    )  # GENERATED ALWAYS AS IDENTITY: the cursor is allocated by the database
    assert (
        scalar(
            pg_cluster,
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = %s::regclass AND attname = 'seq'",
            [table],
        )
        == "bigint"
    )
    assert rows(
        pg_cluster,
        "SELECT count(*) FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'p'",
        [table],
    ) == [(1,)]


def test_messages_stay_insert_only_with_the_exact_new_columns_and_the_idempotency_index(
    pg_cluster: Cluster,
) -> None:
    table = "nexoro.messages"

    def columns(privilege: str) -> set[str]:
        return {
            r[0]
            for r in rows(
                pg_cluster,
                "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, %s)",
                [table, privilege],
            )
        }

    assert columns("INSERT") == MESSAGE_INSERT and columns("UPDATE") == set()
    for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
        assert (
            scalar(
                pg_cluster, "SELECT has_table_privilege('nexoro_app', %s, %s)", [table, privilege]
            )
            is False
        )
    defs = [
        r[0]
        for r in rows(
            pg_cluster,
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'nexoro' AND tablename = 'messages'",
        )
    ]
    unique = [d for d in defs if "UNIQUE" in d and "idempotency_key" in d]
    assert len(unique) == 1
    assert (
        "(conversation_id, idempotency_key)" in unique[0]
        and "idempotency_key IS NOT NULL" in unique[0]
    )


def test_check_constraints_refuse_bad_types_keys_provenance_and_oversized_event_data(
    stack: Stack,
) -> None:
    a = stack.member()
    cid = conversation(stack, a)
    c = stack.cluster
    event_sql = "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type, data) VALUES (%s, %s, %s, %s::jsonb)"
    for good in TYPES:
        with c.admin() as conn:
            conn.execute(event_sql, [a.tenant, cid, good, "{}"])
    expect_sqlstate(c, "23514", event_sql, [a.tenant, cid, "turn.exploded", "{}"])
    expect_sqlstate(c, "23514", event_sql, [a.tenant, cid, "message.added", "[1]"])  # not an object
    expect_sqlstate(
        c, "23514", event_sql, [a.tenant, cid, "message.added", '{"k": "%s"}' % ("x" * 5000)]
    )
    message = "INSERT INTO nexoro.messages (id, tenant_id, conversation_id, seq, role, content, created_by, {}) VALUES (%s, %s, %s, %s, 'customer', 'hi', %s, {})"
    expect_sqlstate(
        c,
        "23514",
        message.format("idempotency_key", "%s"),
        [uuid4(), a.tenant, cid, 1, a.user, "has space"],
    )
    expect_sqlstate(
        c,
        "23514",
        message.format("idempotency_key", "%s"),
        [uuid4(), a.tenant, cid, 1, a.user, "k" * 129],
    )
    task = stack.task(a, stack.agent(a))
    expect_sqlstate(
        c, "23514", message.format("task_id", "%s"), [uuid4(), a.tenant, cid, 1, a.user, task.id]
    )  # task without step
    expect_sqlstate(
        c, "23514", message.format("step_id", "%s"), [uuid4(), a.tenant, cid, 1, a.user, uuid4()]
    )  # step without task
    expect_sqlstate(  # the database allocates seq: an explicit value is refused
        c, "428C9",
        "INSERT INTO nexoro.conversation_events (seq, tenant_id, conversation_id, type) VALUES (99, %s, %s, 'message.added')",
        [a.tenant, cid],
    )  # fmt: skip


def test_the_application_role_cannot_rewrite_or_erase_events_or_messages(stack: Stack) -> None:
    a = stack.member()
    cid = conversation(stack, a)
    msg = stack.memory.add_message(
        principal_of(a), cid, MessageCreate(role=MessageRole.CUSTOMER, content="original")
    )
    for statement, params in (
        (
            "UPDATE nexoro.conversation_events SET type = 'turn.failed' WHERE conversation_id = %s",
            (cid,),
        ),
        ("DELETE FROM nexoro.conversation_events WHERE conversation_id = %s", (cid,)),
        ("UPDATE nexoro.messages SET content = 'edited' WHERE id = %s", (msg.id,)),
        ("UPDATE nexoro.messages SET idempotency_key = 'late' WHERE id = %s", (msg.id,)),
        ("DELETE FROM nexoro.messages WHERE id = %s", (msg.id,)),
    ):
        with pytest.raises(DbError) as denied:
            stack.sql(a, statement, params)
        assert denied.value.code == "42501", statement
    assert (
        scalar(stack.cluster, "SELECT content FROM nexoro.messages WHERE id = %s", [msg.id])
        == "original"
    )
    assert kinds(stack.cluster, cid) == ["conversation.created", "message.added"]


# ---------------------------------------------------------------------------- atomicity


def test_a_message_and_its_event_are_one_transaction_with_matching_ids_and_counters(
    stack: Stack,
) -> None:
    a = stack.member()
    cid = conversation(stack, a)
    me = principal_of(a)
    sent = stack.memory.add_message(
        me, cid, MessageCreate(role=MessageRole.CUSTOMER, content="hello")
    )
    [created, added] = event_rows(stack.cluster, cid)
    assert (created[0], added[0]) == ("conversation.created", "message.added")
    assert (added[1], added[2], added[3], added[4]) == (sent.id, None, a.user, {})
    assert (
        count(stack.cluster, "SELECT message_count FROM nexoro.conversations WHERE id = %s", cid)
        == 1
    )
    # the event insert fails: the message, its sequence number and the counter roll back with it
    with outage(stack, "conversation_events"), pytest.raises(InfrastructureUnavailableError):
        stack.memory.add_message(me, cid, MessageCreate(role=MessageRole.CUSTOMER, content="lost"))
    assert (
        count(stack.cluster, "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s", cid)
        == 1
    )
    assert (
        count(stack.cluster, "SELECT message_count FROM nexoro.conversations WHERE id = %s", cid)
        == 1
    )
    assert kinds(stack.cluster, cid) == ["conversation.created", "message.added"]
    # the message insert fails: no event is left behind
    with outage(stack, "messages"), pytest.raises(InfrastructureUnavailableError):
        stack.memory.add_message(me, cid, MessageCreate(role=MessageRole.CUSTOMER, content="lost"))
    assert kinds(stack.cluster, cid) == ["conversation.created", "message.added"]
    nxt = stack.memory.add_message(
        me, cid, MessageCreate(role=MessageRole.CUSTOMER, content="next")
    )
    assert nxt.seq == 2  # no gap and no reuse after the failed attempts
    # creating a conversation writes its event in the same transaction as the row
    before = count(
        stack.cluster, "SELECT count(*) FROM nexoro.conversations WHERE tenant_id = %s", a.tenant
    )
    with outage(stack, "conversation_events"), pytest.raises(InfrastructureUnavailableError):
        stack.memory.create_conversation(me, ConversationCreate())
    assert (
        count(
            stack.cluster,
            "SELECT count(*) FROM nexoro.conversations WHERE tenant_id = %s",
            a.tenant,
        )
        == before
    )


def test_the_turn_events_are_appended_in_the_documented_order_with_ids_only(stack: Stack) -> None:
    a = stack.member()
    agent = stack.agent(a)
    cid = conversation(stack, a, agent)
    svc = turns_of(stack)
    out = svc.send_turn(principal_of(a), cid, TurnCreate(content="SECRET-PROMPT"), ALIASES)
    assert out.task_id is not None and out.replayed is False
    task = stack.claim(a, "w1")
    assert task is not None and task.id == out.task_id
    assert (task.tool_scope, task.conversation_id, task.idempotency_key) == (
        [],
        cid,
        f"turn:{out.message.id}",
    )
    step = stack.tasks.steps(principal_of(a), task.id)[0]
    svc.record_reply(principal_of(a), task, step.id, "SECRET-ANSWER")
    svc.record_failure(principal_of(a), task, "model_error")
    got = event_rows(stack.cluster, cid)
    assert [r[0] for r in got] == [
        "conversation.created", "message.added", "turn.requested", "message.added", "turn.replied", "turn.failed",
    ]  # fmt: skip
    assert (got[2][1], got[2][2]) == (out.message.id, task.id)
    reply = rows(
        stack.cluster,
        "SELECT id, role, agent_id, task_id, step_id, idempotency_key FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
        [cid],
    )
    [(reply_id, role, agent_id, task_id, step_id, key)] = reply
    assert (role, agent_id, task_id, step_id, key) == (
        "agent",
        agent,
        task.id,
        step.id,
        f"reply:{task.id}:{step.id}",
    )
    assert (got[4][1], got[4][2]) == (reply_id, task.id) and got[5][4] == {"code": "model_error"}
    assert "SECRET" not in repr(got)
    seqs = [
        r[0]
        for r in rows(
            stack.cluster,
            "SELECT seq FROM nexoro.conversation_events WHERE conversation_id = %s ORDER BY seq",
            [cid],
        )
    ]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    # replaying every runner-facing call adds nothing
    svc.record_reply(principal_of(a), task, step.id, "SECRET-ANSWER")
    svc.record_failure(principal_of(a), task, "model_error")
    assert len(event_rows(stack.cluster, cid)) == 6


# ---------------------------------------------------------------------------- idempotency under real concurrency


def test_concurrent_messages_with_one_key_are_stored_once_and_distinct_keys_get_distinct_seqs(
    stack: Stack,
) -> None:
    a = stack.member()
    cid = conversation(stack, a)
    me = principal_of(a)

    def same(i: int) -> Any:
        return stack.memory.add_message(
            me,
            cid,
            MessageCreate(role=MessageRole.CUSTOMER, content="same", idempotency_key="one-key"),
        )

    results = threads(12, same)
    assert all(not isinstance(r, BaseException) for r in results), results
    assert len({r.id for r in results}) == 1
    assert (
        count(stack.cluster, "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s", cid)
        == 1
    )
    assert kinds(stack.cluster, cid).count("message.added") == 1
    with pytest.raises(ConflictError):
        stack.memory.add_message(
            me,
            cid,
            MessageCreate(role=MessageRole.CUSTOMER, content="other", idempotency_key="one-key"),
        )

    def distinct(i: int) -> Any:
        return stack.memory.add_message(
            me,
            cid,
            MessageCreate(role=MessageRole.CUSTOMER, content=f"m{i}", idempotency_key=f"k-{i}"),
        )

    more = threads(10, distinct)
    assert all(not isinstance(r, BaseException) for r in more), more
    assert sorted(m.seq for m in more) == list(range(2, 12))
    assert kinds(stack.cluster, cid).count("message.added") == 11


def test_concurrent_duplicate_turns_create_one_message_one_task_and_one_request_event(
    stack: Stack,
) -> None:
    a = stack.member()
    cid = conversation(stack, a, stack.agent(a))
    svc = turns_of(stack)
    me = principal_of(a)
    results = threads(
        10,
        lambda i: svc.send_turn(
            me, cid, TurnCreate(content="retry me", idempotency_key="dup"), ALIASES
        ),
    )
    assert all(not isinstance(r, BaseException) for r in results), results
    assert len({r.message.id for r in results}) == 1 and len({r.task_id for r in results}) == 1
    assert [r.replayed for r in results].count(False) == 1
    c = stack.cluster
    assert count(c, "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s", cid) == 1
    assert count(c, "SELECT count(*) FROM nexoro.tasks WHERE conversation_id = %s", cid) == 1
    assert kinds(c, cid) == ["conversation.created", "message.added", "turn.requested"]


def test_concurrent_distinct_turns_keep_one_gapless_order_and_a_strictly_increasing_cursor(
    stack: Stack,
) -> None:
    a = stack.member()
    cid = conversation(stack, a, stack.agent(a))
    svc = turns_of(stack)
    me = principal_of(a)
    results = threads(10, lambda i: svc.send_turn(me, cid, TurnCreate(content=f"q{i}"), ALIASES))
    assert all(not isinstance(r, BaseException) for r in results), results
    assert sorted(r.message.seq for r in results) == list(range(1, 11))
    assert (
        count(stack.cluster, "SELECT count(*) FROM nexoro.tasks WHERE conversation_id = %s", cid)
        == 10
    )
    feed = svc.events(me, cid, 0, 500)
    seqs = [e.seq for e in feed]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs) == 21
    page, cursor, seen = [], 0, []
    while True:
        page = svc.events(me, cid, cursor, 4)
        if not page:
            break
        seen += [e.seq for e in page]
        cursor = page[-1].seq
    assert seen == seqs


def test_concurrent_record_reply_stores_one_reply_and_one_event(stack: Stack) -> None:
    a = stack.member()
    cid = conversation(stack, a, stack.agent(a))
    svc = turns_of(stack)
    me = principal_of(a)
    out = svc.send_turn(me, cid, TurnCreate(content="q"), ALIASES)
    assert out.task_id is not None
    task = stack.claim(a, "w1")
    assert task is not None and task.id == out.task_id
    step = stack.tasks.steps(me, task.id)[0]
    results = threads(10, lambda i: svc.record_reply(me, task, step.id, "same reply"))
    assert all(r is None for r in results), results
    assert (
        count(
            stack.cluster,
            "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
            cid,
        )
        == 1
    )
    assert kinds(stack.cluster, cid).count("turn.replied") == 1
    failures = threads(10, lambda i: svc.record_failure(me, task, "boom"))
    assert all(r is None for r in failures), failures
    assert kinds(stack.cluster, cid).count("turn.failed") == 1


def test_a_reply_is_fenced_on_the_claim_inside_the_insert_transaction(stack: Stack) -> None:
    a = stack.member()
    cid = conversation(stack, a, stack.agent(a))
    svc = turns_of(stack)
    me = principal_of(a)
    out = svc.send_turn(me, cid, TurnCreate(content="q"), ALIASES)
    assert out.task_id is not None
    queued = stack.tasks.get(me, out.task_id)
    step = stack.tasks.steps(me, queued.id)[0]
    with pytest.raises(ConflictError):  # nobody holds the task yet
        svc.record_reply(me, queued, step.id, "uninvited")
    first = stack.claim(a, "w1")
    assert first is not None and first.id == queued.id
    lapse(stack, a, first)
    second = stack.claim(a, "w2")  # expires w1's lease and takes the task over
    assert second is not None and second.attempts == 2
    for stale in (first, second.model_copy(update={"claimed_by": "w1"})):
        with pytest.raises(
            StaleClaimError
        ):  # old attempt, or the right attempt with the wrong worker
            svc.record_reply(me, stale, step.id, "stale answer")
    c = stack.cluster
    assert (
        count(
            c,
            "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
            cid,
        )
        == 0
    )
    assert "turn.replied" not in kinds(c, cid)
    svc.record_reply(me, second, step.id, "live answer")
    svc.record_reply(me, second, step.id, "live answer")
    assert rows(
        c,
        "SELECT content, task_id, step_id FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
        [cid],
    ) == [("live answer", queued.id, step.id)]
    assert kinds(c, cid).count("turn.replied") == 1
    stack.tasks.cancel(me, queued.id, TaskCancel(reason="stop"))
    with pytest.raises(StaleClaimError):  # a cancelled task cannot post either
        svc.record_reply(me, second, step.id, "after cancel")
    assert kinds(c, cid).count("turn.replied") == 1


# ---------------------------------------------------------------------------- tenant isolation


def test_the_database_itself_refuses_cross_tenant_events_and_message_references(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    cid_a, cid_b = conversation(stack, a), conversation(stack, b)
    task_a = stack.task(a, stack.agent(a))
    c = stack.cluster
    # superuser inserts bypass RLS, so these prove the tenant-composite FOREIGN KEYS
    expect_sqlstate(
        c, "23503",
        "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type) VALUES (%s, %s, 'message.added')",
        [b.tenant, cid_a],
    )  # fmt: skip
    expect_sqlstate(
        c,
        "23503",
        "INSERT INTO nexoro.messages (id, tenant_id, conversation_id, seq, role, content, created_by, task_id, step_id) VALUES (%s, %s, %s, 1, 'agent', 'x', %s, %s, %s)",
        [uuid4(), b.tenant, cid_b, b.user, task_a.id, uuid4()],
    )  # another tenant's task
    # the application role: a forged tenant in the row is refused by the policy's WITH CHECK
    with pytest.raises(DbError) as forged:
        stack.sql(
            a,
            "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type) VALUES (%s, %s, 'message.added')",
            (b.tenant, cid_b),
        )
    assert forged.value.code == "42501"
    with pytest.raises(DbError) as foreign:  # and a conversation of B under A's own tenant id
        stack.sql(
            a,
            "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type) VALUES (%s, %s, 'message.added')",
            (a.tenant, cid_b),
        )
    assert foreign.value.code == "23503"


def test_rls_shows_each_tenant_only_its_own_events_and_nothing_without_a_context(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    cid_a, cid_b = conversation(stack, a), conversation(stack, b)
    stack.memory.add_message(
        principal_of(a), cid_a, MessageCreate(role=MessageRole.CUSTOMER, content="a")
    )
    stack.memory.add_message(
        principal_of(b), cid_b, MessageCreate(role=MessageRole.CUSTOMER, content="b")
    )
    assert {
        r[0]
        for r in stack.read(a, "SELECT DISTINCT conversation_id FROM nexoro.conversation_events")
    } == {cid_a}
    assert (
        stack.read(
            a, "SELECT 1 FROM nexoro.conversation_events WHERE conversation_id = %s", (cid_b,)
        )
        == []
    )
    assert {
        r[0] for r in stack.read(b, "SELECT DISTINCT tenant_id FROM nexoro.conversation_events")
    } == {b.tenant}
    with stack.engine.begin() as conn:  # the application role with NO tenant context sees nothing
        assert conn.exec_driver_sql("SELECT count(*) FROM nexoro.conversation_events").scalar() == 0
    # the repository and the service agree
    svc = turns_of(stack)
    assert stack.memory_repo.list_events(principal_of(b), conversation_id=cid_a) == []
    assert (
        stack.memory_repo.append_event(
            principal_of(b), cid_a, ConversationEventType.TURN_FAILED, data={"code": "x"}
        )
        is None
    )
    with pytest.raises(TenantNotFoundError):
        svc.events(principal_of(b), cid_a, 0, 100)
    with pytest.raises(TenantNotFoundError):
        svc.send_turn(principal_of(b), cid_a, TurnCreate(content="intrusion"), ALIASES)
    assert {e.tenant_id for e in svc.events(principal_of(a), None, 0, 500)} == {a.tenant}
    assert {e.conversation_id for e in svc.events(principal_of(b), None, 0, 500)} == {cid_b}
    assert kinds(stack.cluster, cid_a) == ["conversation.created", "message.added"]


def test_deleting_a_conversation_removes_its_events_and_messages_and_only_for_owners(
    stack: Stack,
) -> None:
    owner = stack.member()
    member = stack.member(owner.tenant, "member")
    cid = conversation(stack, owner)
    stack.memory.add_message(
        principal_of(owner), cid, MessageCreate(role=MessageRole.CUSTOMER, content="x")
    )
    with pytest.raises(PermissionDeniedError):
        stack.memory.delete_conversation(principal_of(member), cid)
    stack.memory.delete_conversation(principal_of(owner), cid)
    assert event_rows(stack.cluster, cid) == []
    assert (
        count(stack.cluster, "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s", cid)
        == 0
    )


# ---------------------------------------------------------------------------- migration safety


def test_the_downgrade_refuses_while_events_or_message_provenance_exist(
    fresh_cluster: Cluster,
) -> None:
    import psycopg

    cluster = fresh_cluster
    cluster.migrate(BASE, "cv1_0001")
    cluster.add_signing_key()
    local = Stack(cluster)
    try:
        who = local.member()
        cid = conversation(local, who)
        local.memory.add_message(
            principal_of(who), cid,
            MessageCreate(role=MessageRole.CUSTOMER, content="x", idempotency_key="keep-me"),
        )  # fmt: skip
    finally:
        local.engine.dispose()
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements("cv1_0001", "tr1_0001"))
    assert "cv1 downgrade refused" in str(refused.value)
    assert (
        count(cluster, "SELECT count(*) FROM nexoro.conversation_events") == 2
    )  # nothing was dropped
    assert (
        scalar(cluster, "SELECT version_num FROM nexoro_migrations.alembic_version") == "cv1_0001"
    )
    with cluster.admin() as conn:  # owner-level cleanup, only to prove the rollback path itself
        conn.execute("DELETE FROM nexoro.conversations")
    cluster.run_statements(rollback_statements("cv1_0001", "tr1_0001"))
    assert scalar(cluster, "SELECT to_regclass('nexoro.conversation_events') IS NULL") is True
    assert (
        count(
            cluster,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'messages' AND column_name IN ('task_id', 'step_id', 'idempotency_key')",
        )
        == 0
    )
    cluster.migrate("tr1_0001", "cv1_0001")  # and it applies cleanly again
    assert scalar(cluster, "SELECT to_regclass('nexoro.conversation_events') IS NOT NULL") is True


# ---------------------------------------------------------------------------- the production worker


class Scene:
    """Two tenants (a service identity and an owner each), agents, and the production worker."""

    def __init__(self, stack: Stack, monkeypatch: pytest.MonkeyPatch, provider: Any) -> None:
        self.stack = stack
        self.svc = stack.member(role="member")
        self.owner = stack.member(self.svc.tenant)
        self.other_svc = stack.member(role="member")
        self.other_owner = stack.member(self.other_svc.tenant)
        agents = AgentService(stack.agents)

        def mk(who: Member, name: str, tier: Any) -> UUID:
            return agents.create(
                principal_of(who),
                AgentCreate(name=name, instructions=f"You are {name}.", tier=tier),
            ).id

        self.nano = mk(self.owner, "nano", "nano")
        self.worker = mk(self.owner, "worker", "worker")
        self.other_nano = mk(self.other_owner, "nano-b", "nano")
        self.provider = provider
        _scripted(monkeypatch, provider)
        self.env = _worker_env(
            stack.cluster,
            [self.svc],
            [self.svc],
            {str(self.svc.tenant): {"worker": str(self.worker)}},
        )

    def pass_(self) -> bool:
        from app.execution.runtime import build_runtime
        from app.worker import Worker

        runtime = build_runtime(self.env, self.stack.cluster.app_engine(), worker="it-conv-worker")
        try:
            return Worker(runtime.dispatcher, 0.1).run_once()
        finally:
            runtime.close()


def _reply(text: str, i: int = 11, o: int = 7) -> Any:
    from app.llm.contracts import ModelResponse, Usage

    return ModelResponse(
        text=text, stop_reason="end_turn", usage=Usage(input_tokens=i, output_tokens=o), model="m"
    )


def test_the_production_worker_answers_a_conversation_exactly_once_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm.fake import ScriptedProvider

    provider = ScriptedProvider(_reply("It ships tomorrow."))
    s = Scene(stack, monkeypatch, provider)
    svc, me = turns_of(stack), principal_of(s.owner)
    cid = conversation(stack, s.owner, s.nano)
    other_cid = conversation(stack, s.other_owner, s.other_nano)
    out = svc.send_turn(
        me, cid, TurnCreate(content="Where is order 4711?", idempotency_key="web-1"), ALIASES
    )
    assert out.task_id is not None
    assert svc.send_turn(
        me, cid, TurnCreate(content="Where is order 4711?", idempotency_key="web-1"), ALIASES
    ).replayed
    assert s.pass_() is True
    c = stack.cluster
    assert scalar(c, "SELECT status FROM nexoro.tasks WHERE id = %s", [out.task_id]) == "completed"
    [(msg_id, agent_id, content, task_id, step_id, key)] = rows(
        c,
        "SELECT id, agent_id, content, task_id, step_id, idempotency_key FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
        [cid],
    )
    step = scalar(c, "SELECT id FROM nexoro.task_steps WHERE task_id = %s", [out.task_id])
    assert (agent_id, content, task_id, step_id) == (
        s.nano,
        "It ships tomorrow.",
        out.task_id,
        step,
    )
    assert key == f"reply:{out.task_id}:{step}"
    assert kinds(c, cid) == [
        "conversation.created",
        "message.added",
        "turn.requested",
        "message.added",
        "turn.replied",
    ]
    replied = event_rows(c, cid)[-1]
    assert (replied[1], replied[2]) == (msg_id, out.task_id)
    assert (
        provider.requests[0].turns[0].text == "Where is order 4711?"
        and provider.requests[0].tenant_id == s.svc.tenant
    )
    usage = rows(
        c,
        "SELECT category, quantity::int FROM nexoro.usage_records WHERE task_id = %s AND category LIKE 'model_%%' ORDER BY category",
        [out.task_id],
    )
    assert usage == [("model_input_tokens", 11), ("model_output_tokens", 7)]
    assert (
        count(
            c,
            "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = %s AND status = 'completed'",
            out.task_id,
        )
        == 1
    )
    assert s.pass_() is False  # nothing left: no second run, no second reply
    assert (
        count(
            c,
            "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
            cid,
        )
        == 1
    )
    assert kinds(c, other_cid) == ["conversation.created"]  # the other tenant saw nothing
    assert svc.send_turn(
        me, cid, TurnCreate(content="Where is order 4711?", idempotency_key="web-1"), ALIASES
    ).replayed
    assert (
        len(provider.requests) == 1
        and count(c, "SELECT count(*) FROM nexoro.tasks WHERE conversation_id = %s", cid) == 1
    )


def test_an_escalated_conversation_turn_is_answered_once_by_the_child_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.execution.escalation import ESCALATION_TOOL
    from app.llm.contracts import ModelResponse, ToolUse, Usage
    from app.llm.fake import ScriptedProvider

    ask = ToolUse(
        id="e1", name=ESCALATION_TOOL, input={"reason": "needs depth", "objective": "analyse it"}
    )
    handover = ModelResponse(
        text="PARENT-DRAFT", tool_uses=(ask,), stop_reason="tool_use",
        usage=Usage(input_tokens=11, output_tokens=7), model="m-nano",
    )  # fmt: skip
    provider = ScriptedProvider(handover, _reply("deep analysis", 30, 12))
    s = Scene(stack, monkeypatch, provider)
    svc, me = turns_of(stack), principal_of(s.owner)
    cid = conversation(stack, s.owner, s.nano)
    out = svc.send_turn(me, cid, TurnCreate(content="Is clause 7 enforceable?"), ALIASES)
    assert s.pass_() is True  # parent hands over, the child runs in the same pass
    c = stack.cluster
    [(child_id, child_agent, child_conv, scope)] = rows(
        c,
        "SELECT id, agent_id, conversation_id, tool_scope FROM nexoro.tasks WHERE parent_task_id = %s",
        [out.task_id],
    )
    assert (child_agent, child_conv, list(scope)) == (s.worker, cid, [])
    [(agent_id, content, task_id)] = rows(
        c,
        "SELECT agent_id, content, task_id FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
        [cid],
    )
    assert (agent_id, content, task_id) == (s.worker, "deep analysis", child_id)
    assert "PARENT-DRAFT" not in repr(
        rows(c, "SELECT content FROM nexoro.messages WHERE conversation_id = %s", [cid])
    )
    assert kinds(c, cid) == [
        "conversation.created",
        "message.added",
        "turn.requested",
        "message.added",
        "turn.replied",
    ]
    assert event_rows(c, cid)[-1][2] == child_id
    usage = rows(
        c,
        "SELECT task_id, category, quantity::int FROM nexoro.usage_records WHERE task_id = ANY(%s) AND category LIKE 'model_%%'",
        [[out.task_id, child_id]],
    )
    assert sorted((str(t) == str(child_id), cat, q) for t, cat, q in usage) == [
        (False, "model_input_tokens", 11), (False, "model_output_tokens", 7),
        (True, "model_input_tokens", 30), (True, "model_output_tokens", 12),
    ]  # fmt: skip
    assert s.pass_() is False
    assert (
        count(
            c,
            "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
            cid,
        )
        == 1
    )


def test_a_failed_conversation_turn_records_one_failure_event_and_no_reply_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm.contracts import ModelError
    from app.llm.fake import ScriptedProvider

    s = Scene(stack, monkeypatch, ScriptedProvider(ModelError("invalid_request", False)))
    svc, me = turns_of(stack), principal_of(s.owner)
    cid = conversation(stack, s.owner, s.nano)
    out = svc.send_turn(me, cid, TurnCreate(content="hello?"), ALIASES)
    assert s.pass_() is True
    c = stack.cluster
    assert rows(c, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [out.task_id]) == [
        ("failed", "invalid_request")
    ]
    assert kinds(c, cid) == [
        "conversation.created",
        "message.added",
        "turn.requested",
        "turn.failed",
    ]
    failed = event_rows(c, cid)[-1]
    assert (failed[2], failed[4]) == (out.task_id, {"code": "invalid_request"})
    assert (
        count(
            c,
            "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
            cid,
        )
        == 0
    )
    assert s.pass_() is False and kinds(c, cid).count("turn.failed") == 1
