# ruff: noqa: E501, S101, F401, F811
"""S4-T15 against a LOCAL MOCK of AgentMail on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): one
inbound delivery to a task, the agent's proposed reply, the owner's approval and ONE outbound reply request, plus
duplicates, permission and tenant boundaries.

Production code: the AgentMail connector, connection service, webhook verification and ingest, inbound router, task
runner, sandbox manager, tool executor with the mailbox guard, reply service and the PostgreSQL repositories. Doubles:
AgentMail at the HTTP boundary (the existing ``Google``/``MockTransport``, injected through the connector's
``transport`` argument) and the model. Every test also runs under a guard that fails on the real transport and on any
socket connection off this machine, so no real provider call can happen. Nothing here proves live AgentMail behaviour."""

import json
import socket
from typing import Any
from urllib.parse import quote

import pytest
from httpx import Response

from app.comms.inbound import InboundRouter
from app.comms.replies import ReplyService, ReplyStatus
from app.comms.reply_postgres import PostgresReplyRepository
from app.comms.service import ChannelService, WebhookRejected
from app.connectors import agentmail
from app.connectors.executor import ToolExecutor
from app.connectors.http import UrllibTransport
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.execution.runner import TaskRunner
from app.sandbox.service import SandboxManager
from app.skills.models import SkillCreate
from tests.pg_support import principal_of
from tests.test_agentmail import API
from tests.test_connectors import CONTRACT
from tests.test_pg_agentmail import INBOX, KEY, Tenant
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401
from tests.test_reply_workflow import PROPOSAL, reply_model

pytestmark = pytest.mark.pgreal

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
SEND = "agentmail.send_message"
SENT_ID = "<sent-1@agentmail.to>"


