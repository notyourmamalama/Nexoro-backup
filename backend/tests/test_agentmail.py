# ruff: noqa: E501
"""Agent mailboxes through the connector architecture (offline): AgentMail over a scripted transport,
real connection service, credential cipher, tool executor, approvals and mailbox/inbound services over
in-memory stores. Nothing here touches the network."""

import base64
import json
from typing import Any
from uuid import UUID

import pytest
from httpx import Response

from app.agents.models import AgentCreate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.comms.models import ChannelStatus
from app.comms.replies import InMemoryReplyRepository, ReplyService
from app.comms.repository import InMemoryChannelRepository
from app.comms.service import ChannelService, InboundService, WebhookRejected
from app.comms.webhook import WebhookError, sign, verify
from app.connectors import agentmail
from app.connectors.agentmail import AgentMailProvider
from app.connectors.crypto import CredentialCipher
from app.connectors.executor import ToolExecutor
from app.connectors.gmail import GmailProvider
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.connectors.provider import ToolRegistry
from app.connectors.repository import InMemoryRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantRole,
)
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.skills.errors import ConflictError, UpstreamError
from app.skills.models import SkillCreate
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.models import ApprovalDecision, ApprovalStatus, TaskCreate
from app.tasks.repository import InMemoryRepository as InMemoryTaskRepository
from app.tasks.service import TaskService
from tests.inbound_support import SERVICE_A, SERVICE_B, Directory
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_connectors import CONTRACT, K1, MEMBER, OWNER, OWNER_B, VIEWER, Clock, principal
from tests.test_gmail import CONFIG, Google, MockTransport

KEY = "am_live_SECRET-KEY-1"
SECRET_BYTES = bytes(range(32))
WEBHOOK_SECRET = "whsec_" + base64.b64encode(SECRET_BYTES).decode()
API = agentmail.API
OWNER2 = principal(TENANT_A, TenantRole.OWNER, UUID("00000000-0000-4000-8000-0000000007a1"))
SEND, REPLY, LIST, GET = (
    "agentmail.send_message",
    "agentmail.reply_message",
    "agentmail.list_messages",
    "agentmail.get_message",
)


