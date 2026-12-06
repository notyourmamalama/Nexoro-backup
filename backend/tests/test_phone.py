# ruff: noqa: E501
"""S4-T19a inbound phone with a MOCK Agent Identity over in-memory stores. Nothing touches the network and
nothing here is live evidence."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.comms.models import CallStatus, NumberState
from app.comms.phone import PhoneService
from app.comms.service import ChannelService, InboundService, WebhookRejected
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError
from app.skills.errors import ConflictError, UpstreamError
from tests.phone_mock import (
    AGENT_KEY,
    HOOKS,
    IDENTITY,
    NUMBER,
    ORG_KEY,
    SECRETS,
    PhoneApi,
    event,
    signed,
)
from tests.test_agentmail import Mail
from tests.test_channels_identity import Http
from tests.test_connectors import MEMBER, OWNER, VIEWER
from tests.test_slack import every_logger  # noqa: F401 - fixture


class Rig:
    """The production services over the in-memory stores, with the two Agent Identity connectors."""

    def __init__(self) -> None:
        self.m = m = Mail()
        m.clock.current = datetime.now(UTC)  # signatures are checked against the real clock
        self.api = PhoneApi()
        m.registry = ToolRegistry([self.api.org_provider, self.api.provider])
        m.connections = ConnectionService(
            m.repo, m.registry, m.cipher, m.clock.now, agents=m.agents
        )
        m.channels = ChannelService(m.chan_repo, m.connections, m.registry, m.agents)
        m.inbound = InboundService(m.chan_repo, m.repo, m.connections, m.registry, m.clock.now)
        self.phones = PhoneService(
            m.chan_repo, m.repo, m.connections, m.registry, m.agents, m.channels
        )
        self.org = m.connections.connect_api_key(OWNER, "agentidentity", "Org", ORG_KEY)
        agents = AgentService(m.agents)
        self.agent = agents.create(OWNER, AgentCreate(name="Reception", instructions="x")).id
        self.other = agents.create(OWNER, AgentCreate(name="Other", instructions="x")).id

    def provision(self, agent: UUID | None = None, who: Any = OWNER) -> Any:
        return self.phones.provision(who, self.org.id, agent or self.agent, IDENTITY)

    def phone_connection(self) -> Any:
        return self.m.connections.connect_api_key(OWNER, "agentidentity_phone", "Phone", AGENT_KEY)

    def receive(self, connection: Any, payload: dict[str, Any], **sign: Any) -> Any:
        return self.m.inbound.ingest(self.m.service(), connection.id, *signed(payload, **sign))


def test_missing_or_invalid_signature_is_rejected() -> None:
    r = Rig()
    number = r.provision()
    connection = r.phone_connection()
    channel = r.phones.link(OWNER, number.id, connection.id, HOOKS)
    headers, body = signed(event())
    for bad_headers, bad_body in (
        ({}, body),
        ({k: v for k, v in headers.items() if k != "x-aid-signature"}, body),
        ({**headers, "x-aid-signature": "v1=" + "0" * 64}, body),
        (headers, body + b" "),
        signed(event(), age=3600),
        signed(event(), secret="another-secret"),
    ):
        with pytest.raises(WebhookRejected):
            r.m.inbound.ingest(r.m.service(), connection.id, bad_headers, bad_body)
    assert r.m.chan_repo.list_events(OWNER, channel.id, 10) == []
    assert r.phones.calls(OWNER) == []
    assert (
        r.receive(connection, event()).status == "stored"
    )  # the same delivery, signed, is accepted
    [call] = r.phones.calls(OWNER)
    assert (call.status, call.caller) == (CallStatus.MISSED, "+15550100200")


def test_agent_key_cannot_provision_assign_or_release() -> None:
    r = Rig()
    number = r.provision()
    connection = r.phone_connection()
    assert r.api.provider.tools == ()  # nothing an agent could call
    before = len(r.api.requests)
    # the agent-key connection is refused as an organisation connection BEFORE any request is made
    with pytest.raises(ConflictError):
        r.phones.provision(OWNER, connection.id, r.other, IDENTITY)
    assert len(r.api.requests) == before
    # only the owner runs number operations
    for who in (MEMBER, VIEWER):
        for operation in (
            lambda w: r.provision(r.other, w),
            lambda w: r.phones.verify(w, number.id),
            lambda w: r.phones.move(w, number.id, r.other, "id_agent_2"),
            lambda w: r.phones.link(w, number.id, connection.id, HOOKS),
            lambda w: r.phones.release(w, number.id, number.id),
        ):
            with pytest.raises(PermissionDeniedError):
                operation(who)
    assert len(r.api.requests) == before
    # and the provider itself (mock) refuses an agent key; an organisation key cannot be a phone connection
    with pytest.raises(ProviderError):
        r.api.provider.provision_number(AGENT_KEY, IDENTITY, None, "request-1")
    with pytest.raises(UpstreamError):
        r.m.connections.connect_api_key(
            OWNER, "agentidentity_phone", "Wrong", ORG_KEY, "https://hooks.example.com"
        )


def test_default_incoming_action_is_auto_reject() -> None:
    r = Rig()
    number = r.provision()
    assert (number.state, number.number) == (NumberState.ACTIVE, NUMBER)
    [bought] = r.api.sent("POST", "/phone/numbers")
    assert b'"incoming_call_action": "auto_reject"' in bought.content
    assert bought.headers["idempotency-key"] == str(number.id)
    [saved] = r.api.sent("PUT", "/incoming-call-action")
    assert b'"auto_reject"' in saved.content
    assert len(r.api.sent("GET", "/incoming-call-action")) == 1  # read back, not assumed
    [voicemail] = r.api.sent("PUT", "/hosted-agent")
    assert b"leave_message" in voicemail.content and b"recorded" in voicemail.content
    for request in r.api.requests:
        assert b"auto_accept" not in request.content and b"hosted_agent" not in request.content
        assert "/calls" not in str(request.url)  # nothing is ever dialled


@pytest.mark.parametrize(
    "broken", ["reads_back_differently", "setting_refused", "voicemail_refused"]
)
def test_unconfirmed_incoming_action_leaves_number_unsafe(broken: str) -> None:
    r = Rig()
    if broken == "reads_back_differently":
        r.api.action_reads_back = "auto_accept"
    elif broken == "setting_refused":
        r.api.fail[("PUT", "/incoming-call-action")] = 503
    else:
        r.api.fail[("PUT", "/hosted-agent")] = 403
    number = r.provision()
    assert (number.state, number.verified_at) == (NumberState.UNSAFE, None)
    connection = r.phone_connection()
    with pytest.raises(
        ConflictError
    ):  # calls are never routed to a number not confirmed to decline
        r.phones.link(OWNER, number.id, connection.id, HOOKS)
    assert r.m.chan_repo.list_channels(OWNER) == []
    r.api.fail.clear()
    r.api.action_reads_back = "auto_reject"
    assert r.phones.verify(OWNER, number.id).state is NumberState.ACTIVE


def test_uncertain_provision_is_not_retried() -> None:
    r = Rig()
    r.api.fail[("POST", "/phone/numbers")] = 503
    with pytest.raises(UpstreamError):
        r.provision()
    assert len(r.api.sent("POST", "/phone/numbers")) == 1
    r.api.fail.clear()
    with pytest.raises(ConflictError):  # the uncertain purchase still holds the agent's one slot
        r.provision()
    assert len(r.api.sent("POST", "/phone/numbers")) == 1
    # a DEFINITE refusal bought nothing, so the owner may try again
    r.api.fail[("POST", "/phone/numbers")] = 403
    with pytest.raises(UpstreamError):
        r.provision(r.other)
    r.api.fail.clear()
    assert r.provision(r.other).state is NumberState.ACTIVE


def test_the_webhook_is_subscribed_once_with_the_organisation_key_at_link() -> None:
    r = Rig()
    number = r.provision()
    with pytest.raises(UpstreamError):  # connecting never subscribes with the agent key
        r.m.connections.connect_api_key(OWNER, "agentidentity_phone", "Early", AGENT_KEY, HOOKS)
    connection = r.phone_connection()
    assert r.api.sent("POST", "/webhooks") == []
    with pytest.raises(WebhookRejected):  # no secret yet: nothing is accepted
        r.receive(connection, event())
    r.api.fail[("POST", "/webhooks")] = 403
    with pytest.raises(UpstreamError):
        r.phones.link(OWNER, number.id, connection.id, HOOKS)
    assert r.m.chan_repo.list_channels(OWNER) == []
    r.api.fail.clear()
    r.phones.link(OWNER, number.id, connection.id, HOOKS)
    r.phones.link(OWNER, number.id, connection.id, HOOKS)  # no second subscription
    [_, sent] = r.api.sent("POST", "/webhooks")  # the refused one, then the one that worked
    assert sent.headers["authorization"] == f"Bearer {ORG_KEY}"
    body = json.loads(sent.content)
    assert body["identity_id"] == number.identity_id
    assert (
        body["url"] == f"{HOOKS}/api/v1/webhooks/channels/{OWNER.tenant.tenant_id}/{connection.id}"
    )
    assert r.receive(connection, event()).status == "stored"


def test_a_moved_number_can_be_linked_again_and_its_old_channel_stops() -> None:
    r = Rig()
    number = r.provision()
    old = r.phone_connection()
    first = r.phones.link(OWNER, number.id, old.id, HOOKS)
    moved = r.phones.move(OWNER, number.id, r.other, "id_agent_2")
    assert (moved.agent_id, moved.state) == (r.other, NumberState.ACTIVE)
    assert r.receive(old, event()).status == "ignored"
    new = r.phone_connection()
    second = r.phones.link(OWNER, number.id, new.id, HOOKS)
    assert second.id != first.id
    assert [a.agent_id for a in r.m.chan_repo.list_assignments(OWNER, channel_id=second.id)] == [
        r.other
    ]
    assert r.receive(new, event()).status == "stored"


@pytest.mark.usefixtures("every_logger")
def test_no_phone_route_or_log_line_returns_a_key_secret_or_transcript(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    r = Rig()
    h = Http(r.m)
    seen: list[str] = []

    def send(method: str, path: str, user: str, body: object = None) -> Any:
        response = h.send(method, path, user, body)
        seen.append(response.text)
        return response

    body = {"connection_id": str(r.org.id), "agent_id": str(r.agent), "identity_id": IDENTITY}
    assert send("POST", "/phone/numbers", "member_a", body).status_code == 403
    made = send("POST", "/phone/numbers", "owner_a", body)
    assert made.status_code == 201
    number = made.json()["id"]
    connection = r.phone_connection()
    assert (
        send(
            "POST",
            f"/phone/numbers/{number}/link",
            "owner_a",
            {"connection_id": str(connection.id), "webhook_base_url": HOOKS},
        ).status_code
        == 200
    )
    assert send("GET", f"/phone/numbers/{number}", "member_a").status_code == 403
    assert (
        send("POST", f"/phone/numbers/{number}/release-request", "owner_a").status_code == 503
    )  # no service identity
    spoken = {"entries": [{"party": "remote", "text": "SPOKEN-WORDS-123", "tsMs": 1}]}
    assert r.receive(connection, event("call.voicemail_left", transcript=spoken)).status == "stored"
    calls = send("GET", "/phone/calls", "member_a")
    assert calls.status_code == 200 and calls.json()[0]["has_voicemail"] is True
    assert send("GET", "/phone/calls", "viewer_a").status_code == 403
    r.api.fail[("PUT", "/incoming-call-action")] = 503
    assert send("POST", f"/phone/numbers/{number}/verify", "owner_a").status_code == 200
    everything = " ".join(seen) + caplog.text + repr(r.m.repo.list_events(OWNER, r.org.id, 50))
    assert "incoming action not confirmed" in caplog.text  # the capture is real, not silent
    for hidden in (*SECRETS, "SPOKEN-WORDS-123"):
        assert hidden not in everything
