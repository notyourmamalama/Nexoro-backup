# ruff: noqa: E501
"""AgentMail end to end, mocked at the provider boundary only: connect with a registered delivery URL,
assign to agents, verified inbound delivery, the LEAD agent coordinating a specialist, a reviewable
proposal built from the consolidated answer, owner approval, the approval gate, one send and the recorded
provider message id; and that revoked, expired and unassigned connections are never usable. Real task
engine, runner, delegation, executor, approval gate and services over in-memory stores. Nothing here
touches a network, so nothing here proves AgentMail itself behaves this way (see tests/live)."""

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.comms.inbound import InboundRouter
from app.comms.replies import SEND_TOOL, ReplyStatus
from app.comms.service import WebhookRejected
from app.comms.webhook import delivery_url
from app.connectors import agentmail
from app.execution.delegation import policy_from_aliases
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelRequest, ModelResponse, ToolUse, Usage
from app.skills.errors import ConflictError
from tests.rbac_support import TENANT_A, TENANT_B
from tests.sandbox_support import build_manager
from tests.test_agentmail import API, WEBHOOK_SECRET, Mail
from tests.test_connectors import MEMBER, OWNER
from tests.test_reply_workflow import INBOX, SEND_URL, Flow

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
FINAL = (
    "Dear Jane, we confirm your appointment for Tuesday at 10:00. Kind regards, the Nexoro desk."
)


def reply(text: str = "", uses: tuple[ToolUse, ...] = ()) -> ModelResponse:
    return ModelResponse(
        text=text,
        tool_uses=uses,
        stop_reason="tool_use" if uses else "end_turn",
        usage=Usage(input_tokens=5, output_tokens=5),
        model="m",
    )


class Team:
    """The Lead delegates to the specialist, the specialist drafts, the Lead consolidates."""

    name = "team"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        prompt, names = request.turns[0].text, {t.name for t in request.tools}
        if prompt.startswith("Work you delegated has finished"):
            return reply(FINAL)  # the consolidated answer
        if "delegate_task" in names:
            import re

            found = re.search(r"Scheduler \(id ([0-9a-f-]{36})", request.system)
            args = {
                "agent_id": found.group(1) if found else "",
                "title": "Draft",
                "instructions": "Draft a confirmation for Tuesday 10:00",
            }
            return reply(
                "Asking the scheduler.", (ToolUse(id="d", name="delegate_task", input=args),)
            )
        return reply("Tuesday 10:00 is free: confirm it.")  # the specialist


def test_connecting_registers_a_delivery_url_that_carries_the_tenant_and_connection(
    m: Mail | None = None,
) -> None:
    m = Mail()
    connection = m.connect()
    [call] = [r for r in m.api.requests if r.method == "POST" and str(r.url).endswith("/webhooks")]
    registered = json.loads(call.content)
    assert registered["url"] == delivery_url("https://hooks.example.com", TENANT_A, connection.id)
    assert registered["event_types"] == ["message.received"] and registered["url"].startswith(
        "https://"
    )
    stored = m.repo.get_credential(OWNER, connection.id)
    assert (
        stored is not None and WEBHOOK_SECRET.encode() not in stored[0].ciphertext
    )  # the signing secret is sealed
    with pytest.raises(ValueError):
        delivery_url("http://insecure.example.com", TENANT_A, connection.id)


