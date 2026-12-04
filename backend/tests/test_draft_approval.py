# ruff: noqa: E501, S101
"""S4-T13, offline: an Agent Identity DRAFT becomes one immutable, reviewable snapshot; a human owner approves or rejects
that exact content; a SEPARATE send task sends it exactly once through the existing approval gate. The real planner, task
service, executor, approval gate, channel guard, reply repository and task runner are used over in-memory stores and a
scripted provider transport. Nothing here reaches a mailbox, a model or a real email."""

import hashlib
import json
import threading
from datetime import timedelta
from typing import Any

import pytest

from app.comms.replies import UNCERTAIN, ReplyService, ReplyStatus
from app.connectors.agentidentity import SEND
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError
from app.tasks.models import ApprovalStatus, TaskAssign, TaskStatus
from tests.inbound_support import SERVICE_A
from tests.rbac_support import TENANT_A
from tests.test_agentidentity import AID, MAIL, MESSAGE
from tests.test_agentidentity_draft import CREATED, DRAFTS, run
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER
from tests.test_draft_planner import planner, rig, tasks_of

SENT = {"id": "sent_1", "thread_id": "th_1", "status": "sent", "folder": "sent"}


class Flow:
    """A Research Agent whose draft has been made, with the platform's service identity (a viewer)."""

    def __init__(self, m: AID, *, can_send: bool = True, draft: bool = True) -> None:
        self.m = m
        self.connection, self.agent, self.box = rig(m)
        m.skill(
            self.agent, [SEND]
        )  # the agent also holds the send skill (a separate, reviewed permission)
        if can_send:
            m.channels.set_send_permission(OWNER, self.box.id, self.agent, True)
        m.script(f"{MAIL}/send", SENT, 202)
        m.script(DRAFTS, CREATED, 201)
        m.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})
        self.svc = m.directory.service(TENANT_A, SERVICE_A)
        self.replies = ReplyService(
            m.reply_repo,
            m.chan_repo,
            m.agents,
            m.tasks,
            m.task_repo,
            m.skills,
            m.registry,
            connectors=m.repo,
        )
        m.channels.pull_for_service(self.svc, self.box.id)
        planner(m).sweep(self.svc.principal, ignore_backoff=False, service=self.svc)
        if draft:
            [task] = tasks_of(m)
            m.tasks.assign(
                OWNER, task.id, TaskAssign(agent_id=self.agent)
            )  # the human decision to draft
            run(m)  # the draft task makes ONE unsent provider draft

    def proposal(self) -> Any:
        [p] = self.m.reply_repo.list_replies(self.svc.principal, None, 10)
        return p

    def proposed(self) -> Any:
        assert len(self.replies.collect(self.svc)) == 1
        return self.proposal()

    def sends(self) -> list[Any]:
        return self.m.requests("/send", "POST")

    def drafted(self) -> dict[str, Any]:
        [call] = self.m.requests("/drafts", "POST")
        return json.loads(call.content)


@pytest.fixture
def m() -> AID:
    return AID()


@pytest.fixture
def f(m: AID) -> Flow:
    return Flow(m)


# ---------------------------------------------------------------- the draft becomes one immutable, reviewable snapshot


def test_a_generated_draft_stays_unsent_and_becomes_exactly_one_immutable_snapshot(f: Flow) -> None:
    drafted = f.drafted()
    assert f.sends() == []  # a draft alone never sends
    p = f.proposed()
    assert (p.recipient, p.subject, p.body) == (
        drafted["to"][0],
        drafted["subject"],
        drafted["text"],
    )  # exactly what the provider got
    assert p.status is ReplyStatus.PENDING and p.payload_digest and p.send_task_id and p.approval_id
    assert (
        f.replies.collect(f.svc) == []
        and len(f.m.reply_repo.list_replies(f.svc.principal, None, 10)) == 1
    )  # idempotent
    assert f.sends() == []  # a proposal alone sends nothing


def test_the_routers_collect_does_not_turn_the_draft_task_into_a_second_wrong_proposal(
    f: Flow,
) -> None:
    f.proposed()
    [only] = f.m.reply_repo.list_replies(f.svc.principal, None, 10)
    assert (
        "unsent draft" not in only.body and "Nothing was sent" not in only.body
    )  # not the model's closing summary


def test_the_review_shows_the_exact_email_the_thread_and_the_version(f: Flow) -> None:
    p = f.proposed()
    review = f.replies.review(OWNER, p.id)
    assert review.proposal.id == p.id and review.version == p.payload_digest[:12]
    assert (review.inbound.sender, review.inbound.thread_id) == (
        f.m.channels.events(OWNER, f.box.id)[0].sender,
        f.m.channels.events(OWNER, f.box.id)[0].thread_id,
    )
    assert (
        review.state == "PENDING_REVIEW"
        and review.thread_changed is False
        and review.expires_at is not None
    )


