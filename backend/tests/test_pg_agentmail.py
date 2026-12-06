# ruff: noqa: E501, F401, F811
"""The AgentMail delivery path on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a
connection whose sealed webhook secret verifies real signatures, idempotent concurrent deliveries,
replay and forgery rejection, revoked and expired connections refusing deliveries, tenant isolation,
and proposals that are blocked when the connection is unassigned or revoked."""

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response

from app.comms.models import ChannelKind, NewChannel
from app.comms.postgres import PostgresChannelRepository
from app.comms.replies import ReplyService
from app.comms.reply_postgres import PostgresReplyRepository
from app.comms.service import InboundService, WebhookRejected
from app.comms.webhook import delivery_url, sign
from app.connectors.agentmail import AgentMailProvider
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import TenantRole
from tests.inbound_support import Directory
from tests.pg_support import add_member, principal_of
from tests.test_agentmail import API
from tests.test_gmail import Google, MockTransport
from tests.test_pg_connections import CIPHER, KEY
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)
from tests.test_pg_replies import PROPOSAL, Rig

SECRET = "whsec_" + base64.b64encode(bytes(range(32))).decode()
INBOX = "desk@agentmail.to"


class Tenant:
    """A tenant with a real AgentMail-style connection (webhook registered against a mocked API), a
    channel, and a viewer-level service identity resolved through the real identity rules."""

    def __init__(self, stack: Stack, expires_in: float | None = None) -> None:
        self.stack = stack
        self.owner = stack.member()
        self.po = principal_of(self.owner)
        self.api = Google()
        self.api.responses[f"{API}/webhooks"] = Response(
            200, json={"webhook_id": "w1", "secret": SECRET}
        )
        self.api.responses[f"{API}/inboxes?"] = Response(200, json={"inboxes": []})
        self.registry = ToolRegistry([AgentMailProvider(MockTransport(self.api))])
        self.svc = ConnectionService(stack.connectors, self.registry, CIPHER, agents=stack.agents)
        expires = datetime.now(UTC) + timedelta(seconds=expires_in) if expires_in else None
        self.connection = self.svc.connect_api_key(
            self.po, "agentmail", "Desk", KEY, "https://hooks.example.com", expires
        )
        self.channels = PostgresChannelRepository(stack.engine, stack.signer)
        self.channel = self.channels.insert_channel(
            self.po,
            NewChannel(
                uuid4(), self.connection.id, ChannelKind.EMAIL, "agentmail", INBOX, INBOX, True
            ),
        )
        viewer = stack.member(self.owner.tenant, role="viewer")
        self.service = Directory().service(self.owner.tenant, viewer.user, TenantRole.VIEWER)
        self.inbound = InboundService(self.channels, stack.connectors, self.svc, self.registry)

    def delivery(
        self, event_id: str, age: int = 0, secret: str = SECRET
    ) -> tuple[dict[str, str], bytes]:
        body = json.dumps(
            {
                "event_type": "message.received",
                "event_id": event_id,
                "message": {
                    "inbox_id": INBOX,
                    "message_id": f"<{event_id}@x>",
                    "thread_id": "t",
                    "from": "Jane <jane@example.com>",
                    "to": [INBOX],
                    "subject": "Hello",
                    "text": "hi",
                    "timestamp": "2026-11-17T11:59:00Z",
                },
            }
        ).encode()
        stamp = str(int(time.time()) - age)
        return {
            "svix-id": f"msg_{event_id}",
            "svix-timestamp": stamp,
            "svix-signature": sign(secret, f"msg_{event_id}", stamp, body),
        }, body


def test_the_registered_delivery_url_secret_and_concurrent_duplicate_deliveries(
    stack: Stack,
) -> None:
    t = Tenant(stack)
    registered = [
        r for r in t.api.requests if r.method == "POST" and str(r.url).endswith("/webhooks")
    ]
    assert json.loads(registered[0].content)["url"] == delivery_url(
        "https://hooks.example.com", t.owner.tenant, t.connection.id
    )
    assert (
        t.svc.webhook_secret(t.po, t.connection) == SECRET
    )  # opened from the sealed credential, never stored in plain
    headers, body = t.delivery("evt-1")
    results = threads(
        8, lambda i: t.inbound.ingest(t.service, t.connection.id, headers, body)
    )  # eight concurrent redeliveries
    assert sorted(r.status for r in results) == ["duplicate"] * 7 + ["stored"]
    assert (
        len({r.event_id for r in results}) == 1
        and len(t.channels.list_events(t.po, t.channel.id, 10)) == 1
    )
    other_id = t.delivery("evt-1")  # the same event re-sent under a NEW delivery id: still one row
    assert t.inbound.ingest(t.service, t.connection.id, *other_id).status == "duplicate"


