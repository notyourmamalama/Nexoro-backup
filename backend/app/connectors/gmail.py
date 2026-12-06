# ruff: noqa: E501 - prose docstrings
"""Gmail, the first provider: official Google OAuth 2.0 and Gmail REST v1 endpoints.

Why REST over ``app.connectors.http`` and not ``google-api-python-client``: the SDK would add a
dozen packages, a blocking ``httplib2`` transport that cannot be mocked like the rest of the code
base, and its own credential objects that we would have to bridge back into our encrypted storage.
The REST surface used here is four calls. The provider is behind
``app.connectors.provider.Provider``, so swapping in the SDK later changes only this file.

Least privilege: reading uses ``gmail.readonly`` (``gmail.metadata`` cannot search), drafts use
``gmail.compose``, sending uses ``gmail.send`` (send only, no read). The only send tool is
``gmail.send_message``: SENSITIVE, so it needs a human approval of the exact message, and it is
reachable only through an assigned channel (``ChannelService.guard``). No broader scope
(``gmail.modify``, the full ``mail.google.com``) is offered at all.

Inbound uses Google's documented push design: ``users.watch`` publishes mailbox changes to a Cloud
Pub/Sub topic; the notification carries only ``emailAddress`` and ``historyId``, so the content is
always fetched here with ``users.history.list`` and ``users.messages.get``.

Nothing here logs or raises provider response bodies: errors are fixed codes (``ProviderError``).
"""

import base64
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any
from urllib.parse import urlencode

from app.comms.models import MAX_SHORT, MAX_TEXT, InboundMessage
from app.connectors.http import HttpTransport, UrllibTransport
from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, TokenSet
from app.db.errors import DatabaseConfigError

CLIENT_ID_VARIABLE = "GOOGLE_OAUTH_CLIENT_ID"
CLIENT_SECRET_VARIABLE = "GOOGLE_OAUTH_CLIENT_SECRET"  # noqa: S105 - a variable name
REDIRECT_URI_VARIABLE = "GOOGLE_OAUTH_REDIRECT_URI"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
SEND = "https://www.googleapis.com/auth/gmail.send"
CONNECTOR_ID = "gmail"
SEND_TOOL = "gmail.send_message"
MAX_BODY_CHARS = 20_000

_EMAIL = r"^[^\s@<>,;\"\\]{1,64}@[^\s@<>,;\"\\]{1,190}$"
_MESSAGE_ID = r"^[A-Za-z0-9_-]{1,64}$"
THREAD_ID = r"^[A-Za-z0-9_-]{1,64}$"
RFC_MESSAGE_ID = (
    r"^<[^\s<>]{1,300}>$"  # an RFC 5322 Message-ID: no whitespace, so no header injection
)

SPEC = ConnectorSpec(
    id="gmail",
    name="Gmail",
    description="Read and search a Gmail mailbox, create drafts and, with human approval, send.",
    auth_type=AuthType.OAUTH2,
    scopes={
        READONLY: "Read, list and search messages (no changes)",
        COMPOSE: "Create drafts (Google's scope also permits sending; only gmail.send_message sends)",
        SEND: "Send messages you have approved (cannot read the mailbox)",
    },
)