@pytest.fixture(autouse=True)
def no_real_provider(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fail closed on the real HTTP transport and on any connection that leaves this machine."""
    attempts: list[str] = []

    def refuse_http(self: Any, method: str, url: str, **kw: Any) -> Any:
        attempts.append(url)
        raise AssertionError(f"real provider transport used: {method} {url}")

    real_connect = socket.socket.connect

    def local_only(self: socket.socket, address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else "127.0.0.1"
        if host not in ("127.0.0.1", "::1", "localhost"):
            attempts.append(str(host))
            raise AssertionError(f"connection off this machine refused: {host}")
        real_connect(self, address)

    monkeypatch.setattr(UrllibTransport, "request", refuse_http)
    monkeypatch.setattr(socket.socket, "connect", local_only)
    yield attempts  # type: ignore[misc]
    assert attempts == []


class Desk:
    """``Tenant`` (connection with a registered webhook, channel, viewer service identity) plus an assigned, send-permitted
    agent, its send skill, and the real router, reply service and worker over the same database."""

    def __init__(self, stack: Stack, grant: bool = True) -> None:
        self.stack = stack
        self.t = Tenant(stack)
        self.t.api.responses[f"{API}/inboxes/"] = Response(
            200, json={"message_id": SENT_ID, "thread_id": "t"}
        )
        self.agent = stack.agent(self.t.owner)
        self.t.channels.assign(self.t.po, self.t.channel.id, self.agent, can_send=True)
        if grant:
            self.t.svc.grant(self.t.po, self.t.connection.id, self.agent)
        skill = stack.skills.create_skill(
            self.t.po,
            SkillCreate(
                name="Mail",
                instructions="Handle mail.",
                required_tools=[{"name": SEND}],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        self.skill = skill.id
        stack.skills.assign(self.t.po, self.agent, skill.id, 1)
        channel_service = ChannelService(self.t.channels, self.t.svc, self.t.registry, stack.agents)
        self.executor = ToolExecutor(
            stack.connectors, self.t.registry, self.t.svc, stack.agents, stack.skills, stack.tasks_repo,
            sandboxes=stack.active, resource_guards={agentmail.CONNECTOR_ID: channel_service.guard},
        )  # fmt: skip
        sandbox = SandboxManager(
            stack.sandbox_repo, self.executor, stack.backend, registry=stack.active
        )
        self.runner = TaskRunner(stack.tasks, self.executor, sandbox, model=reply_model(PROPOSAL))
        self.router = InboundRouter(self.t.channels, stack.agents, stack.tasks, ALIASES)
        self.replies = ReplyService(
            PostgresReplyRepository(stack.engine, stack.signer), self.t.channels, stack.agents, stack.tasks,
            stack.tasks_repo, stack.skills, self.t.registry, connectors=stack.connectors,
        )  # fmt: skip
        self.dispatcher = principal_of(stack.member(self.t.owner.tenant, role="member"))

    def receive(self, event: str) -> Any:
        return self.t.inbound.ingest(self.t.service, self.t.connection.id, *self.t.delivery(event))

    def route(self) -> list[Any]:
        return self.router.sweep(self.t.service, 20, worker="s4t15-router")

    def work(self) -> None:
        for _ in range(10):
            if self.runner.run_once(self.dispatcher, "s4t15-worker").outcome == "idle":
                return

    def posts(self) -> list[Any]:
        """Requests that would send mail."""
        return [r for r in self.t.api.requests if r.method == "POST" and "/inboxes/" in r.url.path]

    def tasks(self) -> list[Any]:
        return self.stack.tasks.list_tasks(self.t.po, limit=100)


def test_mock_inbound_becomes_one_task_and_one_approved_reply_is_sent_once(stack: Stack) -> None:
    d = Desk(stack)
    assert d.receive("evt-1").status == "stored"
    [routed] = d.route()
    assert routed.task_id is not None
    task = stack.tasks.get(d.t.po, routed.task_id)
    assert (
        task.agent_id == d.agent and task.tool_scope == []
    )  # the mail is untrusted: its task gets no tool
    d.work()
    [proposal] = d.replies.collect(d.t.service)
    assert (
        proposal.recipient,
        proposal.subject,
        proposal.body,
        proposal.inbox_address,
        proposal.status,
        proposal.blocked_reason,
    ) == (
        "jane@example.com",
        "Re: Hello",
        PROPOSAL,
        INBOX,
        ReplyStatus.PENDING,
        None,
    )
    d.work()
    assert d.posts() == []  # nothing is sent without the owner's approval
    with pytest.raises(PermissionDeniedError):
        d.replies.approve(d.dispatcher, proposal.id, proposal.payload_digest or "")
    d.replies.approve(d.t.po, proposal.id, proposal.payload_digest or "")
    d.work()
    d.replies.sync(d.t.service)
    [sent] = d.posts()  # the outbound request, exactly as formed
    assert (
        sent.url.raw_path.decode()
        == f"/v0/inboxes/{quote(INBOX, safe='')}/messages/{quote('<evt-1@x>', safe='')}/reply"
    )
    assert str(sent.url).startswith(agentmail.API)
    assert json.loads(sent.content) == {"text": PROPOSAL}
    assert (
        sent.headers["authorization"] == f"Bearer {KEY}"
        and sent.headers["content-type"] == "application/json"
    )
    done = d.replies.get_proposal(d.t.po, proposal.id)
    assert (done.status, done.message_id) == (ReplyStatus.SENT, SENT_ID)
    d.work()
    d.replies.sync(d.t.service)
    assert len(d.posts()) == 1  # an approval is single use


def test_mock_a_redelivery_makes_no_second_task_proposal_or_send(stack: Stack) -> None:
    d = Desk(stack)
    d.receive("evt-1")
    d.route()
    d.work()
    [proposal] = d.replies.collect(d.t.service)
    d.replies.approve(d.t.po, proposal.id, proposal.payload_digest or "")
    d.work()
    d.replies.sync(d.t.service)
    before = (len(d.tasks()), len(d.posts()), len(d.replies.list_proposals(d.t.po)))
    assert d.receive("evt-1").status == "duplicate"
    assert d.route() == [] and d.replies.collect(d.t.service) == []
    d.work()
    assert (
        (len(d.tasks()), len(d.posts()), len(d.replies.list_proposals(d.t.po)))
        == before
        == (2, 1, 1)
    )


def test_mock_without_a_grant_the_reply_is_blocked_and_a_direct_send_is_denied(
    stack: Stack,
) -> None:
    d = Desk(stack, grant=False)
    d.receive("evt-1")
    d.route()
    d.work()
    [proposal] = d.replies.collect(d.t.service)
    assert proposal.blocked_reason == "connection_unusable" and proposal.send_task_id is None
    task = stack.task(d.t.owner, d.agent, scope=(SEND,))
    direct = ToolExecutor(
        stack.connectors, d.t.registry, d.t.svc, stack.agents, stack.skills, stack.tasks_repo
    )
    done = direct.invoke(
        d.t.po,
        InvokeRequest(
            tool_id=SEND, connection_id=d.t.connection.id, agent_id=d.agent, skill_id=d.skill, task_id=task.id,
            input={"to": ["x@example.com"], "subject": "s", "text": "t"},
        ),
    )  # fmt: skip
    assert (done.execution.status, done.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert d.posts() == []


def test_mock_revoked_after_approval_nothing_is_sent_and_no_new_delivery_is_accepted(
    stack: Stack,
) -> None:
    d = Desk(stack)
    d.receive("evt-1")
    d.route()
    d.work()
    [proposal] = d.replies.collect(d.t.service)
    d.replies.approve(d.t.po, proposal.id, proposal.payload_digest or "")
    d.t.svc.revoke(d.t.po, d.t.connection.id)
    d.work()
    d.replies.sync(d.t.service)
    assert d.posts() == []
    assert d.replies.get_proposal(d.t.po, proposal.id).status is not ReplyStatus.SENT
    with pytest.raises(WebhookRejected):
        d.receive("evt-2")


def test_mock_another_tenant_cannot_see_approve_or_deliver_into_this_one(stack: Stack) -> None:
    a, b = Desk(stack), Desk(stack)
    a.receive("evt-1")
    a.route()
    a.work()
    [proposal] = a.replies.collect(a.t.service)
    with pytest.raises(TenantNotFoundError):
        b.replies.approve(b.t.po, proposal.id, proposal.payload_digest or "")
    assert b.replies.list_proposals(b.t.po) == [] and b.tasks() == [] and b.route() == []
    with pytest.raises(WebhookRejected):  # B's identity against A's connection
        a.t.inbound.ingest(b.t.service, a.t.connection.id, *a.t.delivery("cross"))
    b.work()
    assert a.posts() == [] and b.posts() == []


def test_mock_the_guard_itself_refuses_the_real_transport_and_an_outside_connection(
    no_real_provider: list[str],
) -> None:
    with pytest.raises(AssertionError, match="real provider transport"):
        agentmail.AgentMailProvider().validate_key(KEY)
    with socket.socket() as s, pytest.raises(AssertionError, match="off this machine"):
        s.connect(("203.0.113.1", 443))
    no_real_provider.clear()  # these two attempts were the point of this test