def test_forged_stale_cross_tenant_and_unknown_deliveries_are_rejected(stack: Stack) -> None:
    a, b = Tenant(stack), Tenant(stack)
    for headers, body in (
        a.delivery("old", age=3600),  # a captured delivery replayed an hour later
        a.delivery(
            "wrong", secret="whsec_" + base64.b64encode(b"x" * 32).decode()
        ),  # signed with another key
    ):
        with pytest.raises(WebhookRejected):
            a.inbound.ingest(a.service, a.connection.id, headers, body)
    headers, body = a.delivery("tamper")
    with pytest.raises(WebhookRejected):
        a.inbound.ingest(a.service, a.connection.id, headers, body + b" ")
    with pytest.raises(
        WebhookRejected
    ):  # tenant B's identity against tenant A's connection: it does not exist for B
        a.inbound.ingest(b.service, a.connection.id, *a.delivery("cross"))
    with pytest.raises(WebhookRejected):
        a.inbound.ingest(a.service, uuid4(), *a.delivery("nope"))
    assert (
        a.channels.list_events(a.po, a.channel.id, 10) == []
        and b.channels.list_events(b.po, b.channel.id, 10) == []
    )


def test_revoked_and_expired_connections_accept_no_delivery(stack: Stack) -> None:
    revoked = Tenant(stack)
    assert (
        revoked.inbound.ingest(
            revoked.service, revoked.connection.id, *revoked.delivery("before")
        ).status
        == "stored"
    )
    revoked.svc.revoke(revoked.po, revoked.connection.id)
    with pytest.raises(WebhookRejected):
        revoked.inbound.ingest(revoked.service, revoked.connection.id, *revoked.delivery("after"))
    expiring = Tenant(stack, expires_in=2)
    assert (
        expiring.inbound.ingest(
            expiring.service, expiring.connection.id, *expiring.delivery("live")
        ).status
        == "stored"
    )
    time.sleep(3)
    with pytest.raises(WebhookRejected):  # the database refuses the credential by its own clock
        expiring.inbound.ingest(
            expiring.service, expiring.connection.id, *expiring.delivery("dead")
        )


def test_a_proposal_is_blocked_when_the_connection_is_unassigned_or_revoked(stack: Stack) -> None:
    r = Rig(stack)
    r.replies = ReplyService(
        PostgresReplyRepository(stack.engine, stack.signer),
        r.w.repo,
        stack.agents,
        stack.tasks,
        stack.tasks_repo,
        stack.skills,
        r.replies._registry,
        connectors=stack.connectors,
    )
    connection = r.w.channel.connection_id
    for key in ("evt-1", "evt-2", "evt-3"):  # three completed inbound tasks, proposed one at a time
        r.complete_inbound(key)
    done = {
        t.input["inbound"]["provider_event_id"]: (t, text)
        for t, text in stack.tasks.completed_inbound_tasks(r.w.service)
    }

    def propose(key: str) -> Any:
        task, text = done[key]
        made = r.replies._propose(r.w.service, task.id, task.agent_id, task.input["inbound"], text)
        assert made is not None
        return made

    unassigned = propose("evt-1")
    assert (
        unassigned.blocked_reason == "connection_unusable" and unassigned.send_task_id is None
    )  # never assigned to the agent
    stack.connectors.add_grant(r.w.po, connection, r.w.agent)
    assigned = propose("evt-2")
    assert assigned.blocked_reason is None and assigned.send_task_id is not None
    stack.connectors.revoke_connection(r.w.po, connection, "unconfirmed")
    revoked = propose("evt-3")
    assert revoked.blocked_reason == "connection_unusable" and revoked.send_task_id is None
    assert PROPOSAL