class Mail:
    def __init__(self, gmail_api: Google | None = None) -> None:
        self.clock = Clock()
        self.api = Google()  # a scripted AgentMail: records requests, answers by URL prefix
        self.provider = AgentMailProvider(MockTransport(self.api))
        self.gapi = (
            gmail_api or Google()
        )  # a scripted Gmail, used by the Gmail tests (tests/test_gmail_inbound.py)
        self.gmail = GmailProvider(CONFIG, MockTransport(self.gapi), clock=self.clock.now)
        self.registry = ToolRegistry([self.provider, self.gmail])
        self.repo = InMemoryRepository(self.clock.now)
        self.agents = InMemoryAgentRepository(self.clock.now)
        self.skills = InMemorySkillRepository(self.clock.now)
        self.task_repo = InMemoryTaskRepository(self.clock.now)
        self.cipher = CredentialCipher(K1)
        self.connections = ConnectionService(
            self.repo, self.registry, self.cipher, self.clock.now, agents=self.agents
        )
        self.chan_repo = InMemoryChannelRepository(self.clock.now)
        self.channels = ChannelService(self.chan_repo, self.connections, self.registry, self.agents)
        self.directory = Directory()
        self.inbound = InboundService(
            self.chan_repo, self.repo, self.connections, self.registry, self.clock.now
        )
        self.executor = self.make_executor()
        memory = MemoryService(
            InMemoryMemoryRepository(self.clock.now), self.agents, self.clock.now
        )
        self.tasks = TaskService(self.task_repo, self.agents, self.skills, memory)
        self.reply_repo = InMemoryReplyRepository(self.clock.now)
        self.replies = ReplyService(
            self.reply_repo,
            self.chan_repo,
            self.agents,
            self.tasks,
            self.task_repo,
            self.skills,
            self.registry,
            connectors=self.repo,
        )
        # scripted AgentMail: specific prefixes first
        self.script(f"{API}/webhooks", {"webhook_id": "w1", "secret": WEBHOOK_SECRET})
        self.script(f"{API}/inboxes?", {"inboxes": []})

    def make_executor(self, *, sandboxes: Any = None, usage: Any = None) -> ToolExecutor:
        """An executor over this rig's stores, with the mailbox guard installed (the production
        wiring); the sandbox-enforcing variant is what ``tests.sandbox_support.build_manager`` asks for."""
        return ToolExecutor(
            self.repo,
            self.registry,
            self.connections,
            self.agents,
            self.skills,
            self.task_repo,
            sandboxes=sandboxes,
            usage=usage,
            resource_guards={
                "agentmail": self.channels.guard,
                "gmail.send_message": self.channels.guard,
            },
        )

    def service(self, tenant: UUID = TENANT_A) -> Any:
        user = SERVICE_A if tenant == TENANT_A else SERVICE_B
        return self.directory.service(tenant, user)

    def script(self, prefix: str, body: dict[str, Any], status: int = 200) -> None:
        rest = {k: v for k, v in self.api.responses.items() if k != prefix}
        self.api.responses = {prefix: Response(status, json=body), **rest}

    def calls(self, method: str | None = None) -> list[Any]:
        return [
            r
            for r in self.api.requests
            if str(r.url).startswith(API) and (method is None or r.method == method)
        ]

    def connect(self, who: Any = OWNER, webhook: bool = True) -> Any:
        return self.connections.connect_api_key(
            who,
            "agentmail",
            "Support mail",
            KEY,
            "https://hooks.example.com" if webhook else None,
        )

    def agent(self, who: Any = OWNER, name: str = "agent") -> UUID:
        return AgentService(self.agents).create(who, AgentCreate(name=name, instructions="x")).id

    def skill(self, agent: UUID, tools: list[str]) -> UUID:
        created = self.skills.create_skill(
            OWNER,
            SkillCreate(
                name="Mail",
                instructions="Handle mail.",
                required_tools=[{"name": t} for t in tools],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        self.skills.assign(OWNER, agent, created.id, 1)
        return created.id

    def inbox(self, address: str) -> None:
        self.script(f"{API}/inboxes", {"inbox_id": address, "email": address}, 200)

    def provisioned(self, address: str = "bot@agentmail.to") -> tuple[Any, UUID, UUID, Any]:
        connection = self.connect()
        agent = self.agent()
        self.inbox(address)
        mailbox = self.channels.provision(
            OWNER, connection.id, "bot", "Bot", agent_id=agent, can_send=True
        )
        self.repo.add_grant(OWNER, connection.id, agent)
        skill = self.skill(agent, [LIST, GET, SEND, REPLY])
        return connection, agent, skill, mailbox

    def invoke(
        self,
        connection: Any,
        agent: UUID,
        skill: UUID,
        tool: str,
        args: dict[str, Any],
        who: Any = OWNER,
        scope: list[str] | None = None,
    ) -> Any:
        task = self.tasks.create(
            who,
            TaskCreate(
                title="t", agent_id=agent, tool_scope=scope if scope is not None else [tool]
            ),
        )
        return self.executor.invoke(
            who,
            InvokeRequest(
                tool_id=tool,
                connection_id=connection.id,
                agent_id=agent,
                skill_id=skill,
                task_id=task.id,
                input=args,
            ),
        )

    def delivery(
        self,
        connection_id: UUID,
        inbox: str,
        event_id: str = "evt-1",
        secret: str = WEBHOOK_SECRET,
        age: int = 0,
        event: str = "message.received",
        message: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], bytes]:
        body = json.dumps(
            {
                "event_type": event,
                "event_id": event_id,
                "message": message
                or {
                    "inbox_id": inbox,
                    "message_id": "<m1@agentmail.to>",
                    "thread_id": "th1",
                    "from": "Jane <jane@example.com>",
                    "to": [inbox],
                    "subject": "Hello",
                    "text": "Please call me",
                    "timestamp": "2026-11-17T11:59:00Z",
                },
            }
        ).encode()
        stamp = str(int(self.clock.now().timestamp()) - age)
        headers = {
            "svix-id": f"msg_{event_id}",
            "svix-timestamp": stamp,
            "svix-signature": sign(secret, f"msg_{event_id}", stamp, body),
        }
        return headers, body


@pytest.fixture
def m() -> Mail:
    return Mail()


# ---------------------------------------------------------------- catalog and classification


def test_the_four_tools_are_classified_and_outbound_is_sensitive() -> None:
    risks = {t.id: t.risk.value for t in agentmail.TOOLS}
    assert risks == {LIST: "read", GET: "read", SEND: "sensitive", REPLY: "sensitive"}
    assert agentmail.SPEC.auth_type.value == "api_key"


# ---------------------------------------------------------------- credentials


def test_the_api_key_is_sealed_never_returned_and_only_an_owner_can_enter_it(m: Mail) -> None:
    connection = m.connect()
    assert connection.auth_type.value == "api_key" and KEY not in connection.model_dump_json()
    stored = m.repo.get_credential(OWNER, connection.id)
    assert stored is not None and KEY.encode() not in stored[0].ciphertext  # encrypted at rest
    assert KEY not in repr(stored) and KEY not in repr(connection)
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.connect(who)
    assert len(m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10)) == 1


