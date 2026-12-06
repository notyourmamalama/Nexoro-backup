# ruff: noqa: E501 - compact test double
"""A TEST-ONLY chat (or phone) provider: no network, absent from every production catalog. It exercises the shared
channel foundation the way a real adapter would: signed deliveries, a setup handshake, dropping its own messages and
one approval-controlled send tool."""

import base64
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.comms.models import ChannelKind, InboundMessage
from app.comms.webhook import sign
from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, TokenSet

SECRET = "whsec_" + base64.b64encode(bytes(range(32))).decode()
KEY = "mock-chat-key-000000"
SCOPE = "mock.messages"


class MockChat:
    def __init__(self, kind: ChannelKind = ChannelKind.CHAT) -> None:
        self.channel_kind = kind
        self.id = f"mock{kind.value}"
        self.send_tool = f"{self.id}.send_message"
        self.sent: list[dict[str, Any]] = []
        self.registered: list[str] = []
        self.spec = ConnectorSpec(
            id=self.id, name="Mock messaging", description="Test only", auth_type=AuthType.API_KEY,
            scopes={SCOPE: "messages"},
        )  # fmt: skip
        self.tools = (
            ToolDefinition(
                id=self.send_tool, name="Send", description="Send a message. Needs human approval.",
                connector_id=self.id,
                input_schema={
                    "type": "object",
                    "properties": {
                        "to": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1},
                        "text": {"type": "string", "minLength": 1, "maxLength": 20_000},
                        "channel": {"type": "string", "maxLength": 320},
                        "reply_to": {"type": "string", "maxLength": 300},
                    },
                    "required": ["to", "text"],
                    "additionalProperties": False,
                },
                output_schema={"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]},
                required_scopes=(SCOPE,), risk=ToolRisk.SENSITIVE,
            ),
        )  # fmt: skip

    configured = True

    def authorization_url(self, **_: Any) -> str:
        raise ProviderError("unsupported")

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        raise ProviderError("unsupported")

    def refresh(self, refresh_token: str) -> TokenSet:
        raise ProviderError("unsupported")

    def revoke(self, token: str) -> None:
        return None

    def validate_key(self, api_key: str) -> None:
        if api_key != KEY:
            raise ProviderError("unauthorized")

    def register_webhook(self, api_key: str, url: str) -> str:
        self.registered.append(url)
        return SECRET

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        self.sent.append(args)
        return {"message_id": f"sent-{len(self.sent)}"}

    def channel_identity(self, token: str) -> tuple[str, str]:
        return "W1", "Acme workspace"

    def handshake(self, payload: Mapping[str, Any]) -> str | None:
        return (
            str(payload.get("challenge", "")) if payload.get("type") == "url_verification" else None
        )

    def parse_event(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        if payload.get("type") != "message" or payload.get("user") == "UBOT":
            return None  # not a message, or our own
        return InboundMessage(
            event_id=str(payload["event_id"]), external_inbox_id=str(payload["workspace"]),
            message_id=str(payload["message_id"]), thread_id=str(payload["conversation"]),
            sender=str(payload["user"]), subject="", text=str(payload["text"]), received_at=datetime.now(UTC),
        )  # fmt: skip


def signed(
    payload: dict[str, Any], age: int = 0, secret: str = SECRET
) -> tuple[dict[str, str], bytes]:
    body = json.dumps(payload).encode()
    stamp, delivery = str(int(time.time()) - age), f"msg_{payload.get('event_id', 'setup')}"
    return {
        "svix-id": delivery,
        "svix-timestamp": stamp,
        "svix-signature": sign(secret, delivery, stamp, body),
    }, body


def message(
    event_id: str = "evt-1", text: str = "Can we book Tuesday at 10?", **over: Any
) -> dict[str, Any]:
    return {
        "type": "message", "event_id": event_id, "workspace": "W1", "message_id": f"m-{event_id}",
        "conversation": "C100", "user": "U200", "text": text, **over,
    }  # fmt: skip
