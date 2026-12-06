# ruff: noqa: E501, F401, F811
"""Reply proposals on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): persistence and
the migration chain, immutable content, one proposal per task, concurrent approvals and approval
consumption, concurrent send-task claims and outcome recording, tenant isolation and authorization."""

import threading
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.comms.replies import SEND_TOOL, ReplyService, ReplyStatus
from app.comms.reply_postgres import PostgresReplyRepository
from app.connectors.agentmail import AgentMailProvider
from app.connectors.provider import ToolRegistry
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.db.migrate import BASE, HEAD, rollback_statements
from app.skills.errors import ConflictError
from app.skills.models import SkillCreate
from app.tasks.models import ApprovalStatus, TaskStatus
from tests.pg_support import Cluster, add_member, principal_of, rows, scalar
from tests.test_pg_inbound import World
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)

PROPOSAL = "Hi Jane, we will call you tomorrow."
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}


class Rig:
    """A tenant with a dedicated, send-permitted channel and an agent that holds the send skill."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.w = World(stack)
        self.w.repo.set_can_send(self.w.po, self.w.channel.id, self.w.agent, True)
        skill = stack.skills.create_skill(
            self.w.po,
            SkillCreate(
                name="Mail",
                instructions="Handle mail.",
                required_tools=[{"name": SEND_TOOL}],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        stack.skills.assign(self.w.po, self.w.agent, skill.id, 1)
        self.replies = ReplyService(
            PostgresReplyRepository(stack.engine, stack.signer),
            self.w.repo,
            stack.agents,
            stack.tasks,
            stack.tasks_repo,
            stack.skills,
            ToolRegistry([AgentMailProvider()]),
        )
        self.dispatcher = stack.member(self.w.owner.tenant, role="member")

    def complete_inbound(self, key: str = "evt-1", text: str = PROPOSAL) -> UUID:
        """An inbound email processed all the way to a completed task (the agent's proposed text)."""
        event = self.w.event(key)
        routed = self.w.router.process(self.w.service, event)
        assert routed.task_id is not None
        self.finish(routed.task_id, text)
        return routed.task_id

    def finish(self, task_id: UUID, text: str | None = None, worker: str = "w") -> None:
        who = principal_of(self.dispatcher)
        claimed = self.stack.tasks.claim(who, worker)
        assert claimed is not None and claimed.id == task_id
        for step in self.stack.tasks.steps(who, task_id):
            self.stack.tasks.start_step(
                who, task_id, step.id, attempt=claimed.attempts, worker=worker
            )
            output: dict[str, Any] = (
                {"text": text}
                if text is not None
                else {"result": {"message_id": "<sent-1@agentmail.to>"}}
            )
            self.stack.tasks.complete_step(
                who, task_id, step.id, attempt=claimed.attempts, worker=worker, output=output
            )
        self.stack.tasks.complete(
            who, task_id, attempt=claimed.attempts, worker=worker, output={"ok": True}
        )

    def proposal(self) -> Any:
        [made] = self.replies.collect(self.w.service)
        return made


def test_a_proposal_is_persisted_exactly_immutable_and_unique_per_task(stack: Stack) -> None:
    r = Rig(stack)
    origin = r.complete_inbound()
    p = r.proposal()
    assert (p.recipient, p.subject, p.body, p.inbox_address) == (
        "j@x.co",
        "Re: Hello",
        PROPOSAL,
        "bot@agentmail.to",
    )
    assert (p.tenant_id, p.agent_id, p.origin_task_id, p.status) == (
        r.w.owner.tenant,
        r.w.agent,
        origin,
        ReplyStatus.PENDING,
    )
    assert p.send_task_id and p.approval_id and p.payload_digest and p.blocked_reason is None
    send = stack.tasks.get(principal_of(r.dispatcher), p.send_task_id)
    assert (
        send.tool_scope == [SEND_TOOL]
        and send.origin.value == "connector"
        and send.agent_id == r.w.agent
    )
    assert r.replies.collect(r.w.service) == []  # idempotent: no second proposal, no second task
    assert (
        len([t for t in r.w.connector_tasks() if t[3] == "connector"]) == 2
    )  # the inbound task and ONE send task
    for statement in (
        "UPDATE nexoro.reply_proposals SET body = 'rewritten' WHERE id = %s",
        "UPDATE nexoro.reply_proposals SET recipient = 'evil@x.co' WHERE id = %s",
        "UPDATE nexoro.reply_proposals SET payload_digest = repeat('0', 64) WHERE id = %s",
        "UPDATE nexoro.reply_proposals SET inbox_address = 'other@x.co' WHERE id = %s",
        "UPDATE nexoro.reply_proposals SET status = 'approved' WHERE id = %s",  # approved needs a reviewer
        "UPDATE nexoro.reply_proposals SET status = 'sent' WHERE id = %s",  # sent needs sent_at
        "DELETE FROM nexoro.reply_proposals WHERE id = %s",
    ):
        with pytest.raises(DbError):
            stack.sql(r.w.owner, statement, (p.id,))


def test_review_is_owner_only_tenant_isolated_and_bound_to_the_exact_digest(stack: Stack) -> None:
    r, other = Rig(stack), Rig(stack)
    r.complete_inbound()
    p = r.proposal()
    member, viewer = r.dispatcher, stack.member(r.w.owner.tenant, role="viewer")
    for who in (member, viewer):
        with pytest.raises(PermissionDeniedError):
            r.replies.approve(principal_of(who), p.id, p.payload_digest)
    with pytest.raises(PermissionDeniedError):
        r.replies.approve(r.w.service.principal, p.id, p.payload_digest)
    with pytest.raises(TenantNotFoundError):
        other.replies.approve(
            principal_of(other.w.owner), p.id, p.payload_digest
        )  # another tenant's owner
    assert other.replies.list_proposals(principal_of(other.w.owner)) == []
    assert [x.id for x in r.replies.list_proposals(principal_of(member))] == [
        p.id
    ]  # a member may inspect it
    with pytest.raises(ConflictError):
        r.replies.approve(r.w.po, p.id, "0" * 64)
    approved = r.replies.approve(r.w.po, p.id, p.payload_digest)
    assert (approved.status, approved.reviewer_id) == (
        ReplyStatus.APPROVED,
        r.w.owner.user,
    ) and approved.decided_at
    approval = stack.tasks.get_approval(r.w.po, p.approval_id)
    assert (
        approval.status is ApprovalStatus.APPROVED
        and approval.decided_by == r.w.owner.user
        and approval.requested_by == r.w.service.user_id
    )


def test_concurrent_approvals_decide_once_and_the_approval_is_consumed_exactly_once(
    stack: Stack,
) -> None:
    r = Rig(stack)
    r.complete_inbound()
    p = r.proposal()
    second_owner = stack.member(r.w.owner.tenant)
    results: list[str] = []
    lock = threading.Lock()

    def approve(i: int) -> None:
        who = r.w.po if i % 2 else principal_of(second_owner)
        try:
            r.replies.approve(who, p.id, p.payload_digest)
            outcome = "ok"
        except ConflictError:
            outcome = "conflict"
        with lock:
            results.append(outcome)

    ts = [threading.Thread(target=approve, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    final = r.replies.get_proposal(r.w.po, p.id)
    assert final.status is ReplyStatus.APPROVED and final.reviewer_id in (
        r.w.owner.user,
        second_owner.user,
    )
    assert (
        results.count("ok") >= 1
    )  # the winner (and its own repeats); the other owner's attempts conflicted
    # the gate: the approved approval can be consumed exactly once, however many executors race
    got = threads(
        8,
        lambda i: stack.tasks_repo.consume_approval(
            principal_of(r.dispatcher), p.send_task_id, p.payload_digest
        ),
    )
    assert len([g for g in got if g is not None]) == 1


def test_concurrent_send_task_claims_and_outcome_recording_happen_once(stack: Stack) -> None:
    r = Rig(stack)
    r.complete_inbound()
    p = r.proposal()
    r.replies.approve(r.w.po, p.id, p.payload_digest)
    claims = threads(6, lambda i: stack.tasks.claim(principal_of(r.dispatcher), f"w{i}"))
    winners = [c for c in claims if c is not None]
    assert (
        len(winners) == 1 and winners[0].id == p.send_task_id
    )  # SKIP LOCKED: one worker gets the send task
    who = principal_of(r.dispatcher)
    claimed = winners[0]
    for step in stack.tasks.steps(who, p.send_task_id):
        stack.tasks.start_step(
            who, p.send_task_id, step.id, attempt=claimed.attempts, worker=claimed.claimed_by or "w"
        )
        stack.tasks.complete_step(
            who,
            p.send_task_id,
            step.id,
            attempt=claimed.attempts,
            worker=claimed.claimed_by or "w",
            output={"result": {"message_id": "<sent-1@agentmail.to>"}},
        )
    stack.tasks.complete(
        who,
        p.send_task_id,
        attempt=claimed.attempts,
        worker=claimed.claimed_by or "w",
        output={"ok": True},
    )
    counts = threads(6, lambda i: r.replies.sync(r.w.service))
    assert sum(counts) == 1  # the outcome is recorded once
    done = r.replies.get_proposal(r.w.po, p.id)
    assert (done.status, done.message_id, done.error_code) == (
        ReplyStatus.SENT,
        "<sent-1@agentmail.to>",
        None,
    ) and done.sent_at
    assert (
        r.w.stack.sql(
            r.w.owner,
            "UPDATE nexoro.reply_proposals SET status = 'failed' WHERE id = %s AND status IN ('pending','approved')",
            (p.id,),
        )
        == 0
    )  # final


def test_rp1_applies_defaults_guards_its_rollback_and_locks_the_content(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    assert (
        scalar(
            cluster,
            "SELECT relforcerowsecurity FROM pg_class WHERE oid = 'nexoro.reply_proposals'::regclass",
        )
        is True
    )
    for column in (
        "body",
        "recipient",
        "subject",
        "inbox_address",
        "payload_digest",
        "agent_id",
        "tenant_id",
        "send_task_id",
        "approval_id",
    ):
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.reply_proposals', %s, 'UPDATE')",
                [column],
            )
            is False
        ), column
    for column in (
        "status",
        "reviewer_id",
        "decided_at",
        "decision_reason",
        "error_code",
        "message_id",
        "sent_at",
    ):
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.reply_proposals', %s, 'UPDATE')",
                [column],
            )
            is True
        ), column
    assert (
        scalar(
            cluster, "SELECT has_table_privilege('nexoro_app', 'nexoro.reply_proposals', 'DELETE')"
        )
        is False
    )
    cluster.run_statements(rollback_statements(HEAD, "ib1_0001"))  # empty: allowed
    assert scalar(cluster, "SELECT to_regclass('nexoro.reply_proposals') IS NULL") is True
    cluster.migrate("ib1_0001", HEAD)
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'reply_proposals'",
        )
        > 20
    )