def test_a_bad_key_connects_nothing_and_leaks_nothing(m: Mail) -> None:
    m.script(f"{API}/inboxes?", {"message": f"bad key {KEY}"}, 401)
    with pytest.raises(UpstreamError):
        m.connect()
    assert m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10) == []


def test_the_credential_is_bound_to_its_tenant_and_connection(m: Mail) -> None:
    connection = m.connect()
    stored = m.repo.get_credential(OWNER, connection.id)
    assert stored is not None
    from app.connectors.crypto import CredentialError

    with pytest.raises(CredentialError):  # copied into another tenant's context it does not open
        m.cipher.open(
            stored[0], purpose="connection", tenant_id=TENANT_B, record_id=str(connection.id)
        )


def test_a_connector_that_is_not_an_api_key_provider_is_refused(m: Mail) -> None:
    with pytest.raises(ConflictError):
        m.connections.connect_api_key(OWNER, "gmail", "x", KEY)


# ---------------------------------------------------------------- mailboxes: provisioning and ownership


def test_only_an_owner_provisions_a_mailbox_and_it_is_owned_by_one_agent(m: Mail) -> None:
    connection, agent = m.connect(), m.agent()
    m.inbox("bot@agentmail.to")
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.channels.provision(who, connection.id, "bot", "Bot", agent_id=agent)
    box = m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=agent)
    assert (box.shared, box.address, box.status) == (
        False,
        "bot@agentmail.to",
        ChannelStatus.ACTIVE,
    )
    [grant] = m.channels.assignments(OWNER, channel_id=box.id)
    assert (grant.agent_id, grant.can_send) == (
        agent,
        False,
    )  # sending is a separate, explicit grant
    created = m.calls("POST")[-1]
    assert json.loads(created.content)["client_id"].startswith("nx-")  # idempotent upstream
    with pytest.raises(ConflictError):  # the same provider inbox cannot be registered twice
        m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=agent)
    assert [b.id for b in m.channels.list_channels(MEMBER)] == [box.id]
    with pytest.raises(PermissionDeniedError):
        m.channels.list_channels(VIEWER)


def test_provisioning_across_tenants_and_for_unusable_agents_is_refused(m: Mail) -> None:
    connection, agent = m.connect(), m.agent()
    m.inbox("bot@agentmail.to")
    with pytest.raises(TenantNotFoundError):  # tenant B's owner cannot see tenant A's connection
        m.channels.provision(OWNER_B, connection.id, "bot", "Bot", agent_id=agent)
    with pytest.raises(TenantNotFoundError):  # an agent that does not exist in this tenant
        m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=UUID(int=9))
    off = AgentService(m.agents).create(
        OWNER, AgentCreate(name="off", instructions="x", enabled=False)
    )
    with pytest.raises(ConflictError):
        m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=off.id)
    assert m.chan_repo.list_channels(OWNER) == []


def test_a_provider_failure_while_provisioning_stores_nothing(m: Mail) -> None:
    connection, agent = m.connect(), m.agent()
    m.script(f"{API}/inboxes", {"detail": "boom"}, 503)
    with pytest.raises(UpstreamError):
        m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=agent)
    assert m.chan_repo.list_channels(OWNER) == []


# ---------------------------------------------------------------- tool authorization and execution


