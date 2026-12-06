# ruff: noqa: E501
"""Inbound email -> proposed reply -> human review -> exact approval -> separate send task -> send.
Real task engine, approval gate, executor, channel guard, sandbox and runner over in-memory stores and
a scripted AgentMail; only the model is scripted. No network, no real email."""

import json
import threading
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentUpdate
from app.agents.service import AgentService
from app.comms.inbound import InboundRouter
from app.comms.replies import SEND_TOOL, ReplyStatus
from app.connectors.models import InvokeRequest
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantRole
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelResponse, Usage
from app.llm.fake import ScriptedProvider
from app.skills.errors import ConflictError
from app.tasks.models import ApprovalStatus, TaskStatus
from tests.rbac_support import TENANT_A
from tests.sandbox_support import build_manager
from tests.test_agentmail import API, KEY, Mail
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER, principal

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
INBOX = "bot@agentmail.to"
PROPOSAL = "Hi Jane, thanks for reaching out. We will call you tomorrow at 10."
OWNER2 = principal(TENANT_A, TenantRole.OWNER, UUID("00000000-0000-4000-8000-0000000007a1"))
SEND_URL = f"{API}/inboxes/bot%40agentmail.to/messages/"  # a reply is POST .../messages/<id>/reply


def reply_model(text: str) -> ScriptedProvider:
    return ScriptedProvider(
        ModelResponse(
            text=text,
            stop_reason="end_turn",
            usage=Usage(input_tokens=5, output_tokens=5),
            model="m",
        )
    )


class Flow:
    def __init__(self, m: Mail, *, can_send: bool = True, skill: bool = True) -> None:
        self.m = m
        self.connection = m.connect()
        self.agent = m.agent(name="desk")
        m.inbox(INBOX)
        self.channel = m.channels.provision(
            OWNER, self.connection.id, "bot", "Bot", agent_id=self.agent, can_send=can_send
        )
        m.repo.add_grant(OWNER, self.connection.id, self.agent)
        self.skill = m.skill(self.agent, [SEND_TOOL]) if skill else None
        m.script(SEND_URL, {"message_id": "<sent-1@agentmail.to>", "thread_id": "th1"})
        self.service = m.service()
        self.router = InboundRouter(m.chan_repo, m.agents, m.tasks, ALIASES)
        self.n = 0

    def email(self, text: str = "Please call me", sender: str = "Jane <jane@example.com>") -> UUID:
        self.n += 1
        message = {
            "inbox_id": INBOX,
            "message_id": f"<m{self.n}@x>",
            "thread_id": f"t{self.n}",
            "from": sender,
            "to": [INBOX],
            "subject": "Hello",
            "text": text,
            "timestamp": "2026-11-17T11:59:00Z",
        }
        headers, body = self.m.delivery(
            self.connection.id, INBOX, event_id=f"evt-{self.n}", message=message
        )
        result = self.m.inbound.ingest(self.service, self.connection.id, headers, body)
        assert result.event_id is not None
        self.router.process(self.service, result.event_id)
        return result.event_id

    def runner(self, provider: ScriptedProvider | None = None) -> TaskRunner:
        sandbox, executor = build_manager(self.m)
        return TaskRunner(self.m.tasks, executor, sandbox, model=provider)

    def run_all(self, text: str = PROPOSAL, passes: int = 8) -> None:
        """The dispatcher (a MEMBER): runs whatever is queued until idle."""
        runner = self.runner(reply_model(text))
        for _ in range(passes):
            if runner.run_once(MEMBER, "dispatcher").outcome == "idle":
                break

    def proposal(self) -> Any:
        [p] = self.m.reply_repo.list_replies(self.service.principal, None, 10)
        return p

    def sends(self) -> list[Any]:
        return [r for r in self.m.api.requests if str(r.url).endswith("/reply")]


@pytest.fixture
def m() -> Mail:
    return Mail()