_PAGING: dict[str, Any] = {
    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
    "page_token": {"type": "string", "minLength": 1, "maxLength": 500},
}
_MESSAGE_LIST: dict[str, Any] = {
    "type": "object",
    "properties": {
        "messages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "thread_id": {"type": "string"}},
                "required": ["id", "thread_id"],
            },
        },
        "next_page_token": {"type": "string"},
        "result_size_estimate": {"type": "integer"},
    },
    "required": ["messages"],
}
TOOLS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        id="gmail.list_messages",
        name="List Gmail messages",
        description="List message ids, newest first, optionally limited to labels.",
        connector_id="gmail",
        input_schema={
            "type": "object",
            "properties": {
                "label_ids": {
                    "type": "array",
                    "items": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,64}$"},
                    "maxItems": 10,
                },
                **_PAGING,
            },
            "additionalProperties": False,
        },
        output_schema=_MESSAGE_LIST,
        required_scopes=(READONLY,),
        risk=ToolRisk.READ,
    ),
    ToolDefinition(
        id="gmail.search_messages",
        name="Search Gmail messages",
        description="Search with Gmail query syntax and return matching message ids.",
        connector_id="gmail",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 500},
                **_PAGING,
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        output_schema=_MESSAGE_LIST,
        required_scopes=(READONLY,),
        risk=ToolRisk.READ,
    ),
    ToolDefinition(
        id="gmail.get_message",
        name="Get a Gmail message",
        description="Read one message: headers and snippet, and the plain-text body for 'full'.",
        connector_id="gmail",
        input_schema={
            "type": "object",
            "properties": {
                "message_id": {"type": "string", "pattern": _MESSAGE_ID},
                "format": {"enum": ["metadata", "full"]},
            },
            "required": ["message_id"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "thread_id": {"type": "string"},
                "snippet": {"type": "string"},
                "label_ids": {"type": "array", "items": {"type": "string"}},
                "subject": {"type": "string"},
                "from": {"type": "string"},
                "to": {"type": "string"},
                "date": {"type": "string"},
                "body_text": {"type": "string", "maxLength": MAX_BODY_CHARS},
            },
            "required": ["id", "thread_id"],
        },
        required_scopes=(READONLY,),
        risk=ToolRisk.READ,
    ),
    ToolDefinition(
        id="gmail.create_draft",
        name="Create a Gmail draft",
        description="Save a draft message. It is never sent.",
        connector_id="gmail",
        input_schema={
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string", "pattern": _EMAIL},
                    "minItems": 1,
                    "maxItems": 10,
                },
                "cc": {
                    "type": "array",
                    "items": {"type": "string", "pattern": _EMAIL},
                    "maxItems": 10,
                },
                "subject": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 300,
                    "pattern": r"^[^\r\n]*$",
                },
                "body": {"type": "string", "minLength": 1, "maxLength": 50_000},
            },
            "required": ["to", "subject", "body"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"draft_id": {"type": "string"}, "message_id": {"type": "string"}},
            "required": ["draft_id"],
        },
        required_scopes=(COMPOSE,),
        risk=ToolRisk.SENSITIVE,  # PIB-5: it writes into the user's mailbox, an external system
    ),
    ToolDefinition(
        id=SEND_TOOL,
        name="Send an email from the connected Gmail mailbox",
        description="Send a plain-text email from the agent's Gmail mailbox. Needs human approval.",
        connector_id="gmail",
        input_schema={
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string", "pattern": _EMAIL},
                    "minItems": 1,
                    "maxItems": 5,
                },
                "subject": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 300,
                    "pattern": r"^[^\r\n]*$",
                },
                "text": {"type": "string", "minLength": 1, "maxLength": 20_000},
                "channel": {"type": "string", "maxLength": 320},
                # a reply: Gmail threads on threadId + In-Reply-To/References + a matching subject
                "thread_id": {"type": "string", "pattern": THREAD_ID},
                "in_reply_to": {"type": "string", "pattern": RFC_MESSAGE_ID},
            },
            "required": ["to", "subject", "text"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"message_id": {"type": "string"}, "thread_id": {"type": "string"}},
            "required": ["message_id"],
        },
        required_scopes=(SEND,),
        risk=ToolRisk.SENSITIVE,  # external outbound communication: PIB-5, human approval
    ),
)


@dataclass(frozen=True, slots=True)
class GoogleOAuthConfig:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str


def load_config(environ: Mapping[str, str]) -> GoogleOAuthConfig | None:
    """The OAuth application settings, ``None`` when none are set; half set is an error."""
    names = (CLIENT_ID_VARIABLE, CLIENT_SECRET_VARIABLE, REDIRECT_URI_VARIABLE)
    values = [environ.get(n, "") for n in names]
    if not any(values):
        return None
    missing = [n for n, v in zip(names, values, strict=True) if not v]
    if missing:
        raise DatabaseConfigError(f"{', '.join(missing)} must be set together with the others")
    client_id, client_secret, redirect = values
    if not (redirect.startswith("https://") or redirect.startswith("http://localhost")):
        raise DatabaseConfigError(f"{REDIRECT_URI_VARIABLE} must be https (or http://localhost)")
    return GoogleOAuthConfig(client_id, client_secret, redirect)


