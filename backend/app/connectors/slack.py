"""Slack, with the CLIENT'S OWN Slack app (S4-T20).

A connection is one app installed in one workspace: its bot token (``xoxb-``) and its signing
secret, both entered by an owner and sealed like any credential. There is no Nexoro-wide Slack app,
so no delivery can reach another tenant's connection: each is signed with that app's own secret.

Inbound: direct messages to the bot and mentions of it, nothing else. Anything written by a bot
(including this one) is dropped. Outbound: one SENSITIVE tool, ``slack.send_message``; the channel
guard supplies the workspace and a person approves the exact recipient and text.

Built from Slack's published formats; NOT verified against a live workspace. Provider responses are
never echoed into errors or logs: failures are fixed ``ProviderError`` codes. Slack documents no
idempotency key, so a send of unknown outcome is never repeated (a person settles it)."""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.comms.models import MAX_TEXT, ChannelKind, InboundMessage
from app.comms.webhook import MAX_BODY_BYTES, TOLERANCE_SECONDS, WebhookError
from app.connectors.http import HttpTransport, UrllibTransport
from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, TokenSet

CONNECTOR_ID = "slack"
API = "https://slack.com/api"
SCOPE = "slack.messages"
SEND_TOOL = "slack.send_message"
MAX_SEND = 4_000  # Slack's recommended size: longer text may be split into several messages

_CONVERSATION = r"^[CDG][A-Z0-9]{2,30}$"
_TS = r"^[0-9]{1,12}\.[0-9]{1,9}$"
_ID = re.compile(r"[A-Z0-9]{2,40}")

SPEC = ConnectorSpec(
    id=CONNECTOR_ID,
    name="Slack",
    description=(
        "Your own Slack app: direct messages and mentions come in, replies go out only after a "
        "person approves them. Event URL: /api/v1/webhooks/channels/{tenant_id}/{connection_id}."
    ),
    auth_type=AuthType.API_KEY,
    scopes={SCOPE: "Read messages sent to your app and, with approval, reply to them"},
)

TOOLS = (
    ToolDefinition(
        id=SEND_TOOL,
        name="Send a Slack message",
        description="Reply in a conversation of the agent's Slack workspace. Needs human approval.",
        connector_id=CONNECTOR_ID,
        input_schema={
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string", "pattern": _CONVERSATION},
                    "minItems": 1,
                    "maxItems": 1,
                },
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_SEND},
                "channel": {"type": "string", "maxLength": 320},  # which of the agent's workspaces
                "reply_to": {"type": "string", "pattern": _TS},  # the parent message of a thread
            },
            "required": ["to", "text"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"message_id": {"type": "string"}, "thread_id": {"type": "string"}},
            "required": ["message_id"],
        },
        required_scopes=(SCOPE,),
        risk=ToolRisk.SENSITIVE,
    ),
)

# Slack's error words that prove nothing was posted; any other word stays "outcome unknown".
_REFUSED = {
    "unauthorized": (
        "invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive",
    ),
    "forbidden": (
        "missing_scope", "no_permission", "not_in_channel", "is_archived",
        "restricted_action", "restricted_action_read_only_channel",
        "restricted_action_thread_locked", "restricted_action_thread_only_channel",
    ),
    "not_found": ("channel_not_found",),
    "bad_request": ("no_text", "invalid_arguments", "missing_argument", "cannot_reply_to_message"),
    "rate_limited": ("ratelimited", "rate_limited"),
}  # fmt: skip
_CODES = {word: code for code, words in _REFUSED.items() for word in words}
_STATUS = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 429: "rate_limited"}


def verify_webhook(secret: str, headers: Mapping[str, str], body: bytes, now: datetime) -> None:
    """Slack's ``v0`` scheme: HMAC-SHA256 of ``v0:<timestamp>:<raw body>``, fresh within 300 s."""
    given = {name.lower(): value for name, value in headers.items()}
    stamp = given.get("x-slack-request-timestamp", "")
    signature = given.get("x-slack-signature", "")
    if len(body) > MAX_BODY_BYTES or not re.fullmatch(r"[0-9]{1,12}", stamp):
        raise WebhookError
    if abs(now.timestamp() - int(stamp)) > TOLERANCE_SECONDS:
        raise WebhookError
    signed = f"v0:{stamp}:".encode() + body
    expected = "v0=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise WebhookError


def _matching(value: Any, pattern: str | re.Pattern[str]) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ProviderError("provider_bad_response")
    return value