def test_an_uncertain_send_is_resolved_exactly_once_and_only_when_uncertain(stack: Stack) -> None:
    from app.comms.replies import NOT_SENT, UNCERTAIN

    r = Rig(stack)
    r.complete_inbound()
    p = r.proposal()
    r.replies.approve(r.w.po, p.id, p.payload_digest)
    repo = r.replies._repo
    assert (
        repo.resolve_uncertain(
            r.w.po, p.id, status=ReplyStatus.SENT, error_code=None, message_id="x", note=None
        )
        is None
    )  # not failed yet
    failed = repo.finish(
        r.w.po, p.id, status=ReplyStatus.FAILED, error_code=UNCERTAIN, message_id=None
    )
    assert failed is not None and [x.id for x in r.replies.list_uncertain(r.w.po)] == [p.id]
    results = threads(
        6,
        lambda i: repo.resolve_uncertain(
            r.w.po,
            p.id,
            status=ReplyStatus.FAILED,
            error_code=NOT_SENT,
            message_id=None,
            note=f"resolved by {i}",
        ),
    )
    assert len([x for x in results if x is not None]) == 1  # the compare-and-set has one winner
    done = r.replies.get_proposal(r.w.po, p.id)
    assert (done.status, done.error_code, done.sent_at) == (ReplyStatus.FAILED, NOT_SENT, None)
    assert (done.decision_reason or "").startswith("resolved by ")  # who resolved it is kept
    assert r.replies.list_uncertain(r.w.po) == []


