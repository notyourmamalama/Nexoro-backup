# ruff: noqa: E501
"""The Slack adapter without a database: signature, event mapping, send formatting, connection setup over HTTP and
that no secret comes back out. Mock Slack only; the formats follow Slack's documentation, not a live workspace."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.comms.webhook import WebhookError
from app.connectors import slack
from app.connectors.provider import ProviderError, ToolRegistry
from app.execution.runtime import build_connector_catalog
from app.tasks.service import SERVICE_TASK_TOOLS
from tests.rbac_support import TENANT_A
from tests.slack_mock import BOT_TOKEN, POSTED_TS, SIGNING_SECRET, SlackApi, event, signed
from tests.test_agentmail import Mail
from tests.test_channels_identity import Http
from tests.test_connectors import OWNER


def test_the_production_catalog_has_slack_and_its_send_tool_is_allowed_for_approved_replies() -> (
    None
):
    _, registry = build_connector_catalog({})
    assert isinstance(registry.provider("slack"), slack.SlackProvider)
    tool = registry.tool(slack.SEND_TOOL)
    assert tool is not None and tool.risk.value == "sensitive"
    assert slack.SEND_TOOL in SERVICE_TASK_TOOLS


def test_the_signature_must_match_the_raw_body_and_be_fresh() -> None:
    provider, now = SlackApi().provider, datetime.now(UTC)
    headers, body = signed(event())
    provider.verify_webhook(SIGNING_SECRET, headers, body, now)
    provider.verify_webhook(SIGNING_SECRET, {k.lower(): v for k, v in headers.items()}, body, now)
    stale, future = signed(event(), age=301), signed(event(), age=-301)
    for bad_headers, bad_body in (
        (headers, body + b" "),
        ({**headers, "X-Slack-Signature": "v0=00"}, body),
        ({**headers, "X-Slack-Signature": "v0=é"}, body),
        ({**headers, "X-Slack-Request-Timestamp": "soon"}, body),
        ({}, body),
        signed(event(), secret="another-apps-signing-secret"),
        stale,
        future,
    ):
        with pytest.raises(WebhookError):
            provider.verify_webhook(SIGNING_SECRET, bad_headers, bad_body, now)


def test_only_a_persons_direct_message_or_mention_is_read() -> None:
    parse = SlackApi().provider.parse_event
    got = parse(event())
    assert got is not None
    assert (got.event_id, got.external_inbox_id, got.thread_id, got.message_id, got.sender) == (
        "Ev100", "T100", "D100", "1700000000.000100", "U200",
    )  # fmt: skip
    mention = parse(
        event(type="app_mention", channel="C100", channel_type=None, thread_ts="1699999999.000001")
    )
    assert mention is not None and (mention.thread_id, mention.message_id) == (
        "C100",
        "1699999999.000001",
    )
    for ignored in (
        event(bot_id="B999"),
        event(subtype="message_changed"),
        event(user="UBOT"),  # our own bot user
        event(channel_type="channel"),  # channel chatter that does not mention us
        event(type="reaction_added"),
        {"type": "app_rate_limited"},
    ):
        assert parse(ignored) is None
    for malformed in (
        event(channel="U200"),
        event(user=None),
        event(ts="now"),
        event(thread_ts="x"),
        event(team=""),
        event(event_id=""),
        {"type": "event_callback"},
    ):
        with pytest.raises(ProviderError):
            parse(malformed)


def test_a_send_escapes_mentions_and_never_unfurls_and_refusals_are_told_apart_from_unknowns() -> (
    None
):
    world = SlackApi()
    out = world.provider.execute(
        slack.SEND_TOOL, {"to": ["C100"], "text": "<!channel> a & b", "inbox_id": "T100"}, BOT_TOKEN
    )
    assert out == {"message_id": POSTED_TS, "thread_id": "C100"}
    [sent] = world.posts()
    assert json.loads(sent.content) == {
        "channel": "C100", "text": "&lt;!channel&gt; a &amp; b", "unfurl_links": False, "unfurl_media": False,
    }  # fmt: skip
    assert sent.headers["authorization"] == f"Bearer {BOT_TOKEN}"
    for response, code in (
        (httpx.Response(200, json={"ok": False, "error": "not_in_channel"}), "forbidden"),
        (httpx.Response(200, json={"ok": False, "error": "token_revoked"}), "unauthorized"),
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(200, json={"ok": False, "error": "internal_error"}), "provider_error"),
        (httpx.Response(503), "provider_unavailable"),
        (httpx.Response(200, json={"ok": True}), "provider_bad_response"),
    ):
        world.api.responses[f"{slack.API}/chat.postMessage"] = response
        with pytest.raises(ProviderError) as failed:
            world.provider.execute(slack.SEND_TOOL, {"to": ["C100"], "text": "x"}, BOT_TOKEN)
        assert failed.value.code == code and BOT_TOKEN not in str(failed.value)


def test_a_user_token_is_refused_before_any_request() -> None:
    world = SlackApi()
    with pytest.raises(ProviderError):
        world.provider.validate_key("xoxp-a-persons-own-token")
    assert world.api.requests == []


@pytest.mark.usefixtures("every_logger")
def test_http_connect_handshake_and_delivery_without_any_secret_coming_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    world, m = SlackApi(), Mail()
    m.registry = ToolRegistry([world.provider])
    m.connections._registry = m.registry
    m.clock.current = datetime.now(UTC)  # the route verifies freshness against the real clock
    h = Http(m)
    seen: list[str] = []

    def post(path: str, body: dict[str, Any], user: str = "owner_a") -> Any:
        response = h.send("POST", path, user, body)
        seen.append(response.text)
        return response

    full = {
        "connector_id": "slack",
        "label": "Slack",
        "api_key": BOT_TOKEN,
        "signing_secret": SIGNING_SECRET,
    }
    assert (
        post(
            "/connections/api-key", {k: v for k, v in full.items() if k != "signing_secret"}
        ).status_code
        == 422
    )
    assert post("/connections/api-key", full, "member_a").status_code == 403
    # invalid bodies: FastAPI would normally repeat them back, secrets and all
    assert (
        post("/connections/api-key", {k: v for k, v in full.items() if k != "label"}).status_code
        == 422
    )
    assert (
        post("/connections/api-key", {**full, "signing_secret": "short-secret"}).status_code == 422
    )
    assert post("/connections/api-key", {**full, "unexpected": SIGNING_SECRET}).status_code == 422
    assert "short-secret" not in seen[-2]
    connected = post("/connections/api-key", full)
    assert connected.status_code == 201, connected.text
    connection_id = connected.json()["id"]
    adopted = post("/channels/adopt", {"connection_id": connection_id})
    assert adopted.status_code == 201
    m.channels.assign(OWNER, UUID(adopted.json()["id"]), m.agent(), False)

    h.w.app.state.webhook_identities = lambda tenant: (
        m.service(TENANT_A) if tenant == TENANT_A else None
    )
    h.w.app.state.tier_aliases = {"nano": "m", "worker": "m", "boss": "m"}
    url = f"/api/v1/webhooks/channels/{TENANT_A}/{connection_id}"
    setup = {"type": "url_verification", "challenge": "chal-123", "token": "ignored"}
    headers, body = signed(setup)
    refused = h.w.client.post(url, headers={**headers, "X-Slack-Signature": "v0=00"}, content=body)
    assert refused.status_code == 401 and "chal-123" not in refused.text
    answered = h.w.client.post(url, headers=headers, content=body)
    assert (answered.status_code, answered.text) == (200, "chal-123")
    headers, body = signed(event())
    assert h.w.client.post(url, headers=headers, content=body).status_code == 204
    assert (
        h.w.client.post(
            url, headers={**headers, "X-Slack-Retry-Num": "1"}, content=body
        ).status_code
        == 204
    )
    [channel] = m.channels.list_channels(OWNER)
    assert (channel.external_id, channel.address) == ("T100", "Slack: Acme")
    assert len(m.channels.events(OWNER, channel.id)) == 1
    assert len(m.tasks.list_tasks(OWNER, limit=10)) == 1
    stored = m.repo.get_credential(OWNER, m.connections.get(OWNER, channel.connection_id).id)
    assert stored is not None
    assert "HTTP Request" in caplog.text  # the capture is real, not silent
    for secret in (BOT_TOKEN, SIGNING_SECRET):
        assert secret.encode() not in stored[0].ciphertext
        assert all(secret not in text for text in seen)
        assert secret not in caplog.text


LEAK = "LEAK-xoxb-fake-secret-and-message-7f3a"


@pytest.fixture
def every_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Other tests import ``alembic/env.py``, whose ``fileConfig`` silences every existing logger.
    A "no secret in the logs" check must hear them all, or it passes on silence."""
    for logger in list(logging.root.manager.loggerDict.values()):
        if isinstance(logger, logging.Logger):
            monkeypatch.setattr(logger, "disabled", False)
            if logger.name.startswith("nexoro"):
                monkeypatch.setattr(logger, "propagate", True)


