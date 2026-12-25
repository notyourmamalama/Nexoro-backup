# ruff: noqa: E501, S101, S105, S106
"""Agent Identity as a mailbox provider (offline): the adapter over a scripted transport, with the real
connection service, credential cipher, tool executor, approval gate and channel services over in-memory
stores. Nothing here touches the network and no real identity is created."""

import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import Response

from app.comms.drafts import DraftJournal, InMemoryDraftLedger, LedgerDraftGate
from app.comms.models import ChannelStatus
from app.comms.repository import InMemoryChannelRepository
from app.comms.service import ChannelService, InboundService, WebhookRejected
from app.comms.webhook import WebhookError
from app.connectors import agentidentity
from app.connectors.agentidentity import (
    FIXED_HANDLE,
    HANDLE_VARIABLE,
    AgentIdentityProvider,
    verify_webhook,
)
from app.connectors.executor import ToolExecutor
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.execution.runner import TaskRunner
from app.skills.errors import ConflictError, InvalidReferenceError, UpstreamError
from app.tasks.models import ApprovalDecision, ApprovalStatus, TaskCreate
from tests.rbac_support import TENANT_A
from tests.sandbox_support import build_manager
from tests.test_agentmail import OWNER2, Mail
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER
from tests.test_gmail import MockTransport

API = agentidentity.API
LIST, DRAFT, SEND = agentidentity.LIST, agentidentity.DRAFT, agentidentity.SEND
KEY = "aid_live_SECRET-ORG-KEY"
ADDRESS = "research@acme.agent-identity.dev"
IDENTITY = "idn_1"
MAIL = f"{API}/identities/{IDENTITY}/mail"
MESSAGE = {
    "id": "msg_1",
    "thread_id": "th_1",
    "direction": "inbound",
    "from": [{"address": "jane@example.com", "name": "Jane"}],
    "to": [{"address": ADDRESS, "name": None}],
    "subject": "Hello",
    "text_body": "Please call me",
    "created_at": "2026-11-17T11:59:00Z",
}


class AID(Mail):
    """The shared mailbox rig, with Agent Identity as the provider."""

    def __init__(self) -> None:
        super().__init__()
        self.provider = AgentIdentityProvider(MockTransport(self.api))  # type: ignore[assignment]
        self.registry = ToolRegistry([self.provider])
        self.connections = ConnectionService(
            self.repo, self.registry, self.cipher, self.clock.now, agents=self.agents
        )
        self.chan_repo = InMemoryChannelRepository(self.clock.now)
        self.drafts = InMemoryDraftLedger(self.clock.now)
        agentidentity.bind_draft_gate(self.registry, LedgerDraftGate(self.chan_repo, self.drafts))
        self.channels = ChannelService(self.chan_repo, self.connections, self.registry, self.agents)
        self.inbound = InboundService(
            self.chan_repo, self.repo, self.connections, self.registry, self.clock.now
        )
        self.executor = self.make_executor()
        self.api.responses = {}
        self.script(f"{API}/me", {"actor_type": "user"})

    def make_executor(self, *, sandboxes: Any = None, usage: Any = None) -> ToolExecutor:
        # (the base class builds one before the stores below exist; AID replaces it right after)
        journal = DraftJournal(self.chan_repo, self.drafts) if hasattr(self, "drafts") else None
        return ToolExecutor(
            self.repo,
            self.registry,
            self.connections,
            self.agents,
            self.skills,
            self.task_repo,
            sandboxes=sandboxes,
            usage=usage,
            resource_guards={agentidentity.CONNECTOR_ID: self.channels.guard},
            journal=journal,
        )

    def script(self, prefix: str, body: dict[str, Any], status: int = 200) -> None:
        rest = {k: v for k, v in self.api.responses.items() if k != prefix}
        self.api.responses = {prefix: Response(status, json=body), **rest}

    def connect(self, who: Any = OWNER, webhook: bool = False) -> Any:
        return self.connections.connect_api_key(who, "agentidentity", "Acme identity", KEY)

    def identity(self) -> None:
        self.script(
            f"{API}/identities",
            {
                "id": IDENTITY,
                "handle": FIXED_HANDLE,
                "mailbox_address": ADDRESS,
                "status": "active",
            },
            201,
        )

    def research(self) -> UUID:
        return self.agent(name="Research Agent")

    def provisioned(self, can_send: bool = True) -> tuple[Any, UUID, UUID, Any]:  # type: ignore[override]
        connection, agent = self.connect(), self.research()
        self.identity()
        box = self.channels.provision(
            OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
        )
        if can_send:  # sending is a separate, explicit owner decision, never part of provisioning
            self.channels.set_send_permission(OWNER, box.id, agent, True)
        self.repo.add_grant(OWNER, connection.id, agent)
        skill = self.skill(agent, [LIST, DRAFT, SEND])
        return connection, agent, skill, box

    def requests(self, suffix: str, method: str | None = None) -> list[Any]:
        return [
            r
            for r in self.api.requests
            if str(r.url).split("?")[0].endswith(suffix) and method in (None, r.method)
        ]


@pytest.fixture
def m() -> AID:
    return AID()


def _send_call(m: AID, connection: Any, agent: UUID, skill: UUID, task: Any, **over: Any) -> Any:
    args = {"to": ["jane@example.com"], "subject": "Re: Hello", "text": "SENSITIVE-BODY", **over}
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


# ---------------------------------------------------------------- catalog and credentials


def test_tools_are_classified_a_draft_is_a_write_and_sending_is_sensitive() -> None:
    risks = {t.id: t.risk.value for t in agentidentity.TOOLS}
    assert risks == {LIST: "read", DRAFT: "write", SEND: "sensitive"}
    assert agentidentity.SPEC.auth_type.value == "api_key"


def test_the_org_key_is_sealed_never_returned_and_only_an_owner_enters_it(m: AID) -> None:
    connection = m.connect()
    assert KEY not in connection.model_dump_json() and KEY not in repr(connection)
    stored = m.repo.get_credential(OWNER, connection.id)
    assert stored is not None and KEY.encode() not in stored[0].ciphertext
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.connect(who)


def test_an_agent_key_or_a_bad_key_connects_nothing_and_leaks_nothing(m: AID) -> None:
    m.script(f"{API}/me", {"actor_type": "agent"})  # an agent key cannot create identities
    with pytest.raises(UpstreamError):
        m.connect()
    m.script(f"{API}/me", {"error": {"message": f"bad key {KEY}"}}, 401)
    with pytest.raises(UpstreamError):
        m.connect()
    assert m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10) == []


def test_the_key_check_names_its_reason_and_logs_only_fixed_words(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    cases: list[tuple[int, dict[str, Any], str, str]] = [
        (403, {"error": {"code": "x", "message": f"LEAK {KEY}"}}, "forbidden", "(forbidden)"),
        (200, {"actor_type": "agent"}, "not_org_key", "actor_type=agent"),
        (200, {"actor_type": "organization"}, "unexpected_actor", "actor_type=organization"),
        (
            200,
            {"actor_type": f"Bad {KEY}"},
            "unexpected_actor",
            "actor_type=other",
        ),  # never logged raw
        (200, {"org_id": "o"}, "unexpected_actor", "actor_type=other"),  # missing
        (401, {"error": {"message": KEY}}, "unauthorized", "(unauthorized)"),
        (500, {"detail": "boom"}, "provider_unavailable", "(provider_unavailable)"),
    ]
    for status, body, code, logged in cases:
        m.script(f"{API}/me", body, status)
        caplog.clear()
        with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
            with pytest.raises(ProviderError) as raised:
                m.provider.validate_key(KEY)
        assert raised.value.code == code, (status, body)
        assert logged in caplog.text
        assert KEY not in caplog.text and "LEAK" not in caplog.text and "Bearer" not in caplog.text
        with pytest.raises(
            UpstreamError
        ):  # through the connection service every case is the same 502
            m.connect()
    assert m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10) == []
    m.script(f"{API}/me", {"actor_type": "user"})
    m.provider.validate_key(
        KEY
    )  # an organisation key is still accepted, and nothing else was relaxed