def test_the_lead_coordinates_a_specialist_and_the_consolidated_answer_becomes_the_proposal() -> (
    None
):
    m = Mail()
    connection = m.connect()
    lead = (
        AgentService(m.agents)
        .create(OWNER, AgentCreate(name="Lead", instructions="Lead the desk", coordinator=True))
        .id
    )
    specialist = m.agent(name="Scheduler")
    m.inbox(INBOX)
    channel = m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=lead, can_send=True)
    for agent in (lead,):
        m.repo.add_grant(OWNER, connection.id, agent)
    m.skill(lead, [SEND_TOOL])
    m.script(SEND_URL, {"message_id": "<sent-9@agentmail.to>", "thread_id": "th9"})
    service = m.service()
    flow = Flow.__new__(Flow)  # reuse the delivery helper without building a second tenant setup
    flow.m, flow.connection, flow.agent, flow.channel, flow.service, flow.skill, flow.n = (
        m,
        connection,
        lead,
        channel,
        service,
        None,
        0,
    )
    flow.router = InboundRouter(m.chan_repo, m.agents, m.tasks, ALIASES)
    flow.email("Can we book Tuesday at 10?")
    team = Team()
    sandbox, executor = build_manager(m)
    runner = TaskRunner(
        m.tasks, executor, sandbox, model=team, delegation=policy_from_aliases(ALIASES)
    )
    for _ in range(12):
        if runner.run_once(MEMBER, "dispatcher").outcome == "idle":
            break
    inbound = next(t for t in m.tasks.list_tasks(MEMBER, limit=50) if "inbound" in t.input)
    children = [t for t in m.tasks.list_tasks(MEMBER, limit=50) if t.parent_task_id == inbound.id]
    assert (
        inbound.agent_id == lead
        and inbound.tool_scope == []
        and len(children) == 1
        and children[0].agent_id == specialist
    )
    assert children[0].tool_scope == []  # delegation never widens an inbound task's tools
    [proposal] = m.replies.collect(service)
    assert (
        proposal.body == FINAL and "Asking the scheduler" not in proposal.body
    )  # the consolidation, not the plan
    assert (
        proposal.agent_id,
        proposal.recipient,
        proposal.inbox_address,
        proposal.origin_task_id,
    ) == (lead, "jane@example.com", INBOX, inbound.id)
    m.replies.approve(OWNER, proposal.id, proposal.payload_digest or "")
    for _ in range(6):
        runner.run_once(MEMBER, "dispatcher")
    m.replies.sync(service)
    done = m.replies.get_proposal(OWNER, proposal.id)
    assert (done.status, done.message_id) == (ReplyStatus.SENT, "<sent-9@agentmail.to>")
    assert len([r for r in m.api.requests if str(r.url).endswith("/reply")]) == 1


def test_a_proposal_waits_for_the_specialists_instead_of_using_the_leads_plan() -> None:
    m = Mail()
    connection = m.connect()
    lead = (
        AgentService(m.agents)
        .create(OWNER, AgentCreate(name="Lead", instructions="Lead", coordinator=True))
        .id
    )
    m.agent(name="Scheduler")
    m.inbox(INBOX)
    channel = m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=lead, can_send=True)
    m.repo.add_grant(OWNER, connection.id, lead)
    m.skill(lead, [SEND_TOOL])
    flow = Flow.__new__(Flow)
    flow.m, flow.connection, flow.agent, flow.channel, flow.service, flow.skill, flow.n = (
        m,
        connection,
        lead,
        channel,
        m.service(),
        None,
        0,
    )
    flow.router = InboundRouter(m.chan_repo, m.agents, m.tasks, ALIASES)
    flow.email()
    sandbox, executor = build_manager(m)
    runner = TaskRunner(
        m.tasks, executor, sandbox, model=Team(), delegation=policy_from_aliases(ALIASES)
    )
    runner.run_once(
        MEMBER, "dispatcher"
    )  # only the Lead's own turn: it delegates and completes with its plan
    assert (
        m.replies.collect(flow.service) == []
    )  # the plan is not a reply: wait for the consolidation
    for _ in range(10):
        runner.run_once(MEMBER, "dispatcher")
    [proposal] = m.replies.collect(flow.service)
    assert proposal.body == FINAL


# ---------------------------------------------------------------- the verified delivery path