# ---------------------------------------------------------------- rejection and approval


def test_the_send_task_waits_for_a_human_and_nothing_is_sent_before_approval(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    assert f.sends() == []
    assert f.m.tasks.get(MEMBER, p.send_task_id).status is TaskStatus.AWAITING_APPROVAL
    with pytest.raises(PermissionDeniedError):
        f.replies.approve(
            MEMBER, p.id, p.payload_digest
        )  # an agent-side or member principal is not the human owner


def test_rejecting_sends_nothing_ever_and_is_terminal(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    rejected = f.replies.reject(OWNER, p.id, "not what I want to say")
    assert (rejected.status, rejected.reviewer_id) == (ReplyStatus.REJECTED, OWNER.user_id)
    run(f.m)
    run(f.m)
    assert f.sends() == [] and f.m.tasks.get(MEMBER, p.send_task_id).status is TaskStatus.FAILED
    assert f.replies.sync(f.svc) == 0 and f.proposal().status is ReplyStatus.REJECTED
    with pytest.raises(ConflictError):
        f.replies.approve(
            OWNER, p.id, p.payload_digest
        )  # a rejected revision can never be approved


def test_a_human_owner_approves_the_exact_snapshot_and_exactly_one_email_is_sent(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    approved = f.replies.approve(OWNER, p.id, p.payload_digest)
    assert (approved.status, approved.reviewer_id) == (
        ReplyStatus.APPROVED,
        OWNER.user_id,
    ) and f.sends() == []  # approval alone sends nothing
    run(f.m)
    [sent] = f.sends()
    body = json.loads(sent.content)
    event = f.m.channels.events(OWNER, f.box.id)[0]
    assert body == {
        "to": [p.recipient],
        "subject": p.subject,
        "text": p.body,
        "in_reply_to_message_id": event.message_id,
    }
    expected_key = (
        "nx-"
        + hashlib.sha256(
            json.dumps([f.box.external_id, body], sort_keys=True).encode()
        ).hexdigest()[:40]
    )
    assert (
        sent.headers["idempotency-key"] == expected_key
    )  # stable: the same approved payload always carries the same key
    assert f.replies.sync(f.svc) == 1
    done = f.proposal()
    assert (done.status, done.message_id, done.error_code) == (
        ReplyStatus.SENT,
        "sent_1",
        None,
    ) and done.sent_at is not None
    run(f.m)
    assert (
        len(f.sends()) == 1 and f.replies.sync(f.svc) == 0
    )  # a re-run or a duplicate request changes nothing
    assert (
        f.replies.approve(OWNER, p.id, p.payload_digest).status is ReplyStatus.SENT
    )  # the same reviewer asking again
    approval = f.m.tasks.get_approval(OWNER, p.approval_id)
    assert approval.status is ApprovalStatus.CONSUMED


def test_a_changed_message_or_a_wrong_digest_approves_nothing(f: Flow) -> None:
    p = f.proposed()
    with pytest.raises(ConflictError):
        f.replies.approve(OWNER, p.id, "0" * 64)  # a decision about some other message
    run(f.m)
    assert f.sends() == [] and f.proposal().status is ReplyStatus.PENDING


def test_the_approval_lives_24_hours_and_an_expired_one_cannot_send(f: Flow) -> None:
    p = f.proposed()
    approval = f.m.tasks.get_approval(OWNER, p.approval_id)
    assert approval.expires_at - approval.created_at == timedelta(hours=24)
    run(f.m)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    f.m.clock.advance(seconds=25 * 3600)
    run(f.m)  # a dispatcher pass: the lapsed approval is settled, the send is NOT made
    assert f.sends() == []
    review = f.replies.review(OWNER, p.id)
    assert review.state == "EXPIRED"
    with pytest.raises(ConflictError):
        f.replies.approve(OWNER, p.id, p.payload_digest)  # an old decision authorizes nothing now
    run(f.m)
    assert f.sends() == [] and f.proposal().status is not ReplyStatus.SENT


def test_only_the_tenants_human_owner_decides_and_another_tenant_sees_nothing(f: Flow) -> None:
    p = f.proposed()
    for who in (VIEWER, MEMBER):
        with pytest.raises(PermissionDeniedError):
            f.replies.approve(who, p.id, p.payload_digest)
        with pytest.raises(PermissionDeniedError):
            f.replies.reject(who, p.id)
    with pytest.raises(TenantNotFoundError):
        f.replies.approve(
            OWNER_B, p.id, p.payload_digest
        )  # another tenant: the proposal does not exist for it
    with pytest.raises(TenantNotFoundError):
        f.replies.review(OWNER_B, p.id)
    run(f.m)
    assert f.sends() == []


def test_sending_is_off_until_a_person_enables_it_and_the_proposal_says_so(m: AID) -> None:
    f = Flow(m, can_send=False)
    assert len(f.replies.collect(f.svc)) == 1
    p = f.proposal()
    assert (
        p.blocked_reason == "send_not_permitted"
        and p.send_task_id is None
        and p.approval_id is None
    )
    with pytest.raises(ConflictError):
        f.replies.approve(OWNER, p.id, p.payload_digest or "0" * 64)
    run(m)
    assert f.sends() == []


def test_switching_sending_off_after_the_approval_still_stops_the_send_at_execution(m: AID) -> None:
    f = Flow(m)
    p = f.proposed()
    run(m)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    m.channels.set_send_permission(
        OWNER, f.box.id, f.agent, False
    )  # the window closes before the worker runs
    run(m)
    assert f.sends() == []
    f.replies.sync(f.svc)
    assert (f.proposal().status, f.proposal().error_code) == (
        ReplyStatus.FAILED,
        "send_not_permitted",
    )


def test_a_newer_message_in_the_thread_stops_the_approval(f: Flow, m: AID) -> None:
    p = f.proposed()
    first = m.channels.events(OWNER, f.box.id)[0]
    newer = {**MESSAGE, "id": "msg_2", "created_at": "2026-11-18T09:00:00Z"}  # same thread, later
    m.script(f"{MAIL}/messages", {"items": [MESSAGE, newer], "next_cursor": None})
    m.clock.advance(seconds=60)
    m.channels.pull_for_service(f.svc, f.box.id)
    assert {e.thread_id for e in m.channels.events(OWNER, f.box.id)} == {first.thread_id}
    review = f.replies.review(OWNER, p.id)
    assert review.thread_changed is True and review.state == "PENDING_REVIEW"
    with pytest.raises(ConflictError):
        f.replies.approve(OWNER, p.id, p.payload_digest)  # the human must look again
    run(m)
    assert f.sends() == []


# ---------------------------------------------------------------- duplicates, concurrency, crashes


def test_two_workers_and_two_approvals_at_once_send_exactly_one_email(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    results: list[Any] = []

    def approve() -> None:
        results.append(f.replies.approve(OWNER, p.id, p.payload_digest).status)

    threads = [threading.Thread(target=approve) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert set(results) == {ReplyStatus.APPROVED}
    workers = [threading.Thread(target=lambda: run(f.m)) for _ in range(3)]
    [t.start() for t in workers]
    [t.join(30) for t in workers]
    assert len(f.sends()) == 1  # one claim wins; the rest find nothing to send


def test_a_crash_after_the_provider_accepted_is_never_resent_and_waits_for_a_person(
    f: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = f.proposed()
    run(f.m)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    real = f.m.repo.insert_execution

    def crash(principal: Any, new: Any) -> Any:
        if new.tool_id == SEND:  # the provider call has happened; Nexoro dies before recording it
            raise RuntimeError("process died")
        return real(principal, new)

    monkeypatch.setattr(f.m.repo, "insert_execution", crash)
    try:
        run(f.m)
    except RuntimeError:
        pass  # the worker process "died"
    assert len(f.sends()) == 1  # the provider accepted the one email
    monkeypatch.setattr(f.m.repo, "insert_execution", real)
    f.m.clock.advance(seconds=3600)
    for _ in range(3):
        run(f.m)  # recovery passes: lease expiry, retries
        f.replies.sync(f.svc)
        f.replies.collect(f.svc)
    assert len(f.sends()) == 1  # never blindly resent
    done = f.proposal()
    assert (done.status, done.error_code) == (ReplyStatus.FAILED, UNCERTAIN)  # SEND_UNCERTAIN
    assert [x.id for x in f.replies.list_uncertain(OWNER)] == [done.id]
    assert (
        f.replies.approve(OWNER, p.id, p.payload_digest).status is ReplyStatus.FAILED
    )  # asking again re-approves nothing
    assert len(f.sends()) == 1
    resolved = f.replies.resolve(
        OWNER, p.id, delivered=True, message_id="sent_1"
    )  # a person checked the Sent folder
    assert resolved.status is ReplyStatus.SENT and len(f.sends()) == 1


def test_a_provider_that_refuses_is_recorded_without_a_resend(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    f.m.script(f"{MAIL}/send", {"error": {"code": "forbidden"}}, 403)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    run(f.m)
    run(f.m)
    assert len(f.sends()) == 1
    f.replies.sync(f.svc)
    assert (
        f.proposal().status is ReplyStatus.FAILED and f.proposal().error_code == "forbidden"
    )  # definitely not sent