@pytest.mark.usefixtures("every_logger")
def test_rejected_requests_repeat_nothing_in_the_response_or_the_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    world, m = SlackApi(), Mail()
    m.registry = ToolRegistry([world.provider])
    m.connections._registry = m.registry
    m.clock.current = datetime.now(UTC)
    h = Http(m)
    connection = m.connections.connect_api_key(
        OWNER, "slack", "Slack", BOT_TOKEN, signing_secret=SIGNING_SECRET
    )
    h.w.app.state.webhook_identities = lambda tenant: (
        m.service(TENANT_A) if tenant == TENANT_A else None
    )

    # the validated JSON routes: one fixed answer, whatever was wrong and wherever the value sat
    base = f"/api/v1/client/tenants/{TENANT_A}"
    auth = {"Authorization": f"Bearer {h.w.tokens['owner_a']}", "Content-Type": "application/json"}
    full = {"connector_id": "slack", "label": "S", "api_key": LEAK, "signing_secret": LEAK}
    for path, body in (
        ("/connections/api-key", json.dumps({k: v for k, v in full.items() if k != "label"})),
        ("/connections/api-key", json.dumps({**full, "api_key": [LEAK]})),
        ("/connections/api-key", json.dumps({**full, "signing_secret": LEAK * 20})),
        ("/connections/api-key", json.dumps({**full, LEAK: "as a field name"})),
        ("/connections/api-key", json.dumps({**full, "metadata": {LEAK: [LEAK]}})),
        ("/connections/api-key", json.dumps({**full, "expires_at": LEAK})),
        ("/connections/api-key", '{"api_key": "' + LEAK),  # not even JSON
        ("/connections/api-key", json.dumps(LEAK)),
        (f"/connections/{connection.id}/reconnect", json.dumps({"signing_secret": LEAK})),
        ("/channels/adopt", json.dumps({"connection_id": LEAK})),
    ):
        refused = h.w.client.post(base + path, headers=auth, content=body)
        assert (refused.status_code, refused.json()) == (422, {"detail": "Invalid request"}), path

    # the public webhook reads raw bytes: every refusal is the same bare answer
    url = f"/api/v1/webhooks/channels/{TENANT_A}/{connection.id}"
    headers, raw = signed(event(text=LEAK))
    malformed = signed(event(text=LEAK, channel=LEAK))
    odd = signed({**event(text=LEAK), "authorizations": [{"is_bot": True, "user_id": [LEAK]}]})
    answers = [
        h.w.client.post(url, headers={**headers, "X-Slack-Signature": LEAK}, content=raw),
        h.w.client.post(url, headers=headers, content=raw + LEAK.encode()),
        h.w.client.post(url, headers=malformed[0], content=malformed[1]),
        h.w.client.post(url, content=LEAK.encode()),
        h.w.client.post(url, headers=headers, content=LEAK.encode() * 10_000),
        h.w.client.post("/api/v1/webhooks/channels/nope/nope", headers=headers, content=raw),
    ]
    assert {(r.status_code, r.text) for r in answers} == {(401, answers[0].text)}
    # a signed event whose authorization entry is the wrong type is read, not crashed on
    assert h.w.client.post(url, headers=odd[0], content=odd[1]).status_code == 204

    assert all(LEAK not in r.text for r in answers) and LEAK not in caplog.text
    assert (
        "invalid request on" in caplog.text and "body:missing" in caplog.text
    )  # still diagnosable
    assert world.posts() == []