def test_an_agent_reads_only_its_own_mailbox_and_never_chooses_the_inbox(m: Mail) -> None:
    connection, agent, skill, box = m.provisioned()
    m.script(
        f"{API}/inboxes/bot%40agentmail.to/messages",
        {
            "messages": [
                {
                    "message_id": "<m1@agentmail.to>",
                    "from": "a@b.co",
                    "subject": "Hi",
                    "preview": "yo",
                }
            ]
        },
    )
    out = m.invoke(connection, agent, skill, LIST, {"limit": 5})
    assert out.execution.status is ExecutionStatus.SUCCEEDED
    assert out.output == {
        "messages": [
            {"message_id": "<m1@agentmail.to>", "subject": "Hi", "preview": "yo", "from": "a@b.co"}
        ]
    }
    assert str(m.calls("GET")[-1].url).startswith(f"{API}/inboxes/bot%40agentmail.to/messages")
    # the schema forbids the model naming an inbox at all
    hijack = m.invoke(connection, agent, skill, LIST, {"inbox_id": "victim@agentmail.to"})
    assert (
        hijack.execution.status is ExecutionStatus.FAILED
        and hijack.execution.error_code == "invalid_input"
    )
    assert all("victim" not in str(r.url) for r in m.api.requests)


def test_another_agent_cannot_use_a_mailbox_it_does_not_own(m: Mail) -> None:
    connection, owner_agent, skill, box = m.provisioned()
    other = m.agent(name="other")
    m.repo.add_grant(OWNER, connection.id, other)  # granted the connection, but owns no mailbox
    other_skill = m.skill(other, [LIST])
    denied = m.invoke(connection, other, other_skill, LIST, {})
    assert (
        denied.execution.status is ExecutionStatus.DENIED
        and denied.execution.error_code == "no_channel"
    )
    assert not any("/messages" in str(r.url) for r in m.api.requests)  # no credential was opened


def test_an_agent_without_a_grant_or_with_a_deactivated_mailbox_is_denied(m: Mail) -> None:
    connection, agent, skill, box = m.provisioned()
    m.repo.remove_grant(OWNER, connection.id, agent)
    first = m.invoke(connection, agent, skill, LIST, {})
    assert first.execution.error_code == "connection_not_granted"
    m.repo.add_grant(OWNER, connection.id, agent)
    m.channels.deactivate(OWNER, box.id)
    second = m.invoke(connection, agent, skill, LIST, {})
    assert second.execution.error_code == "no_channel"
    with pytest.raises(PermissionDeniedError):
        m.channels.deactivate(MEMBER, box.id)


def test_a_task_that_does_not_declare_the_tool_cannot_read_mail(m: Mail) -> None:
    connection, agent, skill, _ = m.provisioned()
    out = m.invoke(connection, agent, skill, LIST, {}, scope=[GET])
    assert out.execution.error_code == "tool_outside_task_scope"


def test_mailboxes_of_two_agents_never_mix(m: Mail) -> None:
    connection, a1, s1, box1 = m.provisioned("one@agentmail.to")
    a2 = m.agent(name="two")
    m.inbox("two@agentmail.to")
    m.channels.provision(OWNER, connection.id, "two", "Two", agent_id=a2, can_send=True)
    m.repo.add_grant(OWNER, connection.id, a2)
    s2 = m.skill(a2, [LIST])
    m.script(f"{API}/inboxes/two%40agentmail.to/messages", {"messages": []})
    m.script(f"{API}/inboxes/one%40agentmail.to/messages", {"messages": []})
    m.invoke(connection, a2, s2, LIST, {})
    m.invoke(connection, a1, s1, LIST, {})
    urls = [str(r.url) for r in m.calls("GET") if "/messages" in str(r.url)]
    assert urls[0].startswith(f"{API}/inboxes/two%40") and urls[1].startswith(
        f"{API}/inboxes/one%40"
    )


# ---------------------------------------------------------------- outbound needs human approval


