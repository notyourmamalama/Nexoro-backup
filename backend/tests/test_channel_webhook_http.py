"""The neutral channel webhook and adopt route over HTTP: TEST-ONLY chat provider, in memory."""

from datetime import UTC, datetime

from app.connectors.provider import ToolRegistry
from tests.channel_mock import KEY, MockChat, message, signed
from tests.rbac_support import TENANT_A
from tests.test_agentmail import Mail
from tests.test_channels_identity import Http
from tests.test_connectors import OWNER


def test_adopt_then_verified_handshake_and_delivery_over_http() -> None:
    m = Mail()
    m.registry = ToolRegistry([MockChat()])
    m.connections._registry = m.registry
    m.clock.current = datetime.now(UTC)  # the route verifies freshness against the real clock
    h = Http(m)
    connection = m.connections.connect_api_key(
        OWNER, "mockchat", "Chat", KEY, "https://hooks.example.com"
    )
    body = {"connection_id": str(connection.id)}
    assert h.send("POST", "/channels/adopt", "member_a", body).status_code == 403
    adopted = h.send("POST", "/channels/adopt", "owner_a", body)
    assert adopted.status_code == 201, adopted.text
    assert (adopted.json()["kind"], adopted.json()["address"]) == ("chat", "Acme workspace")

    h.w.app.state.webhook_identities = lambda tenant: (
        m.service(TENANT_A) if tenant == TENANT_A else None
    )
    h.w.app.state.tier_aliases = {"nano": "m", "worker": "m", "boss": "m"}
    url = f"/api/v1/webhooks/channels/{TENANT_A}/{connection.id}"
    setup = {"type": "url_verification", "challenge": "<b>abc</b>"}
    headers, raw = signed(setup)
    forged = {**headers, "svix-signature": "v1,AAAA"}
    refused = h.w.client.post(url, headers=forged, content=raw)
    assert refused.status_code == 401 and "abc" not in refused.text
    answered = h.w.client.post(url, headers=headers, content=raw)
    assert (answered.status_code, answered.text) == (200, "<b>abc</b>")
    assert answered.headers["content-type"].startswith("text/plain")
    assert answered.headers["x-content-type-options"] == "nosniff"
    headers, raw = signed(message())
    assert h.w.client.post(url, headers=headers, content=raw).status_code == 204
    [channel] = m.channels.list_channels(OWNER)
    assert len(m.channels.events(OWNER, channel.id)) == 1
