# ruff: noqa: E501, S101, F401, F811
"""S4-T14 Tier 1 (Path 1, pull only) against a LOCAL MOCK of Google, on a REAL PostgreSQL 17 (skipped unless
NEXORO_IT_PG_BIN is set).

Production code under test: the Gmail connector (OAuth with PKCE, token sealing, history and message parsing), the
connection service, mailbox adoption, ``GmailSync`` (watch baseline and the 10-minute reconcile pull), the scheduled
``InboundWorker``, the inbound router, the tool executor and the PostgreSQL repositories. The only double is Google at
the HTTP boundary (``FakeGmail`` over ``httpx.MockTransport``, the existing one). Nothing reaches a network, so nothing
here proves that real Google behaves this way: not consent, not the real API, not Pub/Sub."""

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest

from app.comms.gmail_sync import GmailSync
from app.comms.inbound import InboundRouter
from app.comms.postgres import PostgresChannelRepository
from app.comms.service import ChannelService
from app.comms.worker import InboundWorker
from app.connectors import gmail
from app.connectors.crypto import CredentialCipher
from app.connectors.executor import ToolExecutor
from app.connectors.gmail import READONLY, SEND, GmailProvider
from app.connectors.models import ExecutionStatus, InvokeRequest, OAuthComplete, OAuthStart
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import TenantNotFoundError, TenantRole
from app.core.security.service_identity import ServiceTarget
from app.skills.models import SkillCreate
from tests.inbound_support import Directory
from tests.pg_support import principal_of, rows, scalar
from tests.test_connectors import CONTRACT, K1
from tests.test_gmail import CONFIG, MockTransport
from tests.test_gmail_inbound import MAILBOX, TOPIC, FakeGmail
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
TOOL = "gmail.get_message"