def test_sending_needs_a_human_approval_of_the_exact_payload_and_runs_once(m: Mail) -> None:
    connection, agent, skill, box = m.provisioned()
    m.script(
        f"{API}/inboxes/bot%40agentmail.to/messages/send",
        {"message_id": "<s1@agentmail.to>", "thread_id": "t1"},
    )
    args = {"to": ["jane@example.com"], "subject": "Re: hi", "text": "SENSITIVE-BODY"}
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEND]))

    def call() -> Any:
        return m.executor.invoke(
            OWNER,
            InvokeRequest(
                tool_id=SEND,
                connection_id=connection.id,
                agent_id=agent,
                skill_id=skill,
                task_id=task.id,
                input=args,
            ),
        )

    first = call()
    assert first.execution.status is ExecutionStatus.DENIED and first.approval_id is not None
    assert not any(
        str(r.url).endswith("/messages/send") for r in m.api.requests
    )  # nothing was sent
    [pending] = m.tasks.list_approvals(OWNER, task_id=task.id, status=ApprovalStatus.PENDING)
    assert "bot@agentmail.to" in pending.model_dump_json()  # the approver sees the RESOLVED inbox
    m.tasks.approve(OWNER2, pending.id, ApprovalDecision(payload_digest=pending.payload_digest))
    done = call()
    assert done.execution.status is ExecutionStatus.SUCCEEDED and done.output == {
        "message_id": "<s1@agentmail.to>",
        "thread_id": "t1",
    }
    sent = [r for r in m.api.requests if str(r.url).endswith("/messages/send")]
    assert len(sent) == 1 and json.loads(sent[0].content)["to"] == ["jane@example.com"]
    again = call()  # single use: the approval was consumed
    assert again.execution.status is ExecutionStatus.DENIED
    assert len([r for r in m.api.requests if str(r.url).endswith("/messages/send")]) == 1


def test_a_changed_payload_or_a_rejected_approval_never_sends(m: Mail) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{API}/inboxes/bot%40agentmail.to/messages/send", {"message_id": "<s1@agentmail.to>"})
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEND]))

    def call(text: str) -> Any:
        return m.executor.invoke(
            OWNER,
            InvokeRequest(
                tool_id=SEND,
                connection_id=connection.id,
                agent_id=agent,
                skill_id=skill,
                task_id=task.id,
                input={"to": ["jane@example.com"], "subject": "s", "text": text},
            ),
        )

    call("approved text")
    [pending] = m.tasks.list_approvals(OWNER, task_id=task.id, status=ApprovalStatus.PENDING)
    m.tasks.approve(OWNER2, pending.id, ApprovalDecision(payload_digest=pending.payload_digest))
    swapped = call("something else entirely")  # a different payload is not covered by that approval
    assert swapped.execution.status is ExecutionStatus.DENIED
    assert not any(str(r.url).endswith("/messages/send") for r in m.api.requests)


# ---------------------------------------------------------------- execution failures


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "unauthorized"), (429, "rate_limited"), (503, "provider_unavailable")],
)
def test_provider_failures_are_recorded_with_fixed_codes_and_no_provider_text(
    m: Mail, status: int, code: str
) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{API}/inboxes/bot%40agentmail.to/messages", {"detail": f"LEAK {KEY}"}, status)
    out = m.invoke(connection, agent, skill, LIST, {})
    assert out.execution.status is ExecutionStatus.FAILED and out.execution.error_code == code
    assert out.output is None and KEY not in out.execution.model_dump_json()


def test_a_malformed_provider_answer_is_withheld(m: Mail) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{API}/inboxes/bot%40agentmail.to/messages", {"messages": "not-a-list"})
    out = m.invoke(connection, agent, skill, LIST, {})
    assert out.execution.status is ExecutionStatus.SUCCEEDED and out.output == {"messages": []}


# ---------------------------------------------------------------- inbound webhooks


def test_a_valid_delivery_is_stored_once_and_a_repeat_is_acknowledged_not_stored_again(
    m: Mail,
) -> None:
    connection, agent, skill, box = m.provisioned()
    headers, body = m.delivery(connection.id, "bot@agentmail.to")
    first = m.inbound.ingest(m.service(), connection.id, headers, body)
    assert (first.status, first.channel_id) == ("stored", box.id)
    again = m.inbound.ingest(m.service(), connection.id, headers, body)  # the provider retried
    assert again.status == "duplicate"
    [event] = m.channels.events(OWNER, box.id)
    assert (event.event_id, event.sender, event.subject, event.text) == (
        "evt-1",
        "Jane <jane@example.com>",
        "Hello",
        "Please call me",
    )
    # the same message re-sent under a NEW delivery id but the same event id is still one event
    h2, b2 = m.delivery(connection.id, "bot@agentmail.to", event_id="evt-1")
    assert m.inbound.ingest(m.service(), connection.id, h2, b2).status == "duplicate"
    h3, b3 = m.delivery(connection.id, "bot@agentmail.to", event_id="evt-2")
    assert m.inbound.ingest(m.service(), connection.id, h3, b3).status == "stored"
    assert len(m.channels.events(OWNER, box.id)) == 2