def _refusal_log(m: AID, caplog: pytest.LogCaptureFixture, status: int, body: Any) -> str:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    m.api.responses = {f"{API}/me": Response(status, content=content)}
    caplog.clear()
    with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
        with pytest.raises(ProviderError):
            m.provider.validate_key(KEY)
    return " ".join(r.getMessage() for r in caplog.records if "refused a request" in r.getMessage())


def test_a_refusal_keeps_only_status_validity_code_and_request_id(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    body = {
        "error": {
            "code": "auth.forbidden",
            "message": f"LEAK {KEY} the owner is not verified",
            "request_id": "req_01HZ-abc.9",
            "retryable": False,
            "extra": "LEAK-EXTRA",
        }
    }
    line = _refusal_log(m, caplog, 403, body)
    assert (
        line
        == "provider refused a request: status=403 json=True code=auth.forbidden request_id=req_01HZ-abc.9"
    )
    for secret in (KEY, "LEAK", "owner is not verified", "Bearer", "retryable"):
        assert secret not in caplog.text
    with pytest.raises(ProviderError) as raised:  # the outcome and its code are unchanged
        m.provider.validate_key(KEY)
    assert raised.value.code == "forbidden"
    with pytest.raises(UpstreamError):
        m.connect()  # still the same 502, nothing stored
    assert m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"error": {"code": "Auth.Forbidden", "request_id": "r1"}},
            "json=True code=- request_id=r1",
        ),
        ({"error": {"code": "a" * 65, "request_id": "r" * 65}}, "json=True code=- request_id=-"),
        ({"error": {"code": 403, "request_id": ["x"]}}, "json=True code=- request_id=-"),
        (
            {"error": {"code": "ok.code", "request_id": "has space"}},
            "json=True code=ok.code request_id=-",
        ),
        ({"error": {"code": "bad code!", "request_id": "x\ny"}}, "json=True code=- request_id=-"),
        ({"error": "a string"}, "json=True code=- request_id=-"),
        ({"message": "no error object"}, "json=True code=- request_id=-"),
        (["not", "an", "object"], "json=True code=- request_id=-"),
        (b"<html>Access denied LEAK</html>", "json=False code=- request_id=-"),
        (b"", "json=False code=- request_id=-"),
    ],
)
def test_malformed_or_unexpected_error_bodies_are_dropped_and_never_logged(
    m: AID, caplog: pytest.LogCaptureFixture, body: Any, expected: str
) -> None:
    line = _refusal_log(m, caplog, 403, body)
    assert line == f"provider refused a request: status=403 {expected}"
    for rejected in (
        "Auth.Forbidden",
        "bad code",
        "has space",
        "LEAK",
        "<html>",
        "a string",
        "no error object",
    ):
        assert rejected not in caplog.text