class Tenant:
    """One disposable tenant: an owner, an agent, a viewer-level service identity (what the worker runs as), a real OAuth
    flow against the mock, an adopted mailbox and a watch (the history baseline). The clock of the sync can be advanced."""

    def __init__(self, stack: Stack, assigned: bool = True) -> None:
        self.stack = stack
        self.api = FakeGmail()
        self.api.token["scope"] = READONLY
        self.offset = timedelta()
        self.provider = GmailProvider(CONFIG, MockTransport(self.api))
        self.registry = ToolRegistry([self.provider])
        self.owner = stack.member()
        self.po = principal_of(self.owner)
        self.agent = stack.agent(self.owner)
        viewer = stack.member(self.owner.tenant, role="viewer")
        directory = Directory()
        directory.service(self.owner.tenant, viewer.user, TenantRole.VIEWER)
        self.identities = directory.identities([ServiceTarget(self.owner.tenant, viewer.user)])
        self.service = self.identities.resolve(self.owner.tenant)
        assert self.service is not None
        self.connections = ConnectionService(
            stack.connectors, self.registry, CredentialCipher(K1), agents=stack.agents
        )
        started = self.connections.start_oauth(
            self.po, OAuthStart(connector_id="gmail", scopes=[READONLY], label="Desk")
        )
        self.query = parse_qs(urlparse(started.authorization_url).query)
        self.connection = self.connections.complete_oauth(
            self.po, OAuthComplete(state=self.query["state"][0], code="auth-code")
        )
        self.channels = PostgresChannelRepository(stack.engine, stack.signer)
        self.channel = ChannelService(
            self.channels, self.connections, self.registry, stack.agents
        ).adopt(
            self.po,
            self.connection.id,
            agent_id=self.agent if assigned else None,
            can_send=False,
            send_scope=SEND,
            read_scope=READONLY,
        )
        self.sync = GmailSync(
            self.channels,
            stack.connectors,
            self.connections,
            self.provider,
            TOPIC,
            lambda: datetime.now(UTC) + self.offset,
        )
        self.sync.watch(self.po, self.connection.id)
        router = InboundRouter(self.channels, stack.agents, stack.tasks, ALIASES)
        self.worker = InboundWorker(
            self.identities, router, worker="s4t14-inbound", gmail=self.sync
        )

    def poll(self) -> Any:
        """The scheduled worker, after more than the ten quiet minutes."""
        self.offset += timedelta(minutes=11)
        [sweep] = self.worker.run_pass()
        assert sweep.outcome == "swept", sweep
        return sweep

    def calls(self, suffix: str) -> list[Any]:
        return [r for r in self.api.requests if r.url.path.endswith(suffix)]

    def gets(self) -> list[str]:
        return [
            r.url.path.rsplit("/", 1)[1] for r in self.api.requests if "/messages/" in r.url.path
        ]

    def count(self, table: str) -> int:
        return int(
            scalar(
                self.stack.cluster,
                f"SELECT count(*) FROM nexoro.{table} WHERE tenant_id = %s",  # noqa: S608 - a literal table name
                [self.owner.tenant],
            )
        )  # noqa: S608

    def events(self) -> list[tuple[Any, ...]]:
        return rows(
            self.stack.cluster,
            "SELECT event_id, sender, subject, text, status, task_id, error_code FROM nexoro.channel_events WHERE tenant_id = %s ORDER BY 1",
            [self.owner.tenant],
        )

    def arrive(self, start: str, mid: str, newest: str, **kw: Any) -> None:
        self.api.page(start, [self.api.message(mid, **kw)], newest, newest)

    def read(self, agent: UUID, grant: bool) -> Any:
        """``agent`` reads one message through the real executor, with a skill and a task that name the tool."""
        skill = self.stack.skills.create_skill(
            self.po,
            SkillCreate(
                name="Read mail",
                instructions="read",
                required_tools=[{"name": TOOL}],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        self.stack.skills.assign(self.po, agent, skill.id, 1)
        if grant:
            self.connections.grant(self.po, self.connection.id, agent)
        task = self.stack.task(self.owner, agent, scope=(TOOL,))
        executor = ToolExecutor(
            self.stack.connectors,
            self.registry,
            self.connections,
            self.stack.agents,
            self.stack.skills,
            self.stack.tasks_repo,
        )
        return executor.invoke(
            self.po,
            InvokeRequest(
                tool_id=TOOL,
                connection_id=self.connection.id,
                agent_id=agent,
                skill_id=skill.id,
                task_id=task.id,
                input={"message_id": "m1"},
            ),
        )


def test_mock_oauth_uses_pkce_and_stores_only_a_sealed_credential(stack: Stack) -> None:
    t = Tenant(stack)
    assert (
        t.query["code_challenge_method"] == ["S256"]
        and t.query["access_type"] == ["offline"]
        and t.query["scope"] == [READONLY]
    )
    [exchange] = [r for r in t.api.requests if str(r.url) == gmail.TOKEN_URL]
    form = parse_qs(exchange.content.decode())
    assert (
        form["grant_type"] == ["authorization_code"]
        and form["code"] == ["auth-code"]
        and form["code_verifier"][0]
    )
    assert t.connection.scopes == [READONLY] and t.channel.address == MAILBOX
    sealed = stack.read(
        t.owner,
        "SELECT ciphertext FROM nexoro.connection_credentials WHERE connection_id = %s",
        (t.connection.id,),
    )
    assert (
        len(sealed) == 1
        and b"ya29" not in bytes(sealed[0][0])
        and b"REFRESH" not in bytes(sealed[0][0])
    )
    assert len(t.calls("/watch")) == 1 and t.calls("/messages/send") == []


def test_mock_one_message_becomes_one_event_and_one_task_and_a_repull_adds_nothing(
    stack: Stack,
) -> None:
    t = Tenant(stack)
    t.arrive("100", "m1", "120", text="Can we meet on Friday?")
    t.poll()
    history = t.calls("/history")[0].url.params
    assert (history["startHistoryId"], history["historyTypes"], history["labelId"]) == (
        "100",
        "messageAdded",
        "INBOX",
    )
    assert t.gets() == ["m1"]
    [(key, sender, subject, body, status, task_id, error)] = t.events()
    assert (key, sender, subject, body, error) == (
        "gmail:m1",
        "jane@example.com",
        "Hello",
        "Can we meet on Friday?",
        None,
    )
    assert task_id is not None and t.count("tasks") == 1
    task = stack.tasks.get(t.po, task_id)
    assert (
        task.agent_id == t.agent and task.tool_scope == []
    )  # the mail is untrusted data: its task gets no tool

    t.arrive(
        "120", "m1", "130", text="Can we meet on Friday?"
    )  # Google reports the same message again
    t.poll()
    assert t.gets() == ["m1", "m1"]  # fetched again...
    assert (
        len(t.events()) == 1 and t.count("tasks") == 1
    )  # ...but no second event and no second task
    assert t.calls("/messages/send") == []


def test_mock_a_revoked_connection_imports_nothing_and_is_denied(stack: Stack) -> None:
    t = Tenant(stack)
    t.connections.revoke(t.po, t.connection.id)
    assert [str(r.url) for r in t.api.requests if str(r.url) == gmail.REVOKE_URL] == [
        gmail.REVOKE_URL
    ]
    before = len(t.api.requests)
    t.arrive("100", "m2", "120")
    t.poll()
    assert t.events() == [] and t.count("tasks") == 0
    assert len(t.api.requests) == before  # the poll made no Google request at all
    assert (
        stack.read(
            t.owner,
            "SELECT count(*) FROM nexoro.connection_credentials WHERE connection_id = %s",
            (t.connection.id,),
        )[0][0]
        == 0
    )


def test_mock_an_agent_without_a_grant_is_denied_and_google_is_not_called(stack: Stack) -> None:
    t = Tenant(stack)
    other = stack.agent(t.owner)
    before = len(t.api.requests)
    done = t.read(other, grant=False)
    assert (done.execution.status, done.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert len(t.api.requests) == before


def test_mock_an_unassigned_mailbox_stores_the_event_but_creates_no_task(stack: Stack) -> None:
    t = Tenant(stack, assigned=False)
    t.arrive("100", "m1", "120")
    t.poll()
    [event] = t.events()
    assert event[0] == "gmail:m1" and event[5] is None and event[6] == "no_assignment"
    assert t.count("tasks") == 0


def test_mock_two_tenants_never_see_or_use_each_others_mail(stack: Stack) -> None:
    a, b = Tenant(stack), Tenant(stack)
    a.arrive("100", "a1", "120", text="for A only")
    b.arrive("100", "b1", "120", text="for B only")
    a.poll()
    b.poll()
    assert [e[0] for e in a.events()] == ["gmail:a1"] and [e[0] for e in b.events()] == ["gmail:b1"]
    assert (
        (a.count("tasks"), b.count("tasks")) == (1, 1)
        and "b1" not in a.gets()
        and "a1" not in b.gets()
    )
    assert (
        b.sync.handle(b.service, a.connection.id, MAILBOX, "200").status == "ignored"
    )  # not B's connection
    with pytest.raises(TenantNotFoundError):  # B cannot even name A's connection
        b.connections.get(b.po, a.connection.id)
    assert b.channels.list_events(b.po, a.channel.id, 10) == []


def test_mock_a_reconnected_mailbox_moves_only_after_disconnect_and_keeps_its_history(
    stack: Stack,
) -> None:
    t = Tenant(stack)
    t.arrive("100", "m2", "120")
    t.poll()
    before = t.events()
    assert len(before) == 1

    def connect() -> Any:
        started = t.connections.start_oauth(
            t.po, OAuthStart(connector_id="gmail", scopes=[READONLY], label="Again")
        )
        state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
        return t.connections.complete_oauth(t.po, OAuthComplete(state=state, code="auth-code"))

    again = connect()
    # the database refuses the move while the old connection is live, and for another tenant
    assert t.channels.relink_channel(t.po, t.channel.id, t.connection.id, again.id) is None
    t.connections.revoke(t.po, t.connection.id)
    stranger = principal_of(stack.member())
    assert t.channels.relink_channel(stranger, t.channel.id, t.connection.id, again.id) is None

    other = stack.agent(t.owner)
    moved = ChannelService(t.channels, t.connections, t.registry, stack.agents).adopt(
        t.po, again.id, agent_id=other, send_scope=SEND, read_scope=READONLY
    )
    assert (moved.id, moved.connection_id) == (t.channel.id, again.id)
    assert [a.agent_id for a in t.channels.list_assignments(t.po, channel_id=moved.id)] == [other]
    assert t.events() == before