def test_a_revision_is_a_new_proposal_chained_to_the_old_one_and_concurrent_revisions_collapse(
    stack: Stack,
) -> None:
    r, other = Rig(stack), Rig(stack)
    r.complete_inbound()
    p = r.proposal()
    old_approval = p.approval_id
    outcomes = threads(
        5,
        lambda i: _try(lambda: r.replies.revise(r.w.po, r.w.service, p.id, body=f"Edit {i % 2}")),
    )
    made = [x for x in outcomes if not isinstance(x, Exception)]
    assert made and len({x.id for x in made}) == 1 and len({x.body for x in made}) == 1
    new = made[0]
    assert new.origin_task_id == p.send_task_id and new.payload_digest != p.payload_digest
    assert len(r.replies.list_proposals(r.w.po)) == 2
    asked = stack.tasks_repo.list_approvals(r.w.po, status=None, task_id=new.send_task_id, limit=50)
    assert [x.payload_digest for x in asked] == [
        new.payload_digest
    ]  # no orphan approval on the shared task
    assert stack.tasks.get_approval(r.w.po, old_approval).status is ApprovalStatus.REJECTED
    review = r.replies.review(r.w.po, p.id)
    assert review.state == "SUPERSEDED" and review.superseded_by == new.id
    assert r.replies.review(r.w.po, new.id).previous_id == p.id
    with pytest.raises(ConflictError):
        r.replies.approve(r.w.po, p.id, p.payload_digest)
    with pytest.raises(ConflictError):
        r.replies.approve(r.w.po, new.id, p.payload_digest)  # the old hash covers nothing new
    assert r.replies.approve(r.w.po, new.id, new.payload_digest).status is ReplyStatus.APPROVED
    stored = {e.type.value: e for e in stack.tasks.events(r.w.po, new.send_task_id)}
    asked_event, decided_event = stored["approval.requested"], stored["approval.approved"]
    assert asked_event.data["edited_by"] == str(r.w.po.user_id) == str(decided_event.actor_id)
    assert asked_event.actor_id == r.w.service.principal.user_id != r.w.po.user_id  # the requester
    with pytest.raises(DbError):  # the record cannot be rewritten by the application
        stack.sql(
            r.w.owner,
            "UPDATE nexoro.task_events SET data = '{}' WHERE task_id = %s",
            (new.send_task_id,),
        )
    with pytest.raises(TenantNotFoundError):
        other.replies.revise(principal_of(other.w.owner), other.w.service, p.id, body="x")
    with pytest.raises(DbError):
        stack.sql(
            r.w.owner, "UPDATE nexoro.reply_proposals SET body = 'x' WHERE id = %s", (new.id,)
        )


def _try(call: Any) -> Any:
    try:
        return call()
    except Exception as e:  # noqa: BLE001 - the loser of a race is recorded, not raised
        return e
