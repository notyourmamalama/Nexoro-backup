# ruff: noqa: E501 - prose docstrings
"""Inbound phone at Agent Identity (S4-T19a). It has NO tools: no agent can call any phone operation.

Two uses, two credentials:

- The ``agentidentity_phone`` connection holds ONE agent's own key. It reads that agent's number, and
  its sealed webhook secret verifies deliveries.
- The owner's number operations (buy, subscribe to call events, move, set the incoming action, release)
  are given the ORGANISATION key of the existing ``agentidentity`` connection by ``app.comms.phone``; nothing else.

Built from the published documentation, NOT verified against a live account. Assumed and unconfirmed: the
event envelope for call events (``id``, ``type``, ``data``), the shape of the number list, and what setting voicemail changes besides voicemail."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from app.comms.models import E164, MAX_TEXT, CallEvent, CallStatus, ChannelKind
from app.connectors import agentidentity
from app.connectors.http import HttpTransport
from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition
from app.connectors.provider import ProviderError, TokenSet

CONNECTOR_ID = "agentidentity_phone"
SCOPE = "agentidentity.phone.receive"
INCOMING_ACTION = (
    "auto_reject"  # the only setting Nexoro ever writes: no hosted voice, no auto accept
)
VOICEMAIL_GREETING = "Sorry, nobody can take your call. This message is recorded. Please leave your message after the tone."
_STATUS = {
    "call.started": CallStatus.IN_PROGRESS,
    "call.answered": CallStatus.IN_PROGRESS,
    "call.ended": CallStatus.ENDED,
    "call.failed": CallStatus.FAILED,
    "call.missed": CallStatus.MISSED,
    "call.voicemail_left": CallStatus.VOICEMAIL,
    "call.recording_ready": CallStatus.UNKNOWN,
}
SUBSCRIBED = tuple(_STATUS)

SPEC = ConnectorSpec(
    id=CONNECTOR_ID,
    name="Agent Identity phone",
    description="An agent's own phone number: incoming call events only. Nexoro places no calls.",
    auth_type=AuthType.API_KEY,
    scopes={SCOPE: "Receive the call events of this agent's number"},
)


def _bounded(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        raise ProviderError("bad_request")
    return value


def _transcript(value: Any) -> str:
    entries = value.get("entries") if isinstance(value, dict) else None
    lines = [
        f"{e.get('party')}: {e['text']}"
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict) and isinstance(e.get("text"), str)
    ]
    return "\n".join(lines)[:MAX_TEXT].replace("\x00", "")


class AgentIdentityPhoneProvider:
    spec = SPEC
    tools: tuple[ToolDefinition, ...] = ()
    channel_kind = ChannelKind.VOICE
    send_tool = ""  # nothing can be sent or dialled
    configured = True

    def __init__(self, transport: HttpTransport | None = None) -> None:
        self._http = agentidentity.AgentIdentityProvider(transport)

    def _send(self, method: str, path: str, key: str, **kwargs: Any) -> dict[str, Any]:
        # the existing Agent Identity client: same host, headers, error codes and silent failures
        return self._http._send(method, path, key, **kwargs)

    def failure_is_definite(self, error: ProviderError) -> bool:
        return self._http.failure_is_definite(error)

    # ------------------------------------------------------------------ the phone connection (agent key)

    def validate_key(self, api_key: str) -> None:
        """Only an AGENT's own key: an organisation key must never sit on this connection."""
        actor = self._send("GET", "/me", api_key).get("actor_type")
        if actor != "agent":
            raise ProviderError("not_agent_key")

    def register_webhook(self, api_key: str, url: str) -> str:
        # the only documented way needs the ORGANISATION key: the owner's ``link`` uses ``subscribe``
        raise ProviderError("unsupported")

    def verify_webhook(
        self, secret: str, headers: Mapping[str, str], body: bytes, now: datetime
    ) -> str:
        return agentidentity.verify_webhook(secret, headers, body, now)

    def _number(self, api_key: str) -> tuple[str, str]:
        """(identity id, number) of the ONE number this agent key can see."""
        items = self._send("GET", "/phone/numbers", api_key).get("items")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ProviderError("provider_bad_response")
        identity, number = items[0].get("identity_id"), items[0].get("number")
        if (
            not isinstance(identity, str)
            or not isinstance(number, str)
            or not E164.fullmatch(number)
        ):
            raise ProviderError("provider_bad_response")
        return identity, number

    def channel_identity(self, token: str) -> tuple[str, str]:
        number = self._number(token)[1]
        return number, number

    def parse_event(self, payload: Mapping[str, Any]) -> CallEvent | None:
        """One incoming-call event. Other event types and outgoing calls: None (acknowledged, not
        stored). The delivery id is the ``id`` inside the SIGNED body, never the unsigned header."""
        kind, data = payload.get("type"), payload.get("data")
        if not isinstance(kind, str) or kind not in _STATUS:
            return None
        if not isinstance(data, dict):
            raise ProviderError("bad_request")
        if data.get("direction") not in ("incoming", "inbound"):  # the documentation uses both
            return None
        local, caller = data.get("to"), data.get("from")
        if not isinstance(local, str) or not E164.fullmatch(local):
            raise ProviderError("bad_request")
        call_id = _bounded(data.get("callId"), 300)
        try:
            received = datetime.fromisoformat(str(payload.get("created_at")).replace("Z", "+00:00"))
        except ValueError:
            received = datetime.now(UTC)
        reason, seconds = data.get("hangupReason"), data.get("durationSeconds")
        return CallEvent(
            event_id=_bounded(payload.get("id"), 200),
            external_inbox_id=local,
            message_id=call_id,
            thread_id=call_id,
            sender=caller if isinstance(caller, str) and E164.fullmatch(caller) else "",
            subject=kind,
            text=_transcript(data.get("transcript")),
            received_at=received if received.tzinfo else received.replace(tzinfo=UTC),
            status=_STATUS[kind],
            hangup_reason=reason
            if isinstance(reason, str) and len(reason) <= 32 and reason.isascii()
            else "",
            duration_seconds=seconds if type(seconds) is int and 0 <= seconds <= 86_400 else None,
            has_voicemail=kind == "call.voicemail_left",
            has_recording=kind in ("call.voicemail_left", "call.recording_ready"),
        )

    # ------------------------------------------------------------------ owner operations (organisation key)

    def provision_number(
        self, org_key: str, identity_id: str, state: str | None, request_id: str
    ) -> tuple[str, str]:
        """Buy a number that DECLINES from the first request. Returns (number id, number)."""
        payload: dict[str, Any] = {
            "identity_id": identity_id,
            "incoming_call_action": INCOMING_ACTION,
        }
        if state:
            payload["state"] = state
        data = self._send(
            "POST", "/phone/numbers", org_key, payload=payload, idempotency_key=request_id
        )
        ref, number = data.get("id"), data.get("number")
        if (
            not isinstance(ref, str)
            or not 0 < len(ref) <= 200
            or not isinstance(number, str)
            or not E164.fullmatch(number)
        ):
            raise ProviderError("provider_bad_response")  # something may have been bought
        return ref, number

    def make_decline_with_voicemail(self, org_key: str, identity_id: str) -> None:
        """Save the setting explicitly (an unsaved one reads back as ``auto_reject`` even when the
        number is answering), switch voicemail on, then READ IT BACK. Raises unless confirmed."""
        base = f"/identities/{quote(identity_id, safe='')}"
        self._send(
            "PUT",
            f"{base}/incoming-call-action",
            org_key,
            payload={"incoming_call_action": INCOMING_ACTION},
        )
        self._send(
            "PUT",
            f"{base}/hosted-agent",
            org_key,
            payload={"voicemail_mode": "leave_message", "voicemail_greeting": VOICEMAIL_GREETING},
        )
        if (
            self._send("GET", f"{base}/incoming-call-action", org_key).get("incoming_call_action")
            != INCOMING_ACTION
        ):
            raise ProviderError("unconfirmed")

    def subscribe(self, org_key: str, identity_id: str, url: str) -> str:
        """Deliver this identity's call events to ``url``. Returns the signing secret (shown once)."""
        data = self._send(
            "POST", "/webhooks", org_key,
            payload={"url": url, "event_types": list(SUBSCRIBED), "identity_id": identity_id},
        )  # fmt: skip
        return _bounded(data.get("secret"), 500)

    def move_number(self, org_key: str, number_ref: str, identity_id: str) -> None:
        self._send(
            "PATCH",
            f"/phone/numbers/{quote(number_ref, safe='')}",
            org_key,
            payload={"identity_id": identity_id},
        )

    def release_number(self, org_key: str, number_ref: str) -> None:
        self._send("DELETE", f"/phone/numbers/{quote(number_ref, safe='')}", org_key)

    # ------------------------------------------------------------------ not an OAuth or tool connector

    def authorization_url(self, **_: Any) -> str:
        raise ProviderError("unsupported")

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        raise ProviderError("unsupported")

    def refresh(self, refresh_token: str) -> TokenSet:
        raise ProviderError("unsupported")

    def revoke(self, token: str) -> None:
        return None  # the owner revokes the key at the provider

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        raise ProviderError("unsupported")