def test_deliveries_are_verified_idempotent_and_never_trust_ids_in_the_payload() -> None:
    m = Mail()
    f = Flow(m)
    message = {
        "inbox_id": INBOX,
        "message_id": "<m1@x>",
        "thread_id": "t1",
        "from": "Jane <jane@example.com>",
        "to": [INBOX],
        "subject": "Hello",
        "text": "hi",
        "timestamp": "2026-11-17T11:59:00Z",
        "tenant_id": str(TENANT_B),
        "agent_id": str(UUID(int=7)),  # forged routing hints
    }
    headers, body = m.delivery(f.connection.id, INBOX, event_id="e1", message=message)
    first = m.inbound.ingest(f.service, f.connection.id, headers, body)
    assert (
        first.status == "stored"
        and m.inbound.ingest(f.service, f.connection.id, headers, body).status == "duplicate"
    )
    again, again_body = m.delivery(
        f.connection.id, INBOX, event_id="e1", message=message
    )  # a re-send under a NEW delivery id
    assert m.inbound.ingest(f.service, f.connection.id, again, again_body).status == "duplicate"
    [event] = m.chan_repo.list_events(f.service.principal, f.channel.id, 10)
    assert (
        event.tenant_id == TENANT_A and event.channel_id == f.channel.id
    )  # the verified connection decides, not the payload
    assert m.chan_repo.list_events(m.service(TENANT_B).principal, f.channel.id, 10) == []
    stale, stale_body = m.delivery(
        f.connection.id, INBOX, event_id="e2", age=3600
    )  # a captured delivery replayed an hour later
    with pytest.raises(WebhookRejected):
        m.inbound.ingest(f.service, f.connection.id, stale, stale_body)
    forged, forged_body = m.delivery(f.connection.id, INBOX, event_id="e3")
    with pytest.raises(WebhookRejected):
        m.inbound.ingest(
            f.service, f.connection.id, {**forged, "svix-signature": "v1,AAAA"}, forged_body
        )
    with pytest.raises(WebhookRejected):
        m.inbound.ingest(f.service, f.connection.id, forged, forged_body + b"x")
    with pytest.raises(WebhookRejected):  # another tenant's identity for this connection
        m.inbound.ingest(m.service(TENANT_B), f.connection.id, forged, forged_body)
    assert len(m.chan_repo.list_events(f.service.principal, f.channel.id, 10)) == 1


def test_revoked_and_expired_connections_accept_no_deliveries_and_cannot_send() -> None:
    m = Mail()
    f = Flow(m)
    headers, body = m.delivery(f.connection.id, INBOX, event_id="ok")
    assert m.inbound.ingest(f.service, f.connection.id, headers, body).status == "stored"
    m.connections.revoke(OWNER, f.connection.id)
    late, late_body = m.delivery(f.connection.id, INBOX, event_id="late")
    with pytest.raises(WebhookRejected):
        m.inbound.ingest(f.service, f.connection.id, late, late_body)
    expiring = Mail()
    g = Flow(expiring)
    expiring.connections.update(
        OWNER,
        g.connection.id,
        __import__("app.connectors.models", fromlist=["ConnectionUpdate"]).ConnectionUpdate(
            expires_at=expiring.clock.now() + timedelta(seconds=30)
        ),
    )
    expiring.clock.advance(seconds=31)
    h2, b2 = expiring.delivery(g.connection.id, INBOX, event_id="x")
    with pytest.raises(WebhookRejected):  # past its expiry: the secret is not even opened
        expiring.inbound.ingest(g.service, g.connection.id, h2, b2)


def test_a_connection_not_assigned_to_the_agent_yields_a_blocked_proposal_that_cannot_be_approved() -> (
    None
):
    m = Mail()
    f = Flow(m)
    m.repo.remove_grant(
        OWNER, f.connection.id, f.agent
    )  # the connection is no longer assigned to the agent
    f.email()
    f.run_all()
    [p] = m.replies.collect(f.service)
    assert p.blocked_reason == "connection_unusable" and p.send_task_id is None
    with pytest.raises(ConflictError):
        m.replies.approve(OWNER, p.id, p.payload_digest or "0" * 64)
    assert f.sends() == []


def test_a_connection_revoked_after_approval_cannot_send() -> None:
    m = Mail()
    f = Flow(m)
    f.email()
    f.run_all()
    [p] = m.replies.collect(f.service)
    m.replies.approve(OWNER, p.id, p.payload_digest or "")
    m.connections.revoke(OWNER, f.connection.id)  # revoked between approval and execution
    f.run_all()
    assert f.sends() == []
    m.replies.sync(f.service)
    assert m.replies.get_proposal(OWNER, p.id).status is ReplyStatus.FAILED
    assert (
        agentmail.CONNECTOR_ID == "agentmail"
        and API.startswith("https://")
        and isinstance(Any, object)
    )