@pytest.fixture
def f(m: Mail) -> Flow:
    return Flow(m)


def proposed(f: Flow) -> Any:
    """Email in, agent proposes, the platform makes it reviewable."""
    f.email()
    f.run_all()
    assert len(f.m.replies.collect(f.service)) == 1
    return f.proposal()


# ---------------------------------------------------------------- proposal creation


def test_a_proposed_reply_is_persisted_with_the_exact_message_and_its_provenance(f: Flow) -> None:
    event_id = f.email("Please call me back about the order")
    f.run_all()
    [made] = f.m.replies.collect(f.service)
    p = f.proposal()
    assert made.id == p.id and p.status is ReplyStatus.PENDING and p.blocked_reason is None
    assert (p.recipient, p.subject, p.body) == ("jane@example.com", "Re: Hello", PROPOSAL)
    assert (p.inbox_address, p.agent_id, p.channel_id, p.event_id) == (
        INBOX,
        f.agent,
        f.channel.id,
        event_id,
    )
    assert p.tenant_id == TENANT_A and p.reviewer_id is None and p.decided_at is None
    origin = f.m.tasks.get(MEMBER, p.origin_task_id)
    assert (
        origin.input["inbound"]["event_id"] == str(event_id) and origin.tool_scope == []
    )  # the inbound task still has no tools
    send = f.m.tasks.get(MEMBER, p.send_task_id)
    assert (
        send.tool_scope == [SEND_TOOL]
        and send.agent_id == f.agent
        and send.input["reply"]["proposal_id"] == str(p.id)
    )
    [step] = f.m.tasks.steps(MEMBER, send.id)
    assert step.input["tool_call"]["input"] == {
        "to": ["jane@example.com"],
        "subject": "Re: Hello",
        "text": PROPOSAL,
        "channel": INBOX,
        "reply_to": "<m1@x>",  # the original message: the reply stays in its conversation
    }
    [approval] = f.m.tasks.list_approvals(MEMBER, task_id=send.id)
    assert (
        approval.status is ApprovalStatus.PENDING
        and approval.payload_digest == p.payload_digest
        and approval.id == p.approval_id
    )
    assert (
        approval.requested_by == f.service.user_id and approval.payload["inbox_id"] == INBOX
    )  # asked by the platform, never by a model
    assert f.sends() == []


