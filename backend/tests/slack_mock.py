"""Slack's side of the wire for tests: signed Events API requests and a scripted Web API. Synthetic values only."""

# ruff: noqa: E501 - compact test double

import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from app.connectors import slack
from tests.test_gmail import Google, MockTransport

BOT_TOKEN = "xoxb-test-0000000000-mock-token"
SIGNING_SECRET = "0123456789abcdef-mock-signing-secret"
POSTED_TS = "1700000009.000900"
POST_URL = f"{slack.API}/chat.postMessage"


class SlackApi:
    def __init__(self, team_id: str = "T100") -> None:
        self.api = Google()
        self.api.responses[f"{slack.API}/auth.test"] = httpx.Response(
            200, json={"ok": True, "team_id": team_id, "team": "Acme", "bot_id": "B100", "user_id": "UBOT"}
        )  # fmt: skip
        self.api.responses[POST_URL] = httpx.Response(200, json={"ok": True, "ts": POSTED_TS})
        self.provider = slack.SlackProvider(MockTransport(self.api))

    def posts(self) -> list[httpx.Request]:
        return [r for r in self.api.requests if str(r.url) == POST_URL]


def event(event_id: str = "Ev100", team: str = "T100", **inner: Any) -> dict[str, Any]:
    """A direct message to the bot."""
    return {
        "type": "event_callback", "team_id": team, "api_app_id": "A100", "event_id": event_id,
        "authorizations": [{"user_id": "UBOT", "is_bot": True}],
        "event": {
            "type": "message", "channel_type": "im", "channel": "D100", "user": "U200",
            "text": "Can we book Tuesday at 10?", "ts": "1700000000.000100", **inner,
        },
    }  # fmt: skip


def signed(
    payload: dict[str, Any], age: int = 0, secret: str = SIGNING_SECRET
) -> tuple[dict[str, str], bytes]:
    body = json.dumps(payload).encode()
    stamp = str(int(time.time()) - age)
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": f"v0={digest}"}, body