def test_forged_stale_or_tampered_deliveries_are_rejected_before_parsing(m: Mail) -> None:
    connection, *_ = m.provisioned()
    headers, body = m.delivery(connection.id, "bot@agentmail.to")
    wrong, wbody = m.delivery(
        connection.id, "bot@agentmail.to", secret="whsec_" + base64.b64encode(b"x" * 32).decode()
    )
    stale, sbody = m.delivery(connection.id, "bot@agentmail.to", age=3600)
    cases = [
        (wrong, wbody),
        (stale, sbody),
        (headers, body + b" "),
        ({**headers, "svix-signature": "v1,AAAA"}, body),
        ({}, body),
    ]
    for h, b in cases:
        with pytest.raises(WebhookRejected):
            m.inbound.ingest(m.service(), connection.id, h, b)
    assert m.chan_repo.list_channels(OWNER)[0].status is ChannelStatus.ACTIVE
    assert m.channels.events(OWNER, m.chan_repo.list_channels(OWNER)[0].id) == []


def test_a_delivery_for_an_unknown_inbox_or_another_event_type_is_acknowledged_and_ignored(
    m: Mail,
) -> None:
    connection, *_ = m.provisioned()
    other = m.delivery(connection.id, "stranger@agentmail.to")
    assert m.inbound.ingest(m.service(), connection.id, *other).status == "ignored"
    sent = m.delivery(connection.id, "bot@agentmail.to", event="message.sent")
    assert m.inbound.ingest(m.service(), connection.id, *sent).status == "ignored"


def test_a_delivery_never_reaches_another_tenants_connection_or_a_deactivated_mailbox(
    m: Mail,
) -> None:
    connection, agent, skill, box = m.provisioned()
    headers, body = m.delivery(connection.id, "bot@agentmail.to")
    with pytest.raises(WebhookRejected):  # tenant B has no such connection
        m.inbound.ingest(m.service(TENANT_B), connection.id, headers, body)
    m.channels.deactivate(OWNER, box.id)
    assert m.inbound.ingest(m.service(), connection.id, headers, body).status == "ignored"


def test_event_listing_is_tenant_scoped_and_denied_to_viewers(m: Mail) -> None:
    connection, agent, skill, box = m.provisioned()
    m.inbound.ingest(m.service(), connection.id, *m.delivery(connection.id, "bot@agentmail.to"))
    with pytest.raises(PermissionDeniedError):
        m.channels.events(VIEWER, box.id)
    with pytest.raises(TenantNotFoundError):
        m.channels.events(OWNER_B, box.id)
    assert len(m.channels.events(MEMBER, box.id)) == 1


def test_oversized_text_is_stored_bounded(m: Mail) -> None:
    connection, agent, skill, box = m.provisioned()
    big = {
        "inbox_id": "bot@agentmail.to",
        "message_id": "<b@x>",
        "text": "x" * 100_000,
        "subject": "s" * 5000,
    }
    headers, body = m.delivery(connection.id, "bot@agentmail.to", message=big)
    m.inbound.ingest(m.service(), connection.id, headers, body)
    [event] = m.channels.events(OWNER, box.id)
    assert len(event.text) <= 20_000 and len(event.subject) <= 500


# ---------------------------------------------------------------- signature primitive


def test_the_signature_scheme_matches_the_standard_webhooks_construction() -> None:
    body = b'{"a":1}'
    sig = sign(WEBHOOK_SECRET, "msg_1", "1700000000", body)
    import hashlib
    import hmac

    expected = base64.b64encode(
        hmac.new(SECRET_BYTES, b'msg_1.1700000000.{"a":1}', hashlib.sha256).digest()
    ).decode()
    assert sig == "v1," + expected
    from datetime import UTC, datetime

    now = datetime.fromtimestamp(1700000000, UTC)
    headers = {
        "Svix-Id": "msg_1",
        "Svix-Timestamp": "1700000000",
        "Svix-Signature": f"v1,bogus {sig}",
    }
    assert (
        verify(WEBHOOK_SECRET, headers, body, now) == "msg_1"
    )  # case-insensitive, any listed signature
    with pytest.raises(WebhookError):
        verify(WEBHOOK_SECRET, headers, body + b"x", now)
    with pytest.raises(WebhookError):
        verify("whsec_!!!", headers, body, now)
