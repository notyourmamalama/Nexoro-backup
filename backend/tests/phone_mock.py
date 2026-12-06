"""Agent Identity's phone side of the wire for tests: a scripted API and signed call events. Built from the
published documentation, not a live account. Synthetic values only."""

# ruff: noqa: E501 - compact test double

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app.connectors import agentidentity
from app.connectors.agentidentity import AgentIdentityProvider
from app.connectors.agentidentity_phone import AgentIdentityPhoneProvider
from tests.test_gmail import MockTransport

ORG_KEY = "aid_org_SECRET-ORG-KEY"
AGENT_KEY = "aid_agent_SECRET-AGENT-KEY"
WEBHOOK_SECRET = "whsec_SECRET-PHONE-WEBHOOK"
OTHER_KEY = "aid_agent_SECRET-SECOND-KEY"
HOOKS = "https://hooks.example.com"
NUMBER = "+15550100100"
OTHER_NUMBER = "+15550100111"
CALLER = "+15550100200"
IDENTITY = "id_agent_1"
SECRETS = (ORG_KEY, AGENT_KEY, WEBHOOK_SECRET)


class PhoneApi:
    """Records every request. The organisation key owns number operations; an agent key sees ONE number.
    ``fail[(method, path suffix)]`` scripts a failure: a status code, or an exception to raise."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.fail: dict[tuple[str, str], Any] = {}
        self.action_reads_back = "auto_reject"
        self.identity = IDENTITY
        self.visible = {OTHER_KEY: OTHER_NUMBER}  # any other agent key sees NUMBER
        self.provider = AgentIdentityPhoneProvider(MockTransport(self))
        self.org_provider = AgentIdentityProvider(MockTransport(self))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        method, path = request.method, str(request.url).removeprefix(agentidentity.API)
        key = request.headers["authorization"].removeprefix("Bearer ")
        for (wanted, suffix), failure in self.fail.items():
            if wanted == method and path.endswith(suffix):
                if isinstance(failure, Exception):
                    raise failure
                return httpx.Response(failure, json={"error": {"code": "mock_refusal"}})
        if (method, path) == ("GET", "/me"):
            return httpx.Response(200, json={"actor_type": "user" if key == ORG_KEY else "agent"})
        if (method, path) == ("GET", "/phone/numbers"):
            number = self.visible.get(key, NUMBER)
            return httpx.Response(
                200, json={"items": [{"identity_id": self.identity, "number": number}]}
            )
        if key != ORG_KEY:
            return httpx.Response(403, json={"error": {"code": "org_key_required"}})
        if (method, path) == ("POST", "/webhooks"):
            return httpx.Response(201, json={"secret": WEBHOOK_SECRET})
        if (method, path) == ("POST", "/phone/numbers"):
            return httpx.Response(201, json={"id": "pn_1", "number": NUMBER})
        if path.endswith("/incoming-call-action"):
            return httpx.Response(200, json={"incoming_call_action": self.action_reads_back})
        if path.endswith("/hosted-agent"):
            return httpx.Response(200, json={})
        if path == "/phone/numbers/pn_1" and method == "PATCH":
            self.identity = json.loads(request.content)["identity_id"]
            return httpx.Response(200, json={})
        if path == "/phone/numbers/pn_1" and method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"code": "unscripted"}})

    def sent(self, method: str, suffix: str = "") -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and str(r.url).endswith(suffix)]


def event(
    kind: str = "call.missed", event_id: str = "ev_1", call: str = "call_1", **data: Any
) -> dict[str, Any]:
    return {
        "id": event_id, "type": kind, "created_at": datetime.now(UTC).isoformat(),
        "data": {"callId": call, "direction": "incoming", "from": CALLER, "to": NUMBER, **data},
    }  # fmt: skip


def signed(
    payload: dict[str, Any], age: int = 0, secret: str = WEBHOOK_SECRET
) -> tuple[dict[str, str], bytes]:
    body = json.dumps(payload).encode()
    stamp, request_id = str(int(time.time()) - age), "req_1"
    mac = hmac.new(secret.encode(), f"{request_id}.{stamp}.".encode() + body, hashlib.sha256)
    return {
        "x-aid-event-id": str(payload.get("id")), "x-aid-request-id": request_id,
        "x-aid-timestamp": stamp, "x-aid-signature": f"v1={mac.hexdigest()}",
    }, body  # fmt: skip