def test_the_diagnostic_covers_every_provider_call_and_every_status(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    connection, agent = m.connect(), m.research()
    m.script(
        f"{API}/identities",
        {"error": {"code": "identity.limit_reached", "message": "LEAK", "request_id": "req_9"}},
        403,
    )
    caplog.clear()
    with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
        with pytest.raises(UpstreamError):
            m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    assert "status=403 json=True code=identity.limit_reached request_id=req_9" in caplog.text
    assert "LEAK" not in caplog.text and KEY not in caplog.text
    for status in (401, 404, 409, 429, 500):
        assert f"status={status} json=True" in _refusal_log(
            m, caplog, status, {"error": {"code": "x"}}
        )


def test_a_successful_check_still_requires_an_organisation_key_and_logs_nothing_extra(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.clear()
    with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
        m.provider.validate_key(KEY)  # actor_type "user": accepted
    assert caplog.text == ""
    m.script(f"{API}/me", {"actor_type": "agent"})
    with pytest.raises(ProviderError) as agent_key:
        m.provider.validate_key(KEY)
    assert agent_key.value.code == "not_org_key"  # authentication behaviour is unchanged


def _markers_log(caplog: pytest.LogCaptureFixture) -> str:
    return " ".join(r.getMessage() for r in caplog.records if "Cloudflare-shaped" in r.getMessage())


CLOUDFLARE_BODY = {
    "type": "https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/",
    "title": "Error 1010: LEAK-TITLE",
    "status": 403,
    "detail": "LEAK-DETAIL",
    "instance": "9f140b785e57c458",
    "error_code": 1010,
    "error_name": "LEAK-NAME",
    "ray_id": "9f140b785e57c458",
    "zone": "api.example.test",
    "cloudflare_error": True,
    "retryable": False,
    "what_you_should_do": "LEAK-ADVICE",
}


def test_every_agent_identity_request_carries_the_nexoro_user_agent(m: AID) -> None:
    from app import __version__

    connection, agent, skill, _ = m.provisioned()
    m.script(f"{MAIL}/messages", {"items": [MESSAGE]})
    m.script(f"{MAIL}/drafts", {"id": "d1"}, 201)
    m.invoke(connection, agent, skill, LIST, {})
    m.channels.sync_inbound(OWNER, m.chan_repo.list_channels(OWNER)[0].id)
    assert m.api.requests and agentidentity.USER_AGENT == f"Nexoro/{__version__}"
    assert {r.headers["user-agent"] for r in m.api.requests} == {agentidentity.USER_AGENT}
    assert all(KEY not in r.headers["user-agent"] for r in m.api.requests)


def test_other_providers_are_unchanged_and_send_no_nexoro_user_agent(m: AID) -> None:
    from pathlib import Path

    from app.connectors import agentmail
    from app.connectors.agentmail import AgentMailProvider

    other = Mail()  # the AgentMail rig
    other.script(f"{agentmail.API}/inboxes?", {"inboxes": []})
    other.inbox("bot@agentmail.to")
    other.provider.validate_key("am_live_x")
    seen = [r for r in other.api.requests if str(r.url).startswith(agentmail.API)]
    assert seen and all("nexoro" not in r.headers.get("user-agent", "").lower() for r in seen)
    assert isinstance(other.provider, AgentMailProvider)
    root = Path(agentidentity.__file__).parent
    others = [p for p in root.glob("*.py") if p.name != "agentidentity.py"]
    assert others and all("Nexoro/" not in p.read_text(encoding="utf-8") for p in others)


def test_cloudflare_shaped_json_is_recognised_as_evidence_and_nothing_else_is_logged(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    line = _refusal_log(m, caplog, 403, CLOUDFLARE_BODY)
    assert line == "provider refused a request: status=403 json=True code=- request_id=-"
    assert _markers_log(caplog) == (
        "Cloudflare-shaped error markers: cloudflare_error=True error_code=1010 ray_id=9f140b785e57c458"
    )
    for leaked in ("LEAK", "api.example.test", "retryable", KEY, "Bearer", "developers.cloudflare"):
        assert leaked not in caplog.text
    with pytest.raises(
        ProviderError
    ) as raised:  # the outcome does not change: still just forbidden
        m.provider.validate_key(KEY)
    assert raised.value.code == "forbidden"


def test_documented_provider_errors_still_parse_next_to_cloudflare_markers(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    body = {
        "error": {"code": "auth.forbidden", "request_id": "req_7", "message": "LEAK"},
        "ray_id": "abcdef1234567890",
    }
    line = _refusal_log(m, caplog, 403, body)
    assert (
        line
        == "provider refused a request: status=403 json=True code=auth.forbidden request_id=req_7"
    )
    assert (
        _markers_log(caplog)
        == "Cloudflare-shaped error markers: cloudflare_error=- error_code=- ray_id=abcdef1234567890"
    )
    plain = _refusal_log(
        m, caplog, 403, {"error": {"code": "auth.forbidden", "request_id": "req_7"}}
    )
    assert "auth.forbidden" in plain and _markers_log(caplog) == ""  # no markers, no extra line


@pytest.mark.parametrize(
    "body",
    [
        {"cloudflare_error": "true", "error_code": "1010", "ray_id": 12345},  # wrong types
        {"cloudflare_error": 1, "error_code": True, "ray_id": ["x"]},  # truthy but not bool/int
        {"error_code": 0, "ray_id": "short"},  # out of range, too short
        {"error_code": -1010, "ray_id": "a" * 33},  # negative, oversized
        {"error_code": 99999, "ray_id": "has space1234"},  # too large, unsafe characters
        {"error_code": 10.5, "ray_id": "ray\nid123456"},  # float, embedded newline
        {"error_code": 10**30, "ray_id": "<script>alert(1)</script>"},  # huge, malicious
        {"error_code": None, "ray_id": None, "cloudflare_error": None},
        {"cloudflare_error": False},  # an explicit false is not a marker
    ],
)
def test_invalid_oversized_wrong_type_and_malicious_markers_are_discarded(
    m: AID, caplog: pytest.LogCaptureFixture, body: dict[str, Any]
) -> None:
    line = _refusal_log(m, caplog, 403, body)
    assert line == "provider refused a request: status=403 json=True code=- request_id=-"
    assert _markers_log(caplog) == ""  # nothing valid, so nothing extra is logged
    for rejected in ("script", "has space", "short", "1010", "alert"):
        assert rejected not in caplog.text


def test_no_secret_or_body_content_reaches_the_logs_for_any_refusal_shape(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    bodies: list[Any] = [
        CLOUDFLARE_BODY,
        b"<html>LEAK-HTML</html>",
        {"error": {"code": "auth.forbidden", "message": f"LEAK {KEY}", "request_id": "r1"}},
        {"title": f"Bearer {KEY}", "ray_id": "9f140b785e57c458"},
    ]
    for body in bodies:
        _refusal_log(m, caplog, 403, body)
        assert KEY not in caplog.text and "LEAK" not in caplog.text and "Bearer" not in caplog.text
        assert "@" not in caplog.text  # no address of any kind


def test_only_a_successful_me_answer_with_actor_type_user_validates_the_key(m: AID) -> None:
    for status, body in [
        (200, {"actor_type": "user"}),
    ]:
        m.script(f"{API}/me", body, status)
        m.provider.validate_key(KEY)
    refusals: list[tuple[int, dict[str, Any], str]] = [
        (403, CLOUDFLARE_BODY, "forbidden"),  # Cloudflare-shaped evidence never validates anything
        (200, {"actor_type": "agent", "cloudflare_error": True}, "not_org_key"),
        (200, {"actor_type": "organization"}, "unexpected_actor"),
        (200, {"cloudflare_error": True, "ray_id": "9f140b785e57c458"}, "unexpected_actor"),
        (401, {"error": {"code": "auth.unauthorized"}}, "unauthorized"),
    ]
    for status, body, code in refusals:
        m.script(f"{API}/me", body, status)
        with pytest.raises(ProviderError) as refused:
            m.provider.validate_key(KEY)
        assert refused.value.code == code


def test_a_network_failure_and_a_malformed_answer_keep_their_own_codes(m: AID) -> None:
    class Down:
        def request(self, *a: Any, **k: Any) -> Any:
            raise ProviderError("provider_unavailable")

    m.provider._transport = Down()  # noqa: SLF001
    with pytest.raises(ProviderError) as down:
        m.provider.validate_key(KEY)
    assert down.value.code == "provider_unavailable"
    m.provider._transport = MockTransport(m.api)  # noqa: SLF001
    m.api.responses = {f"{API}/me": Response(200, content=b"not json")}
    with pytest.raises(ProviderError) as bad:
        m.provider.validate_key(KEY)
    assert bad.value.code == "provider_bad_response"


def test_inbound_webhook_registration_is_unsupported_so_a_connection_asking_for_one_fails_closed(
    m: AID,
) -> None:
    with pytest.raises(UpstreamError):
        m.connections.connect_api_key(OWNER, "agentidentity", "x", KEY, "https://hooks.example.com")
    assert m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10) == []


# ---------------------------------------------------------------- provisioning


def test_provisioning_links_the_identity_to_the_existing_agent_idempotently(m: AID) -> None:
    connection, agent = m.connect(), m.agent(name="Research Agent")
    m.identity()
    box = m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert (box.address, box.external_id, box.status, box.shared) == (
        ADDRESS,
        IDENTITY,
        ChannelStatus.ACTIVE,
        False,
    )
    [grant] = m.channels.assignments(OWNER, channel_id=box.id)
    assert (grant.agent_id, grant.can_send) == (agent, False)  # the Nexoro agent id is unchanged
    [created] = m.requests("/identities", "POST")
    assert json.loads(created.content) == {"handle": FIXED_HANDLE, "display_name": "Research Agent"}
    assert created.headers["idempotency-key"].startswith("nx-")
    assert created.headers["authorization"] == f"Bearer {KEY}"  # server side only
    again = m.channels.provision(
        OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert again.id == box.id and len(m.requests("/identities", "POST")) == 1  # no second request
    expected = (
        "nx-"
        + hashlib.sha256(f"{TENANT_A}|{connection.id}|{FIXED_HANDLE}".encode()).hexdigest()[:40]
    )
    assert (
        created.headers["idempotency-key"] == expected
    )  # the provider idempotency key is unchanged


def test_only_an_owner_provisions_and_never_across_tenants(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.channels.provision(who, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    with pytest.raises(TenantNotFoundError):
        m.channels.provision(OWNER_B, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    assert m.chan_repo.list_channels(OWNER) == [] and not m.requests("/identities", "POST")


def test_the_adapter_still_refuses_a_handle_the_provider_would_reject(m: AID) -> None:
    for handle in ("Research", "a b", "-x", "x--y", "x" * 64):
        with pytest.raises(ProviderError) as raised:
            m.provider.create_inbox(KEY, handle, "R", "nx-key")
        assert raised.value.code == "bad_request"
    assert not m.requests("/identities", "POST")


@pytest.mark.parametrize("status", [402, 403, 409, 429, 500, 503])
def test_a_provider_failure_while_provisioning_stores_nothing_and_leaks_nothing(
    m: AID, status: int
) -> None:
    connection, agent = m.connect(), m.research()
    m.script(f"{API}/identities", {"error": {"message": f"LEAK {KEY}"}}, status)
    # a taken name (409) is permanent, so it is a conflict the owner can read, not an outage
    with pytest.raises(ConflictError if status == 409 else UpstreamError) as raised:
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    assert KEY not in repr(raised.value) and m.chan_repo.list_channels(OWNER) == []


def test_a_timeout_and_a_malformed_answer_are_normalised(m: AID) -> None:
    connection, agent = m.connect(), m.research()

    class Down:
        def request(self, *a: Any, **k: Any) -> Any:
            raise ProviderError("provider_unavailable")

    m.provider._transport = Down()  # noqa: SLF001 - the transport is the seam under test
    with pytest.raises(UpstreamError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    m.provider._transport = MockTransport(m.api)  # noqa: SLF001
    m.script(f"{API}/identities", {"id": IDENTITY}, 201)  # no mailbox_address: refuse to guess
    with pytest.raises(UpstreamError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "R", agent_id=agent)
    assert m.chan_repo.list_channels(OWNER) == []


# ---------------------------------------------------------------- reading, drafting, sending


def test_an_agent_reads_only_its_own_mailbox(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})
    out = m.invoke(connection, agent, skill, LIST, {"limit": 5})
    assert out.execution.status is ExecutionStatus.SUCCEEDED
    assert out.output == {
        "messages": [
            {
                "message_id": "msg_1",
                "thread_id": "th_1",
                "subject": "Hello",
                "preview": "Please call me",
                "timestamp": "2026-11-17T11:59:00Z",
                "from": "jane@example.com",
            }
        ]
    }
    hijack = m.invoke(connection, agent, skill, LIST, {"inbox_id": "idn_victim"})
    assert hijack.execution.error_code == "invalid_input"
    other = m.agent(name="other")
    m.repo.add_grant(OWNER, connection.id, other)
    denied = m.invoke(connection, other, m.skill(other, [LIST]), LIST, {})
    assert denied.execution.status is ExecutionStatus.DENIED
    assert all("idn_victim" not in str(r.url) for r in m.api.requests)


def test_a_draft_is_prepared_without_sending_and_needs_no_send_permission(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned(can_send=False)
    m.script(f"{MAIL}/drafts", {"id": "draft_1", "thread_id": "th_9"}, 201)
    out = m.invoke(  # no inbound email behind it: there is no ledger operation, so no draft at all
        connection,
        agent,
        skill,
        DRAFT,
        {
            "to": ["jane@example.com"],
            "subject": "Re: Hello",
            "text": "Draft body",
            "reply_to": "msg_1",
        },
    )
    assert out.execution.status is ExecutionStatus.DENIED
    assert out.execution.error_code == "draft_requires_inbound_event"
    assert not m.requests("/drafts", "POST") and not m.requests("/send")  # nothing left the mailbox


def test_sending_without_the_send_permission_is_denied_before_any_approval(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned(can_send=False)
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEND]))
    out = _send_call(m, connection, agent, skill, task)
    assert out.execution.status is ExecutionStatus.DENIED
    assert out.execution.error_code == "send_not_permitted" and out.approval_id is None
    assert not m.requests("/send")


def test_sending_needs_a_human_approval_of_the_exact_payload_and_runs_once(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{MAIL}/send", {**MESSAGE, "id": "msg_sent", "direction": "outbound"}, 202)
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEND]))
    first = _send_call(m, connection, agent, skill, task)
    assert first.execution.status is ExecutionStatus.DENIED and first.approval_id is not None
    assert not m.requests("/send")  # blocked: nothing was sent without approval
    [pending] = m.tasks.list_approvals(OWNER, task_id=task.id, status=ApprovalStatus.PENDING)
    assert IDENTITY in pending.model_dump_json()  # the approver sees the RESOLVED identity
    m.tasks.approve(OWNER2, pending.id, ApprovalDecision(payload_digest=pending.payload_digest))
    swapped = _send_call(m, connection, agent, skill, task, text="something else entirely")
    assert swapped.execution.status is ExecutionStatus.DENIED and not m.requests("/send")
    done = _send_call(m, connection, agent, skill, task)
    assert done.execution.status is ExecutionStatus.SUCCEEDED
    assert done.output["message_id"] == "msg_sent"
    [sent] = m.requests("/send", "POST")
    assert sent.headers["idempotency-key"].startswith("nx-")
    assert _send_call(m, connection, agent, skill, task).execution.status is ExecutionStatus.DENIED
    assert len(m.requests("/send")) == 1  # single use


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "unauthorized"),
        (402, "plan_limit"),
        (429, "rate_limited"),
        (503, "provider_unavailable"),
    ],
)
def test_tool_failures_carry_fixed_codes_and_no_provider_text(
    m: AID, status: int, code: str
) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{MAIL}/messages", {"error": {"message": f"LEAK {KEY}"}}, status)
    out = m.invoke(connection, agent, skill, LIST, {})
    assert out.execution.status is ExecutionStatus.FAILED and out.execution.error_code == code
    assert KEY not in out.execution.model_dump_json()


# ---------------------------------------------------------------- inbound: pull and webhook


def test_pulling_stores_each_inbound_message_once_and_ignores_the_agents_own_mail(m: AID) -> None:
    _, _, _, box = m.provisioned()
    own = {**MESSAGE, "id": "msg_own", "from": [{"address": ADDRESS.upper(), "name": None}]}
    second = {**MESSAGE, "id": "msg_2", "subject": "Second", "text_body": "x" * 30_000}
    m.script(f"{MAIL}/messages", {"items": [MESSAGE, own, second], "next_cursor": None})
    assert m.channels.sync_inbound(OWNER, box.id) == {"stored": 2, "duplicate": 0}
    assert m.channels.sync_inbound(OWNER, box.id) == {
        "stored": 0,
        "duplicate": 2,
    }  # a duplicate delivery
    events = m.channels.events(OWNER, box.id)
    assert {e.message_id for e in events} == {"msg_1", "msg_2"}
    assert all(e.status.value == "received" for e in events)
    assert max(len(e.text) for e in events) <= 20_000  # stored bounded
    sync_request = m.requests("/messages", "GET")[0]
    assert sync_request.url.params["limit"] == "50"


def test_pulling_is_tenant_scoped_and_permission_checked(m: AID) -> None:
    _, _, _, box = m.provisioned()
    m.script(f"{MAIL}/messages", {"items": [MESSAGE]})
    with pytest.raises(TenantNotFoundError):
        m.channels.sync_inbound(OWNER_B, box.id)
    with pytest.raises(PermissionDeniedError):
        m.channels.sync_inbound(VIEWER, box.id)
    assert m.channels.sync_inbound(MEMBER, box.id)["stored"] == 1
    m.channels.deactivate(OWNER, box.id)
    with pytest.raises(ConflictError):
        m.channels.sync_inbound(OWNER, box.id)


def test_a_failing_provider_during_a_pull_stores_nothing(m: AID) -> None:
    _, _, _, box = m.provisioned()
    m.script(f"{MAIL}/messages", {"error": {"message": KEY}}, 503)
    with pytest.raises(UpstreamError):
        m.channels.sync_inbound(OWNER, box.id)
    assert m.channels.events(OWNER, box.id) == []


def _signed(
    secret: str, event_id: str = "evt_1", age: int = 0, body: bytes = b'{"type":"mail.received"}'
) -> tuple[dict[str, str], bytes]:
    import hashlib
    import hmac

    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    stamp = str(int(now.timestamp()) - age)
    mac = hmac.new(secret.encode(), f"req_1.{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return {
        "x-aid-event-id": event_id,
        "x-aid-request-id": "req_1",
        "x-aid-timestamp": stamp,
        "x-aid-signature": f"v1={mac}",
    }, body


NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)


def test_the_documented_signature_scheme_accepts_only_authentic_fresh_deliveries() -> None:
    headers, body = _signed("whsec_abc")
    assert verify_webhook("whsec_abc", headers, body, NOW) == "evt_1"
    for bad in (
        {**headers, "x-aid-signature": "v1=" + "0" * 64},  # wrong signature
        {k: v for k, v in headers.items() if k != "x-aid-signature"},  # missing header
        {**headers, "x-aid-timestamp": "not-a-number"},
    ):
        with pytest.raises(WebhookError):
            verify_webhook("whsec_abc", bad, body, NOW)
    with pytest.raises(WebhookError):
        verify_webhook("whsec_abc", headers, body + b" ", NOW)  # the body was altered
    with pytest.raises(WebhookError):
        verify_webhook("whsec_other", headers, body, NOW)
    stale, stale_body = _signed("whsec_abc", age=600)
    with pytest.raises(WebhookError):
        verify_webhook("whsec_abc", stale, stale_body, NOW)  # outside the five-minute window
    rotated = {**headers, "x-aid-signature": "v1=" + "1" * 64 + " " + headers["x-aid-signature"]}
    assert verify_webhook("whsec_abc", rotated, body, NOW) == "evt_1"  # a rotation overlap


def test_a_webhook_delivery_for_this_provider_is_rejected_until_parsing_is_confirmed(
    m: AID,
) -> None:
    connection = m.connect()
    headers, body = _signed("whsec_abc")
    with pytest.raises(WebhookRejected):  # no webhook secret was ever registered: fail closed
        m.inbound.ingest(m.service(), connection.id, headers, body)
    with pytest.raises(ProviderError):
        m.provider.parse_event({"type": "mail.received"})


# ---------------------------------------------------------------- stage 2.1: one safe, idempotent identity


def _identities(m: AID) -> int:
    return len(m.requests("/identities", "POST"))


def test_an_identity_the_agent_already_has_is_returned_without_a_provider_call(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    first = m.channels.provision(
        OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert _identities(m) == 1
    before = len(m.api.requests)
    same = m.channels.provision(
        OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert same.id == first.id and (same.address, same.external_id) == (ADDRESS, IDENTITY)
    assert len(m.api.requests) == before  # not one request of any kind reached the provider


def test_repeated_requests_create_one_channel_and_one_assignment(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    ids = {
        m.channels.provision(
            OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
        ).id
        for _ in range(4)
    }
    assert len(ids) == 1 and _identities(m) == 1
    assert len(m.chan_repo.list_channels(OWNER)) == 1
    assert len(m.channels.assignments(OWNER, agent_id=agent)) == 1


def test_another_agents_channel_is_never_reused_or_taken_over(m: AID) -> None:
    connection, first_agent = m.connect(), m.research()
    m.identity()
    mine = m.channels.provision(
        OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=first_agent
    )
    other = m.research()  # a second agent that the handle also names
    with pytest.raises(
        ConflictError
    ):  # the provider hands back the SAME identity: it is not this agent's
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=other)
    assert [c.id for c in m.chan_repo.list_channels(OWNER)] == [mine.id]
    assert {a.agent_id for a in m.channels.assignments(OWNER)} == {first_agent}
    assert m.channels.assignments(OWNER, agent_id=other) == []


def test_another_connections_channel_is_not_a_match(m: AID) -> None:
    first_connection, agent = m.connect(), m.research()
    m.identity()
    first = m.channels.provision(
        OWNER, first_connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    second_connection = m.connect()
    m.script(
        f"{API}/identities",
        {
            "id": "idn_2",
            "handle": FIXED_HANDLE,
            "mailbox_address": "second@acme.agent-identity.dev",
        },
        201,
    )
    second = m.channels.provision(
        OWNER, second_connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert second.id != first.id and second.connection_id == second_connection.id
    assert _identities(m) == 2  # the first connection's link was not reused for the second
    again = m.channels.provision(
        OWNER, first_connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert again.id == first.id and _identities(m) == 2  # each connection reuses its own


def test_another_tenants_channel_is_never_exposed_or_reused(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    box = m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    with pytest.raises(TenantNotFoundError):
        m.channels.provision(OWNER_B, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert m.channels.list_channels(OWNER_B) == []
    assert box.id not in {c.id for c in m.chan_repo.list_channels(OWNER_B)}
    assert _identities(m) == 1


def test_concurrent_requests_cannot_create_duplicate_links(m: AID) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    connection, agent = m.connect(), m.research()
    m.identity()
    gate = threading.Barrier(2, timeout=10)
    inner = MockTransport(m.api)

    class Racing:
        """Both requests have passed the reuse check before either one reaches the provider."""

        def request(self, method: str, url: str, **kw: Any) -> Any:
            if method == "POST" and url.endswith("/identities"):
                gate.wait()
            return inner.request(method, url, **kw)

    m.provider._transport = Racing()  # noqa: SLF001

    def provision() -> Any:
        return m.channels.provision(
            OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
        )

    with ThreadPoolExecutor(2) as pool:
        results = [f.result(timeout=20) for f in [pool.submit(provision), pool.submit(provision)]]
    assert (
        _identities(m) == 2
    )  # both really raced: each reached the provider before any link existed
    assert results[0].id == results[1].id  # both callers got the one channel
    assert len(m.chan_repo.list_channels(OWNER)) == 1
    [grant] = m.channels.assignments(OWNER, agent_id=agent)
    assert (grant.agent_id, grant.can_send) == (agent, False)
    keys = {r.headers["idempotency-key"] for r in m.requests("/identities", "POST")}
    assert (
        len(keys) == 1
    )  # the provider saw the same idempotency key twice, so it makes one identity


@pytest.mark.parametrize(
    "handle",
    [
        "research",
        "Research-Agent",
        "other-agent",
        "research-agent2",
        "research_agent",
        " research-agent",
        "",
    ],
)
def test_the_backend_rejects_any_handle_but_the_fixed_one(m: AID, handle: str) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    with pytest.raises(InvalidReferenceError):
        m.channels.provision(OWNER, connection.id, handle, "Research Agent", agent_id=agent)
    assert _identities(m) == 0 and m.chan_repo.list_channels(OWNER) == []


def test_the_environment_names_its_one_handle_and_every_other_is_refused(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HANDLE_VARIABLE, "staging-research-agent")
    connection = m.connect()
    m.identity()
    staging = m.agent(name="Staging Research Agent")
    with pytest.raises(InvalidReferenceError):  # the default name is no longer allowed here
        m.channels.provision(
            OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=m.research()
        )
    assert _identities(m) == 0
    box = m.channels.provision(
        OWNER, connection.id, "staging-research-agent", "Staging Research Agent", agent_id=staging
    )
    again = m.channels.provision(
        OWNER, connection.id, "staging-research-agent", "Staging Research Agent", agent_id=staging
    )
    assert again.id == box.id and _identities(m) == 1  # one mailbox per agent, never a second


def test_a_malformed_handle_setting_allows_nothing(m: AID, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HANDLE_VARIABLE, "Not A Handle")
    connection, agent = m.connect(), m.research()
    m.identity()
    with pytest.raises(InvalidReferenceError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert _identities(m) == 0 and m.chan_repo.list_channels(OWNER) == []


def test_the_fixed_handle_is_only_for_the_agent_it_names_and_never_shared(m: AID) -> None:
    connection = m.connect()
    m.identity()
    support = m.agent(name="Customer Support Agent")
    with pytest.raises(InvalidReferenceError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Support", agent_id=support)
    with pytest.raises(InvalidReferenceError):  # a shared channel (no agent) is refused too
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Shared")
    assert _identities(m) == 0 and m.chan_repo.list_channels(OWNER) == []


def test_sending_stays_disabled_at_provisioning_and_is_never_flipped_by_a_repeat(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    with pytest.raises(InvalidReferenceError):  # the backend refuses to provision with sending on
        m.channels.provision(
            OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent, can_send=True
        )
    assert _identities(m) == 0
    box = m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    [grant] = m.channels.assignments(OWNER, channel_id=box.id)
    assert grant.can_send is False
    m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert (
        m.channels.assignments(OWNER, channel_id=box.id)[0].can_send is False
    )  # a repeat never enables it
    m.channels.set_send_permission(
        OWNER, box.id, agent, True
    )  # only an explicit owner decision does
    m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert (
        m.channels.assignments(OWNER, channel_id=box.id)[0].can_send is True
    )  # and a repeat leaves it alone


def test_a_failed_attempt_can_be_retried_and_reuses_the_same_provider_key(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.script(f"{API}/identities", {"error": {"code": "internal.error", "request_id": "r1"}}, 500)
    with pytest.raises(UpstreamError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert m.chan_repo.list_channels(OWNER) == []  # nothing local was written
    m.identity()
    box = m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    keys = [r.headers["idempotency-key"] for r in m.requests("/identities", "POST")]
    assert (
        len(keys) == 2 and keys[0] == keys[1]
    )  # the retry is the provider's duplicate, not a new identity
    assert box.external_id == IDENTITY


# ---------------------------------------------------------------- provisioning timeout and failure diagnostics


class Recording:
    """A transport that remembers whether each call asked for its own timeout."""

    def __init__(self, api: Any) -> None:
        self.inner = MockTransport(api)
        self.calls: list[tuple[str, str, Any]] = []

    def request(self, method: str, url: str, **kw: Any) -> Any:
        self.calls.append((method, url.split("?")[0], kw.pop("timeout", "default")))
        return self.inner.request(method, url, **kw)


def test_only_identity_creation_asks_for_thirty_seconds_every_other_call_uses_the_default(
    m: AID,
) -> None:
    recording = Recording(m.api)
    m.provider._transport = recording  # noqa: SLF001
    assert agentidentity.IDENTITY_CREATE_TIMEOUT == 30.0
    connection, agent, skill, box = m.provisioned(can_send=True)  # connect (/me) + create + grants
    m.script(f"{MAIL}/messages", {"items": [MESSAGE]})
    m.script(f"{MAIL}/drafts", {"id": "d1"}, 201)
    m.script(f"{MAIL}/send", {**MESSAGE, "id": "sent"}, 202)
    m.invoke(connection, agent, skill, LIST, {})
    m.channels.sync_inbound(OWNER, box.id)
    m.provider.validate_key(KEY)
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEND]))
    _send_call(m, connection, agent, skill, task)  # held for approval: still a provider-free call
    asked = [(method, url.rsplit("/v1", 1)[1], timeout) for method, url, timeout in recording.calls]
    assert [c for c in asked if c[2] != "default"] == [("POST", "/identities", 30.0)]
    assert {c[1] for c in asked if c[2] == "default"} >= {
        "/me",
        f"/identities/{IDENTITY}/mail/messages",
    }


def test_other_connectors_never_ask_for_a_timeout() -> None:
    from app.connectors import agentmail

    other = Mail()
    recording = Recording(other.api)
    other.provider._transport = recording  # noqa: SLF001
    other.script(f"{agentmail.API}/inboxes?", {"inboxes": []})
    other.inbox("bot@agentmail.to")
    other.provider.validate_key("am_live_x")
    other.provider.create_inbox("am_live_x", "bot", "Bot", "nx-1")
    assert recording.calls and all(timeout == "default" for _, _, timeout in recording.calls)


class Failing:
    """Fails the way the real transport does, after a scripted amount of time."""

    def __init__(self, reason: str | None, clock: list[float], took: float) -> None:
        self.reason, self.clock, self.took = reason, clock, took

    def request(self, *a: Any, **k: Any) -> Any:
        self.clock[0] += self.took
        raise ProviderError("provider_unavailable", self.reason)


@pytest.mark.parametrize(
    "reason", ["timeout", "tls", "dns", "reset", "unreachable", "protocol", "network"]
)
def test_a_failure_before_any_answer_logs_its_reason_and_elapsed_time_only(
    m: AID, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    connection, agent = m.connect(), m.research()
    m.provider._transport = Failing(reason, clock, 30.25)  # noqa: SLF001
    caplog.clear()
    with caplog.at_level("WARNING"):
        with pytest.raises(UpstreamError) as raised:
            m.channels.provision(
                OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
            )
    assert (
        f"provider request failed before any answer: reason={reason} elapsed_ms=30250"
        in caplog.text
    )
    assert (
        "channel provisioning failed (provider_unavailable)" in caplog.text
    )  # the existing line, unchanged
    for secret in (KEY, "Bearer", "api.agent-identity.dev", "/identities", FIXED_HANDLE):
        assert secret not in caplog.text and secret not in repr(raised.value)
    assert m.chan_repo.list_channels(OWNER) == []  # nothing stored


def test_an_unknown_or_hostile_reason_is_never_logged(
    m: AID, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    for hostile in (None, f"LEAK {KEY}", "TIMEOUT", "time\nout", "x" * 500):
        m.provider._transport = Failing(hostile, clock, 0.5)  # noqa: SLF001
        caplog.clear()
        with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
            with pytest.raises(ProviderError):
                m.provider.validate_key(KEY)
        assert "reason=unknown elapsed_ms=500" in caplog.text
        assert "LEAK" not in caplog.text and KEY not in caplog.text and "x" * 20 not in caplog.text


def test_the_request_body_and_idempotency_key_are_unchanged_by_the_longer_timeout(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    m.identity()
    m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    [created] = m.requests("/identities", "POST")
    expected = (
        "nx-"
        + hashlib.sha256(f"{TENANT_A}|{connection.id}|{FIXED_HANDLE}".encode()).hexdigest()[:40]
    )
    assert created.headers["idempotency-key"] == expected
    assert json.loads(created.content) == {
        "handle": "research-agent",
        "display_name": "Research Agent",
    }
    assert created.headers["authorization"] == f"Bearer {KEY}" and created.headers[
        "user-agent"
    ].startswith("Nexoro/")


def test_a_retry_after_a_timeout_sends_the_same_key_and_body_and_links_once(m: AID) -> None:
    connection, agent = m.connect(), m.research()
    clock = [0.0]
    good = m.provider._transport  # noqa: SLF001
    m.provider._transport = Failing("timeout", clock, 30.0)  # noqa: SLF001
    with pytest.raises(UpstreamError):
        m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    assert m.chan_repo.list_channels(OWNER) == []
    m.provider._transport = good  # noqa: SLF001
    m.identity()
    box = m.channels.provision(OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent)
    again = m.channels.provision(
        OWNER, connection.id, FIXED_HANDLE, "Research Agent", agent_id=agent
    )
    assert again.id == box.id and len(m.chan_repo.list_channels(OWNER)) == 1
    [only] = m.requests("/identities", "POST")  # the failed try never reached the recorder
    assert (
        only.headers["idempotency-key"]
        == "nx-"
        + hashlib.sha256(f"{TENANT_A}|{connection.id}|{FIXED_HANDLE}".encode()).hexdigest()[:40]
    )


# ---------------------------------------------------------------- the pull explains a silent zero (counts and fixed words only)


def _pull(
    m: AID, caplog: pytest.LogCaptureFixture, body: dict[str, Any]
) -> tuple[str, dict[str, int]]:
    _, _, _, box = m.provisioned()
    m.script(f"{MAIL}/messages", body)
    caplog.clear()
    with caplog.at_level("INFO", logger="nexoro.connectors.agentidentity"):
        result = m.channels.sync_inbound(OWNER, box.id)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("mailbox pull:")]
    assert len(lines) == 1  # exactly one summary line per pull
    return lines[0], result


def test_a_pull_logs_what_came_back_and_why_each_item_was_or_was_not_used(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    own = {**MESSAGE, "id": "msg_own", "from": [{"address": ADDRESS, "name": None}]}
    line, result = _pull(m, caplog, {"items": [MESSAGE, own], "next_cursor": None})
    assert line == (
        "mailbox pull: keys=items,next_cursor other_keys=0 items=list returned=2 usable=1 "
        "skipped(not_object=0,no_id=0,no_sender=0,own_address=1) id_types=str:2 from_types=list:2"
    )
    assert result == {"stored": 1, "duplicate": 0}  # the pull itself behaves exactly as before


def test_an_empty_list_a_missing_list_and_a_wrong_wrapper_are_told_apart(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    empty, _ = _pull(m, caplog, {"items": [], "next_cursor": None})
    assert "items=list returned=0 usable=0" in empty
    other = AID()  # a fresh rig: the provider answers with another wrapper key
    wrapped, result = _pull(other, caplog, {"messages": [MESSAGE]})
    assert "keys=messages other_keys=0 items=none returned=0 usable=0" in wrapped
    assert result == {"stored": 0, "duplicate": 0}


def test_items_of_an_unexpected_shape_are_counted_by_kind(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    items = [
        {**MESSAGE, "id": "a", "from": "jane@example.com"},  # sender as a plain string
        {**MESSAGE, "id": 7},  # id that is not a string
        {**MESSAGE, "id": "c", "from": []},  # no sender at all
        {**MESSAGE, "id": "d", "from": {"address": "x@y.co"}},  # sender as an object
        "not an object",
        3,
    ]
    line, result = _pull(m, caplog, {"items": items})
    assert "returned=6 usable=0" in line
    assert "skipped(not_object=2,no_id=1,no_sender=3,own_address=0)" in line
    assert "id_types=number:1,str:3" in line and "from_types=list:2,object:1,str:1" in line
    assert result == {"stored": 0, "duplicate": 0}


def test_the_pull_summary_never_contains_content_names_or_secrets(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    hostile = {
        "LEAK-KEY": 1,
        "Bad Key": 2,
        "x" * 80: 3,
        "ok_key": 4,
        "items": [
            {
                "id": "LEAK-ID",
                "from": [{"address": "leak-sender@example.com", "name": f"LEAK {KEY}"}],
                "subject": "LEAK-SUBJECT",
                "text_body": "LEAK-BODY",
                "created_at": "2026-11-17T11:59:00Z",
            }
        ],
    }
    line, _ = _pull(m, caplog, hostile)
    assert "keys=items,ok_key other_keys=3" in line  # a hostile key name is counted, never printed
    for leaked in (
        "LEAK",
        "leak-sender",
        "example.com",
        "Bad Key",
        "x" * 20,
        KEY,
        "Bearer",
        ADDRESS,
    ):
        assert leaked not in caplog.text


def test_a_provider_failure_during_a_pull_still_logs_no_summary_and_stores_nothing(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    _, _, _, box = m.provisioned()
    m.script(f"{MAIL}/messages", {"error": {"code": "internal.error"}}, 503)
    caplog.clear()
    with caplog.at_level("INFO", logger="nexoro.connectors.agentidentity"):
        with pytest.raises(UpstreamError):
            m.channels.sync_inbound(OWNER, box.id)
    assert "mailbox pull:" not in caplog.text and m.channels.events(OWNER, box.id) == []


# ---------------------------------------------------------------- receiving path: mail.received events + threads

THREADS = f"{API}/identities/{IDENTITY}/mail/threads"


def _event(
    message: str, thread: str, identity: str | None = IDENTITY, **over: Any
) -> dict[str, Any]:
    return {
        "id": f"evt_{message}",
        "type": "mail.received",
        "identity_id": identity,
        "aggregate_type": "mail_message",
        "aggregate_id": message,
        "payload": {"messageId": message, "threadId": thread, "from": "x", "subject": "s"},
        "created_at": "2026-11-17T12:00:00Z",
        **over,
    }


def _thread(thread: str, *messages: dict[str, Any]) -> dict[str, Any]:
    return {"id": thread, "subject": "Hello", "messages": list(messages)}


def _threads_requested(m: AID) -> list[Any]:
    return [r for r in m.api.requests if "/mail/threads/" in str(r.url)]


def _events_pull(m: AID, caplog: pytest.LogCaptureFixture) -> tuple[Any, dict[str, int], str]:
    _, _, _, box = m.provisioned()
    m.script(f"{MAIL}/messages", {"items": [], "next_cursor": None})  # the list path sees nothing
    return box, {}, ""


def _sync(m: AID, caplog: pytest.LogCaptureFixture, box: Any) -> tuple[dict[str, int], str]:
    caplog.clear()
    with caplog.at_level("INFO", logger="nexoro.connectors.agentidentity"):
        result = m.channels.sync_inbound(OWNER, box.id)
    line = " ".join(
        r.getMessage() for r in caplog.records if r.getMessage().startswith("mailbox events pull:")
    )
    return result, line


def test_a_message_the_list_never_shows_is_found_through_events_and_the_thread(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    earlier = {**MESSAGE, "id": "msg_old", "subject": "Not announced by an event"}
    m.script(f"{API}/events", {"items": [_event("msg_1", "th_1")], "next_cursor": None})
    m.script(f"{THREADS}/th_1", _thread("th_1", earlier, MESSAGE))
    result, line = _sync(m, caplog, box)
    assert result == {"stored": 1, "duplicate": 0}
    [stored] = m.channels.events(OWNER, box.id)
    assert (stored.message_id, stored.event_id, stored.sender, stored.subject, stored.text) == (
        "msg_1",
        "msg_1",
        "jane@example.com",
        "Hello",
        "Please call me",
    )  # only the message an event announced is stored, and with its body from the thread
    assert line == (
        "mailbox events pull: pages=1 keys=items,next_cursor other_keys=0 items=list next_cursor=none "
        "events=1 other_identity=0 bad_payload=0 threads=1 "
        "thread_errors=0 thread_messages=2 announced=1 own_address=0 usable=1"
    )


def test_the_receiving_path_only_reads_and_never_marks_anything_read(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    m.script(f"{API}/events", {"items": [_event("msg_1", "th_1")], "next_cursor": None})
    m.script(f"{THREADS}/th_1", _thread("th_1", MESSAGE))
    m.api.requests.clear()
    _sync(m, caplog, box)
    assert {r.method for r in m.api.requests} == {
        "GET"
    }  # no send, draft, reply, forward or mark-spam
    [events_call] = [r for r in m.api.requests if str(r.url).split("?")[0].endswith("/v1/events")]
    assert (
        events_call.url.params["types"] == "mail.received"
        and events_call.url.params["limit"] == "50"
    )
    [thread_call] = _threads_requested(m)
    assert (
        thread_call.url.params["mark_read"] == "false"
    )  # opening a thread must not change provider state
    assert {r.headers["user-agent"] for r in m.api.requests} == {agentidentity.USER_AGENT}


def test_both_ways_finding_the_same_message_store_it_once_and_a_second_pull_adds_nothing(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    m.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})
    m.script(f"{API}/events", {"items": [_event("msg_1", "th_1")], "next_cursor": None})
    m.script(f"{THREADS}/th_1", _thread("th_1", MESSAGE))
    first, _ = _sync(m, caplog, box)
    second, _ = _sync(m, caplog, box)
    assert first == {"stored": 1, "duplicate": 0} and second == {"stored": 0, "duplicate": 1}
    assert len(m.channels.events(OWNER, box.id)) == 1


def test_events_of_other_identities_and_malformed_events_are_never_followed(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    items: list[Any] = [
        _event("msg_x", "th_x", identity="idn_someone_else"),  # another agent's mail: not ours
        _event("msg_y", "th_y", identity=None),  # no identity at all
        _event("msg_z", "th_z", type="mail.sent"),  # wrong type
        {**_event("m1", "t1"), "payload": {"messageId": "m1"}},  # no thread
        {**_event("m2", "t2"), "payload": {"messageId": 5, "threadId": ["t"]}},  # wrong types
        {
            **_event("m3", "t3"),
            "payload": {"messageId": "has space", "threadId": "t3"},
        },  # unsafe id
        {**_event("m4", "t4"), "payload": {"messageId": "m" * 301, "threadId": "t4"}},  # oversized
        {**_event("m5", "t5"), "payload": "not an object"},
        "not an event",
    ]
    m.script(f"{API}/events", {"items": items, "next_cursor": None})
    result, line = _sync(m, caplog, box)
    assert result == {"stored": 0, "duplicate": 0} and _threads_requested(m) == []
    assert "events=9 other_identity=2 bad_payload=7 threads=0" in line


def test_the_scan_is_bounded_in_pages_and_in_threads(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    ids = [f"t{n:02d}" for n in range(15)]
    m.script(f"{API}/events", {"items": [_event(f"m_{t}", t) for t in ids], "next_cursor": "c1"})
    m.script(f"{THREADS}/", _thread("x"))
    m.api.requests.clear()
    _sync(m, caplog, box)
    calls = [r for r in m.api.requests if str(r.url).split("?")[0].endswith("/v1/events")]
    assert len(calls) == agentidentity.EVENT_PAGES == 3  # never an unbounded history walk
    assert "cursor" not in calls[0].url.params and calls[1].url.params["cursor"] == "c1"
    assert len(_threads_requested(m)) == agentidentity.MAX_THREADS == 10


def test_a_failing_thread_is_counted_and_retried_by_the_next_pull_without_a_stored_cursor(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    second = {**MESSAGE, "id": "msg_2", "thread_id": "th_2", "subject": "Second"}
    m.script(
        f"{API}/events",
        {"items": [_event("msg_1", "th_1"), _event("msg_2", "th_2")], "next_cursor": None},
    )
    m.script(f"{THREADS}/th_1", {"error": {"code": "internal.error", "request_id": "r1"}}, 503)
    m.script(f"{THREADS}/th_2", _thread("th_2", second))
    first, line = _sync(m, caplog, box)
    assert first == {"stored": 1, "duplicate": 0} and "threads=2 thread_errors=1" in line
    m.script(
        f"{THREADS}/th_1", _thread("th_1", MESSAGE)
    )  # the provider recovers; nothing was remembered
    again, _ = _sync(m, caplog, box)  # a restart is the same thing: scan the window, dedupe
    assert again == {"stored": 1, "duplicate": 1}
    assert {e.message_id for e in m.channels.events(OWNER, box.id)} == {"msg_1", "msg_2"}


def test_one_way_failing_never_hides_the_other_and_both_failing_fails_the_pull(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    m.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})
    m.script(
        f"{API}/events", {"error": {"code": "auth.forbidden"}}, 403
    )  # the events path is refused
    caplog.clear()
    with caplog.at_level("WARNING", logger="nexoro.connectors.agentidentity"):
        assert m.channels.sync_inbound(OWNER, box.id) == {"stored": 1, "duplicate": 0}
    assert "mailbox events pull failed (forbidden)" in caplog.text
    m.script(f"{MAIL}/messages", {"error": {"code": "internal.error"}}, 503)  # now the list fails
    m.script(f"{API}/events", {"items": [_event("msg_2", "th_2")], "next_cursor": None})
    m.script(f"{THREADS}/th_2", _thread("th_2", {**MESSAGE, "id": "msg_2", "thread_id": "th_2"}))
    assert m.channels.sync_inbound(OWNER, box.id) == {
        "stored": 1,
        "duplicate": 0,
    }  # events carry it
    m.script(f"{API}/events", {"error": {"code": "internal.error"}}, 503)  # and now both fail
    with pytest.raises(UpstreamError):
        m.channels.sync_inbound(OWNER, box.id)
    assert {e.message_id for e in m.channels.events(OWNER, box.id)} == {"msg_1", "msg_2"}


def test_an_announced_message_from_the_agent_itself_is_not_stored(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    own = {**MESSAGE, "id": "msg_own", "from": [{"address": ADDRESS, "name": None}]}
    m.script(f"{API}/events", {"items": [_event("msg_own", "th_1")], "next_cursor": None})
    m.script(f"{THREADS}/th_1", _thread("th_1", own))
    result, line = _sync(m, caplog, box)
    assert result == {"stored": 0, "duplicate": 0} and "announced=1 own_address=1 usable=0" in line


def test_the_events_summary_never_contains_content_addresses_ids_or_secrets(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    leaky = {
        **MESSAGE,
        "id": "LEAK-MSG",
        "subject": "LEAK-SUBJECT",
        "text_body": f"LEAK-BODY {KEY}",
        "from": [{"address": "leak-sender@example.com", "name": "LEAK-NAME"}],
    }
    m.script(f"{API}/events", {"items": [_event("LEAK-MSG", "LEAK-THREAD")], "next_cursor": None})
    m.script(f"{THREADS}/LEAK-THREAD", _thread("LEAK-THREAD", leaky))
    result, _ = _sync(m, caplog, box)
    assert result["stored"] == 1  # it IS stored (that is the point) but never logged
    for leaked in ("LEAK", "leak-sender", "example.com", KEY, "Bearer", ADDRESS, IDENTITY):
        assert leaked not in caplog.text


# ---------------------------------------------------------------- the events summary tells an empty list from another reply shape


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"items": [], "next_cursor": None},
            "keys=items,next_cursor other_keys=0 items=list next_cursor=none events=0",
        ),
        (
            {"items": [], "next_cursor": "c9"},
            "keys=items,next_cursor other_keys=0 items=list next_cursor=str events=0",
        ),
        (
            {"events": [_event("m", "t")]},
            "keys=events other_keys=0 items=none next_cursor=none events=0",
        ),
        ({"items": {"a": 1}}, "keys=items other_keys=0 items=object next_cursor=none events=0"),
        ({"items": "none"}, "keys=items other_keys=0 items=str next_cursor=none events=0"),
        (
            {"items": None, "next_cursor": 5},
            "keys=items,next_cursor other_keys=0 items=none next_cursor=number events=0",
        ),
        ({}, "keys=- other_keys=0 items=none next_cursor=none events=0"),
    ],
)
def test_the_events_summary_distinguishes_an_empty_list_from_a_different_reply_shape(
    m: AID, caplog: pytest.LogCaptureFixture, body: dict[str, Any], expected: str
) -> None:
    box, _, _ = _events_pull(m, caplog)
    m.script(f"{API}/events", body)
    _, line = _sync(m, caplog, box)
    assert f"pages=1 {expected}" in line and "threads=0" in line


def test_the_events_shape_logs_only_short_key_words_and_type_words_never_values_or_secrets(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    hostile = {
        "LEAK-KEY": "LEAK-VALUE",
        "Bad Key": 1,
        "k" * 80: 2,
        "meta": {"token": KEY},
        "items": [_event("LEAK-MSG", "LEAK-THREAD", identity="LEAK-IDENTITY")],
        "next_cursor": "LEAK-CURSOR",
    }
    m.script(f"{API}/events", hostile)
    result, line = _sync(m, caplog, box)
    assert result == {"stored": 0, "duplicate": 0}
    assert "keys=items,meta,next_cursor other_keys=3 items=list next_cursor=str" in line
    for leaked in ("LEAK", "Bad Key", "k" * 20, KEY, "Bearer", ADDRESS, IDENTITY):
        assert leaked not in caplog.text


def test_only_the_first_pages_shape_is_logged_and_the_scan_stays_bounded(
    m: AID, caplog: pytest.LogCaptureFixture
) -> None:
    box, _, _ = _events_pull(m, caplog)
    m.script(f"{API}/events", {"items": [], "next_cursor": None})
    _, line = _sync(m, caplog, box)
    assert line.count(" keys=") == 1 and "pages=1" in line


def _chat_email(connection: Any, agent: UUID, skill: UUID) -> TaskCreate:
    """What the chat's "Email this" form posts (frontend src/lib/api/email.ts, emailTask)."""
    return TaskCreate.model_validate(
        {
            "title": "Email: Hello",
            "agent_id": str(agent),
            "max_attempts": 1,
            "idempotency_key": "email:k1",
            "tool_scope": [SEND],
            "steps": [
                {
                    "title": "Send the email",
                    "input": {
                        "tool_call": {
                            "tool_id": SEND,
                            "connection_id": str(connection.id),
                            "skill_id": str(skill),
                            "input": {
                                "to": ["jane@example.com"],
                                "subject": "Hello",
                                "text": "Hi Jane",
                                "channel": ADDRESS,
                            },
                        }
                    },
                }
            ],
        }
    )


def test_an_emailed_answer_waits_for_its_owner_and_is_sent_once(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned()
    m.script(f"{MAIL}/send", {**MESSAGE, "id": "msg_sent", "direction": "outbound"}, 202)
    body = _chat_email(connection, agent, skill)
    task = m.tasks.create(OWNER, body)  # the owner who asks is also the one who approves
    assert m.tasks.create(OWNER, body).id == task.id  # a double press is the same email
    sandbox, executor = build_manager(m)
    runner = TaskRunner(m.tasks, executor, sandbox)
    assert runner.run_once(MEMBER, "w").outcome == "awaiting_approval"
    assert runner.run_once(MEMBER, "w").outcome == "idle" and not m.requests("/send")
    [pending] = m.tasks.list_approvals(OWNER, task_id=task.id, status=ApprovalStatus.PENDING)
    assert pending.payload == {  # exactly the fields the Approvals page shows as an email
        "to": ["jane@example.com"],
        "subject": "Hello",
        "text": "Hi Jane",
        "inbox_id": IDENTITY,
    }
    m.tasks.approve(
        OWNER, pending.id, ApprovalDecision(payload_digest=pending.payload_digest), from_inbox=True
    )
    assert runner.run_once(MEMBER, "w").outcome == "completed"  # one attempt survives the pause
    assert runner.run_once(MEMBER, "w").outcome == "idle"
    assert len(m.requests("/send", "POST")) == 1


def test_an_emailed_answer_fails_unsent_when_sending_is_off(m: AID) -> None:
    connection, agent, skill, _ = m.provisioned(can_send=False)
    task = m.tasks.create(OWNER, _chat_email(connection, agent, skill))
    sandbox, executor = build_manager(m)
    TaskRunner(m.tasks, executor, sandbox).run_once(MEMBER, "w")
    done = m.tasks.get(OWNER, task.id)
    assert (done.status.value, done.error_code) == ("failed", "send_not_permitted")
    assert not m.tasks.list_approvals(OWNER, task_id=task.id) and not m.requests("/send")