def test_collecting_is_idempotent_and_creates_one_send_task_per_proposal(f: Flow) -> None:
    f.email()
    f.run_all()
    results = []

    def collect() -> None:
        results.append(len(f.m.replies.collect(f.service)))

    threads = [threading.Thread(target=collect) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(f.m.reply_repo.list_replies(f.service.principal, None, 10)) == 1
    assert [t for t in f.m.tasks.list_tasks(MEMBER, limit=50) if "reply" in t.input].__len__() == 1
    assert f.m.replies.collect(f.service) == []


def test_unsendable_or_unreviewable_proposals_are_blocked_or_not_created(m: Mail) -> None:
    for kwargs, reason in (
        ({"can_send": False}, "send_not_permitted"),
        ({"skill": False}, "agent_lacks_send_skill"),
    ):
        local = Mail()
        flow = Flow(local, **kwargs)
        flow.email()
        flow.run_all()
        [p] = local.replies.collect(flow.service)
        assert p.blocked_reason == reason and p.send_task_id is None and p.approval_id is None
        with pytest.raises(ConflictError):  # visible to a reviewer, but there is nothing to approve
            local.replies.approve(OWNER, p.id, "0" * 64)
    nobody = Flow(Mail())
    nobody.email(sender="not an address")  # no valid recipient: nothing a person could send
    nobody.run_all()
    assert nobody.m.replies.collect(nobody.service) == []


# ---------------------------------------------------------------- nothing is sent without a human


def test_the_send_task_pauses_at_the_gate_and_never_sends_before_approval(f: Flow) -> None:
    p = proposed(f)
    f.run_all()  # the dispatcher runs the send task
    assert f.sends() == []
    task = f.m.tasks.get(MEMBER, p.send_task_id)
    assert task.status is TaskStatus.AWAITING_APPROVAL
    assert f.m.replies.sync(f.service) == 0 and f.proposal().status is ReplyStatus.PENDING
    [approval] = f.m.tasks.list_approvals(MEMBER, task_id=p.send_task_id)
    assert approval.status is ApprovalStatus.PENDING and approval.consumed_at is None


def test_a_human_owner_approves_the_exact_message_and_exactly_one_email_is_sent(f: Flow) -> None:
    p = proposed(f)
    f.run_all()
    approved = f.m.replies.approve(OWNER, p.id, p.payload_digest)
    assert (approved.status, approved.reviewer_id) == (
        ReplyStatus.APPROVED,
        OWNER.user_id,
    ) and approved.decided_at is not None
    assert f.sends() == []  # approval alone sends nothing: the task still has to run
    f.run_all()
    [sent] = f.sends()
    body = json.loads(sent.content)
    assert body == {"text": PROPOSAL}  # AgentMail's reply endpoint sends to the original sender
    assert str(sent.url).endswith("/messages/%3Cm1%40x%3E/reply")  # in the original conversation
    assert (
        KEY not in sent.content.decode() and sent.headers["authorization"] == f"Bearer {KEY}"
    )  # the key only ever travels as a header
    assert f.m.replies.sync(f.service) == 1
    done = f.proposal()
    assert (done.status, done.message_id, done.error_code) == (
        ReplyStatus.SENT,
        "<sent-1@agentmail.to>",
        None,
    ) and done.sent_at is not None
    f.run_all()
    assert (
        len(f.sends()) == 1
    )  # a re-run changes nothing: the task completed, the approval was consumed
    assert f.m.replies.sync(f.service) == 0
    assert (
        f.m.replies.approve(OWNER, p.id, p.payload_digest).status is ReplyStatus.SENT
    )  # the same reviewer asking again
    executions = [
        (e.tool_id, e.status.value, e.agent_id, e.task_id)
        for e in f.m.repo._executions
        if e.status.value == "succeeded"
    ]
    assert executions == [
        (SEND_TOOL, "succeeded", f.agent, p.send_task_id)
    ]  # attributed and recorded


def test_rejecting_sends_nothing_and_records_the_reviewer(f: Flow) -> None:
    p = proposed(f)
    rejected = f.m.replies.reject(OWNER, p.id, "wrong tone")
    assert (rejected.status, rejected.reviewer_id, rejected.decision_reason) == (
        ReplyStatus.REJECTED,
        OWNER.user_id,
        "wrong tone",
    )
    f.run_all()
    assert f.sends() == [] and f.m.tasks.get(MEMBER, p.send_task_id).status is TaskStatus.FAILED
    with pytest.raises(ConflictError):  # a rejected message can never be approved afterwards
        f.m.replies.approve(OWNER, p.id, p.payload_digest)
    assert f.m.replies.sync(f.service) == 0 and f.proposal().status is ReplyStatus.REJECTED


# ---------------------------------------------------------------- who may decide


def test_only_a_human_owner_of_the_tenant_can_approve_or_reject(f: Flow) -> None:
    p = proposed(f)
    for who in (
        MEMBER,
        VIEWER,
        f.service.principal,
    ):  # a member (the dispatcher's role), a viewer, the service identity
        with pytest.raises(PermissionDeniedError):
            f.m.replies.approve(who, p.id, p.payload_digest)
        with pytest.raises(PermissionDeniedError):
            f.m.replies.reject(who, p.id)
    with pytest.raises(PermissionDeniedError):
        f.m.replies.list_proposals(VIEWER)
    assert [r.id for r in f.m.replies.list_proposals(MEMBER)] == [
        p.id
    ]  # members can inspect the complete message
    assert f.m.replies.get_proposal(MEMBER, p.id).body == PROPOSAL
    with pytest.raises(TenantNotFoundError):  # another tenant's owner cannot even see it
        f.m.replies.approve(OWNER_B, p.id, p.payload_digest)
    with pytest.raises(TenantNotFoundError):
        f.m.replies.get_proposal(OWNER_B, p.id)
    assert f.m.replies.list_proposals(OWNER_B) == [] and f.proposal().status is ReplyStatus.PENDING


def test_the_agent_cannot_approve_or_send_by_itself(f: Flow) -> None:
    p = proposed(f)
    # the agent's own executor call for the exact payload finds only a pending approval
    out = f.m.executor.invoke(
        MEMBER,
        InvokeRequest(
            tool_id=SEND_TOOL,
            connection_id=f.connection.id,
            agent_id=f.agent,
            skill_id=f.skill or UUID(int=0),
            task_id=p.send_task_id,
            input={
                "to": ["jane@example.com"],
                "subject": "Re: Hello",
                "text": PROPOSAL,
                "channel": INBOX,
            },
        ),
    )
    assert (
        out.execution.status.value == "denied" and out.execution.error_code == "approval_required"
    )
    # an agent holds no approval tool and a task cannot decide its own approval
    assert f.sends() == []


# ---------------------------------------------------------------- the approval is for this message only


def test_a_changed_message_or_another_proposals_digest_approves_nothing(f: Flow) -> None:
    p = proposed(f)
    f.email("Second question")
    f.run_all("A different reply for the second customer.")
    f.m.replies.collect(f.service)
    both = f.m.reply_repo.list_replies(f.service.principal, None, 10)
    first = next(r for r in both if r.body == PROPOSAL)
    second = next(r for r in both if r.body != PROPOSAL)
    assert first.payload_digest != second.payload_digest and first.id == p.id
    assert first.payload_digest and second.payload_digest and second.send_task_id
    with pytest.raises(ConflictError):  # the digest of a different message
        f.m.replies.approve(OWNER, first.id, second.payload_digest)
    with pytest.raises(ConflictError):
        f.m.replies.approve(OWNER, first.id, "0" * 64)
    f.m.replies.approve(OWNER, first.id, first.payload_digest)
    f.run_all()
    assert (
        len(f.sends()) == 1 and json.loads(f.sends()[0].content)["text"] == PROPOSAL
    )  # only the first message
    assert (
        f.m.tasks.get(MEMBER, second.send_task_id).status is TaskStatus.AWAITING_APPROVAL
    )  # the second is still waiting


def test_an_edited_payload_at_execution_is_not_covered_by_the_approval(f: Flow) -> None:
    p = proposed(f)
    f.m.replies.approve(OWNER, p.id, p.payload_digest)
    tampered = f.m.executor.invoke(
        MEMBER,
        InvokeRequest(
            tool_id=SEND_TOOL,
            connection_id=f.connection.id,
            agent_id=f.agent,
            skill_id=f.skill or UUID(int=0),
            task_id=p.send_task_id,
            input={
                "to": ["attacker@evil.example"],
                "subject": "Re: Hello",
                "text": PROPOSAL,
                "channel": INBOX,
            },
        ),
    )
    assert (
        tampered.execution.status.value == "denied"
        and tampered.execution.error_code == "approval_required"
    )  # a NEW approval, nobody gave it
    assert f.sends() == []
    f.run_all()  # the untampered task still sends the original, once
    assert [json.loads(r.content) for r in f.sends()] == [{"text": PROPOSAL}]


# ---------------------------------------------------------------- lifecycle and permissions at execution time


def test_a_disabled_or_retired_agent_cannot_have_its_reply_approved_or_sent(f: Flow) -> None:
    p = proposed(f)
    svc = AgentService(f.m.agents)
    svc.update(OWNER, f.agent, AgentUpdate(enabled=False))
    with pytest.raises(ConflictError):
        f.m.replies.approve(OWNER, p.id, p.payload_digest)  # approval time
    svc.update(OWNER, f.agent, AgentUpdate(enabled=True))
    f.m.replies.approve(OWNER, p.id, p.payload_digest)
    svc.update(OWNER, f.agent, AgentUpdate(enabled=False))  # disabled again BEFORE the send runs
    f.run_all()
    assert f.sends() == []  # execution time
    f.m.replies.sync(f.service)
    assert f.proposal().status is ReplyStatus.FAILED and f.proposal().error_code is not None


def test_channel_permissions_are_rechecked_when_the_send_task_runs(f: Flow) -> None:
    p = proposed(f)
    f.m.replies.approve(OWNER, p.id, p.payload_digest)
    f.m.channels.set_send_permission(OWNER, f.channel.id, f.agent, False)  # revoked after approval
    f.run_all()
    assert f.sends() == []
    f.m.replies.sync(f.service)
    assert f.proposal().status is ReplyStatus.FAILED
    other = Flow(Mail())
    q = proposed(other)
    other.m.replies.approve(OWNER, q.id, q.payload_digest)
    other.m.channels.deactivate(OWNER, other.channel.id)  # the inbox itself is switched off
    other.run_all()
    assert other.sends() == []


# ---------------------------------------------------------------- duplicates, retries, failures


def test_concurrent_approvals_and_concurrent_runners_send_exactly_once(f: Flow) -> None:
    p = proposed(f)
    f.run_all()
    outcomes: list[str] = []

    def approve(who: Any) -> None:
        try:
            f.m.replies.approve(who, p.id, p.payload_digest)
            outcomes.append("ok")
        except ConflictError:
            outcomes.append("conflict")

    threads = [
        threading.Thread(target=approve, args=(OWNER if i % 2 else OWNER2,)) for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert f.proposal().status is ReplyStatus.APPROVED and "ok" in outcomes
    assert f.proposal().reviewer_id in (
        OWNER.user_id,
        OWNER2.user_id,
    )  # one reviewer won; the other's attempts conflicted
    runners = [threading.Thread(target=f.run_all) for _ in range(4)]
    for t in runners:
        t.start()
    for t in runners:
        t.join()
    assert len(f.sends()) == 1
    assert f.m.replies.sync(f.service) == 1 and f.m.replies.sync(f.service) == 0


def test_a_provider_failure_is_recorded_with_a_fixed_code_and_never_resent(f: Flow) -> None:
    p = proposed(f)
    f.m.replies.approve(OWNER, p.id, p.payload_digest)
    f.m.script(SEND_URL, {"detail": f"LEAK {KEY} and the whole body"}, 503)
    f.run_all()
    assert len(f.sends()) == 1  # attempted once
    f.m.replies.sync(f.service)
    failed = f.proposal()
    assert failed.status is ReplyStatus.FAILED and failed.error_code is not None
    assert KEY not in failed.model_dump_json() and "LEAK" not in failed.model_dump_json()
    f.run_all()
    assert (
        len(f.sends()) == 1
    )  # no automatic resend: the approval was consumed and the task is finished
    assert f.m.tasks.get(MEMBER, p.send_task_id).status is TaskStatus.FAILED


def test_proposals_of_one_tenant_are_invisible_to_the_other_tenants_platform_identity(
    m: Mail,
) -> None:
    f = Flow(m)
    proposed(f)
    other = m.service(__import__("tests.rbac_support", fromlist=["TENANT_B"]).TENANT_B)
    assert (
        m.replies.collect(other) == []
        and m.reply_repo.list_replies(other.principal, None, 10) == []
    )
    assert m.replies.sync(other) == 0


# ---------------------------------------------------------------- HTTP surface


def test_http_review_actions_follow_the_roles_and_the_digest_the_reviewer_was_shown(
    m: Mail,
) -> None:
    from tests.test_channels_identity import Http

    f = Flow(m)
    http = Http(m)
    http.w.app.state.reply_repository = m.reply_repo
    p = proposed(f)
    path = f"/replies/{p.id}"
    assert http.send("GET", "/replies", "viewer_a").status_code == 403
    listed = http.send("GET", "/replies", "member_a").json()
    assert [r["id"] for r in listed] == [str(p.id)]
    shown = http.send("GET", path, "member_a").json()
    assert (shown["recipient"], shown["subject"], shown["body"], shown["inbox_address"]) == (
        "jane@example.com",
        "Re: Hello",
        PROPOSAL,
        INBOX,
    )
    ok = {"payload_digest": shown["payload_digest"]}
    assert (
        http.send("POST", path + "/approve", "member_a", ok).status_code == 403
    )  # a member inspects, an owner decides
    assert http.send("POST", path + "/approve", None, ok).status_code == 401
    assert (
        http.send("POST", path + "/approve", "owner_a", {"payload_digest": "f" * 64}).status_code
        == 409
    )  # not the message that was shown
    assert (
        http.send("POST", path + "/approve", "owner_a", {"payload_digest": "nope"}).status_code
        == 422
    )
    assert http.send(
        "GET",
        path,
        "owner_a",
        tenant=__import__("tests.rbac_support", fromlist=["TENANT_B"]).TENANT_B,
    ).status_code in (403, 404)
    approved = http.send("POST", path + "/approve", "owner_a", ok)
    assert (
        approved.status_code == 200
        and approved.json()["status"] == "approved"
        and approved.json()["reviewer_id"]
    )
    assert "authorization" not in approved.text.lower() and KEY not in approved.text
    f.run_all()
    assert len(f.sends()) == 1
    m.replies.sync(f.service)
    assert http.send("GET", path, "owner_a").json()["status"] == "sent"
    assert (
        http.send("POST", path + "/reject", "owner_a", {"reason": "late"}).status_code == 409
    )  # final


def test_http_the_review_view_shows_the_exact_message_what_it_answers_and_a_plain_state(
    m: Mail,
) -> None:
    from tests.rbac_support import TENANT_B
    from tests.test_channels_identity import Http

    f = Flow(m)
    http = Http(m)
    http.w.app.state.reply_repository = m.reply_repo
    p = proposed(f)
    path = f"/replies/{p.id}/review"
    assert http.send("GET", path, "viewer_a").status_code == 403
    assert http.send("GET", path, None).status_code == 401
    assert http.send("GET", path, "owner_a", tenant=TENANT_B).status_code in (403, 404)
    shown = http.send("GET", path, "member_a").json()
    assert (
        shown["proposal"]["recipient"],
        shown["proposal"]["body"],
        shown["inbound"]["sender"],
        shown["state"],
    ) == ("jane@example.com", PROPOSAL, "Jane <jane@example.com>", "PENDING_REVIEW")
    assert (
        shown["version"] == p.payload_digest[:12]
        and shown["thread_changed"] is False
        and shown["expires_at"]
    )


def test_the_general_approval_route_cannot_approve_an_email_past_its_review_checks(m: Mail) -> None:
    from tests.test_channels_identity import Http

    f = Flow(m)
    http = Http(m)
    http.w.app.state.reply_repository = m.reply_repo
    p = proposed(f)
    path = f"/approvals/{p.approval_id}"
    body = {"payload_digest": p.payload_digest}
    assert http.send("POST", path + "/approve", "member_a", body).status_code == 403
    assert http.send("POST", path + "/approve", "owner_a", body).status_code == 409
    assert m.tasks.get_approval(OWNER, p.approval_id).status.value == "pending"
    f.run_all()
    assert f.sends() == []
    approved = http.send("POST", f"/replies/{p.id}/approve", "owner_a", body)
    assert approved.status_code == 200  # the email's own review still decides it
    f.run_all()
    assert len(f.sends()) == 1