def _failure(status: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        429: "rate_limited",
    }.get(status, "provider_unavailable" if status >= 500 else "provider_error")


def _text(part: Mapping[str, Any]) -> str:
    """The first text/plain body in a message payload, decoded and bounded."""
    if part.get("mimeType") == "text/plain":
        data = (part.get("body") or {}).get("data")
        if isinstance(data, str):
            raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
            return raw.decode("utf-8", errors="replace")[:MAX_BODY_CHARS]
    for child in part.get("parts") or []:
        found = _text(child)
        if found:
            return found
    return ""


class GmailProvider:
    spec = SPEC
    tools = TOOLS

    def __init__(
        self,
        config: GoogleOAuthConfig | None,
        transport: HttpTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._config = config
        self._transport = transport or UrllibTransport()
        self._clock = clock

    @property
    def configured(self) -> bool:
        return self._config is not None

    def _need_config(self) -> GoogleOAuthConfig:
        if self._config is None:
            raise ProviderError("not_configured")
        return self._config

    # ------------------------------------------------------------------ OAuth

    def authorization_url(self, *, state: str, code_challenge: str, scopes: Sequence[str]) -> str:
        config = self._need_config()
        query = urlencode(
            {
                "response_type": "code",
                "client_id": config.client_id,
                "redirect_uri": config.redirect_uri,  # fixed by configuration, never by a caller
                "scope": " ".join(scopes),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",
            }
        )
        return f"{AUTH_URL}?{query}"

    def _send(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        response = self._transport.request(method, url, **kwargs)
        if response.status >= 400:
            raise ProviderError(_failure(response.status))
        try:
            data = json.loads(response.body)
        except ValueError:
            raise ProviderError("bad_response") from None
        if not isinstance(data, dict):
            raise ProviderError("bad_response")
        return data

    def _tokens(self, data: Mapping[str, Any], fallback_refresh: str | None = None) -> TokenSet:
        access = data.get("access_token")
        expires_in = data.get("expires_in")
        if not isinstance(access, str) or not access or not isinstance(expires_in, int | float):
            raise ProviderError("bad_response")
        refresh = data.get("refresh_token")
        scope = data.get("scope")
        return TokenSet(
            access_token=access,
            refresh_token=refresh if isinstance(refresh, str) else fallback_refresh,
            expires_at=self._clock() + timedelta(seconds=float(expires_in)),
            scopes=tuple(scope.split()) if isinstance(scope, str) else (),
        )

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        config = self._need_config()
        data = self._send(
            "POST",
            TOKEN_URL,
            form={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": code_verifier,
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "redirect_uri": config.redirect_uri,
            },
        )
        return self._tokens(data)

    def refresh(self, refresh_token: str) -> TokenSet:
        config = self._need_config()
        data = self._send(
            "POST",
            TOKEN_URL,
            form={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": config.client_id,
                "client_secret": config.client_secret,
            },
        )
        return self._tokens(data, fallback_refresh=refresh_token)

    def revoke(self, token: str) -> None:
        response = self._transport.request("POST", REVOKE_URL, form={"token": token})
        if response.status != 200:  # anything else is NOT a confirmed revocation
            raise ProviderError(_failure(response.status))

    # ------------------------------------------------------------------ tools

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        handlers = {
            "gmail.list_messages": self._list,
            "gmail.search_messages": self._list,
            "gmail.get_message": self._get,
            "gmail.create_draft": self._draft,
            SEND_TOOL: self._send_message,
        }
        handler = handlers.get(tool_id)
        if handler is None:
            raise ProviderError("unknown_tool")
        return handler(args, {"Authorization": f"Bearer {access_token}"})

    def _list(self, args: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        params: dict[str, Any] = {"maxResults": args.get("max_results", 10)}
        if "query" in args:
            params["q"] = args["query"]
        if args.get("label_ids"):
            params["labelIds"] = args["label_ids"]
        if "page_token" in args:
            params["pageToken"] = args["page_token"]
        data = self._send("GET", f"{API}/messages", headers=headers, params=params)
        out: dict[str, Any] = {
            "messages": [
                {"id": str(m["id"]), "thread_id": str(m.get("threadId", ""))}
                for m in data.get("messages", [])
                if isinstance(m, dict) and "id" in m
            ]
        }
        if isinstance(data.get("nextPageToken"), str):
            out["next_page_token"] = data["nextPageToken"]
        if isinstance(data.get("resultSizeEstimate"), int):
            out["result_size_estimate"] = data["resultSizeEstimate"]
        return out

    def _get(self, args: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        full = args.get("format") == "full"
        params: dict[str, Any] = {"format": "full" if full else "metadata"}
        if not full:
            params["metadataHeaders"] = ["Subject", "From", "To", "Date"]
        data = self._send(
            "GET", f"{API}/messages/{args['message_id']}", headers=headers, params=params
        )
        payload = data.get("payload") or {}
        header = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in payload.get("headers", [])
            if isinstance(h, dict)
        }
        out: dict[str, Any] = {
            "id": str(data.get("id", "")),
            "thread_id": str(data.get("threadId", "")),
            "snippet": str(data.get("snippet", "")),
            "label_ids": [str(label) for label in data.get("labelIds", [])],
        }
        for key in ("subject", "from", "to", "date"):
            if key in header:
                out[key] = header[key]
        if full:
            out["body_text"] = _text(payload)
        return out

    def _draft(self, args: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        message = EmailMessage()
        try:
            message["To"] = ", ".join(args["to"])
            if args.get("cc"):
                message["Cc"] = ", ".join(args["cc"])
            message["Subject"] = args["subject"]
        except ValueError:  # a header the email package refuses (e.g. an embedded newline)
            raise ProviderError("bad_request") from None
        message.set_content(args["body"])
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        data = self._send(
            "POST",
            f"{API}/drafts",
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps({"message": {"raw": raw}}).encode(),
        )
        out = {"draft_id": str(data.get("id", ""))}
        if isinstance(data.get("message"), dict) and "id" in data["message"]:
            out["message_id"] = str(data["message"]["id"])
        return out

    def _send_message(self, args: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        message = EmailMessage()
        try:
            message["To"] = ", ".join(args["to"])
            message["Subject"] = args["subject"]
            if args.get("in_reply_to"):
                message["In-Reply-To"] = args["in_reply_to"]
                message["References"] = args["in_reply_to"]
        except ValueError:
            raise ProviderError("bad_request") from None
        message.set_content(args["text"])
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        payload: dict[str, str] = {"raw": raw}
        if args.get("thread_id"):
            payload["threadId"] = args["thread_id"]
        data = self._send(
            "POST",
            f"{API}/messages/send",
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(payload).encode(),
        )
        if not isinstance(data.get("id"), str):
            raise ProviderError("bad_response")
        out = {"message_id": data["id"][:300]}
        if isinstance(data.get("threadId"), str):
            out["thread_id"] = data["threadId"][:300]
        return out

    # ------------------------------------------------- mailbox sync (documented Gmail REST)

    def _get_json(
        self, path: str, token: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._send(
            "GET", f"{API}{path}", headers={"Authorization": f"Bearer {token}"}, params=params or {}
        )

    def mailbox_address(self, token: str) -> str:
        """``users.getProfile``: the authenticated mailbox's address, lower-cased."""
        address = self._get_json("/profile", token).get("emailAddress")
        if not isinstance(address, str) or "@" not in address:
            raise ProviderError("bad_response")
        return address.lower()

    def account_identity(self, access_token: str) -> str:
        return self.mailbox_address(access_token)

    def start_watch(self, token: str, topic: str) -> tuple[str, datetime]:
        """``users.watch`` on INBOX: returns the starting ``historyId`` and the watch expiry. Google
        requires the watch to be renewed at least every 7 days (it recommends daily)."""
        data = self._send(
            "POST",
            f"{API}/watch",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            body=json.dumps(
                {"topicName": topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
            ).encode(),
        )
        history, expiry = data.get("historyId"), data.get("expiration")
        if not isinstance(history, str) or not isinstance(expiry, str) or not expiry.isdigit():
            raise ProviderError("bad_response")
        return history, datetime.fromtimestamp(int(expiry) / 1000, UTC)

    def history_page(
        self, token: str, start: str, page_token: str | None
    ) -> tuple[list[str], str | None, str | None, str]:
        """One ``users.history.list`` page of messages ADDED to INBOX since ``start``. Returns
        (message ids, last history record id, next page token, mailbox historyId). A ``start``
        too old raises ``ProviderError("not_found")`` (Google answers 404): the caller must resync."""
        params: dict[str, Any] = {
            "startHistoryId": start,
            "historyTypes": "messageAdded",
            "labelId": "INBOX",
            "maxResults": 100,
        }
        if page_token:
            params["pageToken"] = page_token
        data = self._get_json("/history", token, params)
        ids: list[str] = []
        last: str | None = None
        for record in data.get("history", []):
            if not isinstance(record, dict):
                continue
            if isinstance(record.get("id"), str):
                last = record["id"]
            for added in record.get("messagesAdded", []):
                message = added.get("message") if isinstance(added, dict) else None
                if not isinstance(message, dict) or not isinstance(message.get("id"), str):
                    continue
                labels = message.get("labelIds", [])
                if "INBOX" in labels and "SENT" not in labels and "DRAFT" not in labels:
                    ids.append(message["id"])
        newest = data.get("historyId")
        if not isinstance(newest, str):
            raise ProviderError("bad_response")
        nxt = data.get("nextPageToken")
        return ids, last, nxt if isinstance(nxt, str) else None, newest

    def inbound_message(self, token: str, message_id: str, mailbox: str) -> InboundMessage | None:
        """``users.messages.get`` normalised for the inbound pipeline; None when the message is gone
        (deleted before we read it) or was sent by the mailbox itself. The event id is derived from
        Gmail's immutable message id, so redelivery can never store a second event."""
        try:
            data = self._get_json(f"/messages/{message_id}", token, {"format": "full"})
        except ProviderError as error:
            if error.code == "not_found":
                return None
            raise
        payload = data.get("payload") or {}
        header = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in payload.get("headers", [])
            if isinstance(h, dict)
        }
        sender = parseaddr(header.get("from", ""))[1].lower()
        mid = data.get("id")
        rfc = header.get("message-id", "").strip()
        if not isinstance(mid, str) or not sender or sender == mailbox:
            return None
        try:
            when = datetime.fromtimestamp(int(data["internalDate"]) / 1000, UTC)
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            when = self._clock()
        return InboundMessage(
            event_id=f"gmail:{mid}"[:200],
            external_inbox_id=mailbox,
            message_id=rfc if re.fullmatch(RFC_MESSAGE_ID, rfc) else mid,
            thread_id=str(data.get("threadId", ""))[:300],
            sender=sender[:MAX_SHORT],
            subject=header.get("subject", "")[:MAX_SHORT],
            text=_text(payload)[:MAX_TEXT] or str(data.get("snippet", ""))[:MAX_TEXT],
            received_at=when,
        )

    def current_history_id(self, token: str) -> str:
        """``users.getProfile`` historyId: the mailbox's current position (a resync baseline)."""
        value = self._get_json("/profile", token).get("historyId")
        if not isinstance(value, str) or not value.isdigit():
            raise ProviderError("bad_response")
        return value

    def inbox_since(
        self, token: str, after: datetime, page_token: str | None
    ) -> tuple[list[str], str | None]:
        """``users.messages.list`` of INBOX mail newer than ``after`` (Gmail's ``after:`` operator
        takes epoch seconds): the documented way to resynchronise when history is gone. Returns
        (message ids, next page token)."""
        params: dict[str, Any] = {
            "q": f"in:inbox after:{int(after.timestamp())}",
            "maxResults": 100,
        }
        if page_token:
            params["pageToken"] = page_token
        data = self._get_json("/messages", token, params)
        ids = [
            m["id"]
            for m in data.get("messages", [])
            if isinstance(m, dict) and isinstance(m.get("id"), str)
        ]
        nxt = data.get("nextPageToken")
        return ids, nxt if isinstance(nxt, str) else None