class SlackProvider:
    spec = SPEC
    tools = TOOLS
    channel_kind = ChannelKind.CHAT
    send_tool = SEND_TOOL
    owner_supplies_webhook_secret = True  # the app's signing secret: Slack has no API to set one up

    def __init__(self, transport: HttpTransport | None = None) -> None:
        self._transport = transport or UrllibTransport()

    @property
    def configured(self) -> bool:
        return True  # no platform-level app: the client brings its own

    # ------------------------------------------------------------------ OAuth surface: not used

    def authorization_url(self, *, state: str, code_challenge: str, scopes: Any) -> str:
        raise ProviderError("unsupported")

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        raise ProviderError("unsupported")

    def refresh(self, refresh_token: str) -> TokenSet:
        raise ProviderError("unsupported")

    def revoke(self, token: str) -> None:
        return None  # the client's own app: we wipe our copy, they uninstall it at Slack

    # ------------------------------------------------------------------ http

    def _call(self, method: str, token: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        response = self._transport.request(
            "POST",
            f"{API}/{method}",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            body=json.dumps(payload).encode(),
        )
        if not 200 <= response.status < 300:
            fallback = "provider_unavailable" if response.status >= 500 else "provider_error"
            raise ProviderError(_STATUS.get(response.status, fallback))
        try:
            data = json.loads(response.body)
        except ValueError:
            raise ProviderError("provider_bad_response") from None
        if not isinstance(data, dict):
            raise ProviderError("provider_bad_response")
        if data.get("ok") is not True:
            word = data.get("error")
            raise ProviderError(_CODES.get(word if isinstance(word, str) else "", "provider_error"))
        return data

    def _whoami(self, token: str) -> dict[str, Any]:
        if not token.startswith("xoxb-"):  # a user token would post as a person: never accepted
            raise ProviderError("unauthorized")
        data = self._call("auth.test", token, {})
        if not data.get("bot_id"):
            raise ProviderError("unauthorized")
        return data

    # ------------------------------------------------------------------ connection and identity

    def validate_key(self, api_key: str) -> None:
        self._whoami(api_key)

    def register_webhook(self, api_key: str, url: str) -> str:
        raise ProviderError("unsupported")  # the owner pastes the URL into their app's settings

    def channel_identity(self, token: str) -> tuple[str, str]:
        data = self._whoami(token)
        team_id = _matching(data.get("team_id"), _ID)
        name = data.get("team")
        return team_id, f"Slack: {name if isinstance(name, str) and name else team_id}"[:320]

    # ------------------------------------------------------------------ inbound

    def verify_webhook(
        self, secret: str, headers: Mapping[str, str], body: bytes, now: datetime
    ) -> None:
        verify_webhook(secret, headers, body, now)

    def handshake(self, payload: Mapping[str, Any]) -> str | None:
        if payload.get("type") != "url_verification":
            return None
        challenge = payload.get("challenge")
        if not isinstance(challenge, str) or not challenge:
            raise ProviderError("provider_bad_response")
        return challenge

    def parse_event(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        """A direct message or a mention written by a person, else None. The conversation is the
        reply's recipient; the thread's parent timestamp is what the reply attaches to."""
        if payload.get("type") != "event_callback":
            return None
        event = payload.get("event")
        if not isinstance(event, dict):
            raise ProviderError("provider_bad_response")
        kind = event.get("type")
        direct = kind == "message" and event.get("channel_type") == "im"
        if not (direct or kind == "app_mention") or event.get("bot_id") or event.get("subtype"):
            return None
        authorizations = payload.get("authorizations")
        user = _matching(event.get("user"), _ID)
        if isinstance(authorizations, list) and any(
            isinstance(a, dict) and a.get("is_bot") and a.get("user_id") == user
            for a in authorizations
        ):
            return None  # written by our own bot user
        event_id = _matching(payload.get("event_id"), r"[A-Za-z0-9_-]{1,200}")
        stamp = _matching(event.get("ts"), _TS)
        parent = event.get("thread_ts")
        text = event.get("text")
        try:
            received = datetime.fromtimestamp(float(stamp), UTC)
        except (ValueError, OverflowError, OSError):
            raise ProviderError("provider_bad_response") from None
        return InboundMessage(
            event_id=event_id,
            external_inbox_id=_matching(payload.get("team_id"), _ID),
            message_id=stamp if parent is None else _matching(parent, _TS),
            thread_id=_matching(event.get("channel"), _CONVERSATION),
            sender=user,
            subject="",
            text=text[:MAX_TEXT] if isinstance(text, str) else "",
            received_at=received,
        )

    # ------------------------------------------------------------------ the one tool

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        if tool_id != SEND_TOOL:
            raise ProviderError("unknown_tool")
        # Slack reads <...> as mentions (<!channel> pings everyone): escaped, so text stays text
        text = args["text"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        channel = args["to"][0]
        payload: dict[str, Any] = {
            "channel": channel,
            "text": text,
            "unfurl_links": False,  # no link previews: a URL in a reply is never fetched
            "unfurl_media": False,
        }
        if args.get("reply_to"):
            payload["thread_ts"] = args["reply_to"]
        sent = self._call("chat.postMessage", access_token, payload)
        return {"message_id": _matching(sent.get("ts"), _TS), "thread_id": channel}
