# ruff: noqa: E501
"""LOCAL ONLY: a mailbox provider stand-in for the throwaway stack. No network: the real AgentMail adapter runs over this
in-memory transport, so connecting an account and creating a mailbox exercise the production code without any provider.
A key must start with ``am_test_`` (anything else is refused like a wrong key); an inbox is idempotent on ``client_id``."""

import json
from collections.abc import Mapping
from typing import Any

from app.connectors import agentidentity, agentidentity_phone, agentmail, gmail, slack
from app.connectors.http import HttpResponse
from app.connectors.provider import ToolRegistry


class FakeMail:
    def __init__(self) -> None:
        self.inboxes: dict[str, dict[str, str]] = {}
        self.requests: list[tuple[str, str]] = []

    def request(self, method: str, url: str, *, headers: Mapping[str, str] | None = None, params: Mapping[str, Any] | None = None, form: Mapping[str, str] | None = None, body: bytes | None = None, timeout: float | None = None) -> HttpResponse:  # fmt: skip
        self.requests.append((method, url.removeprefix(agentmail.API)))
        if not str((headers or {}).get("Authorization", "")).startswith("Bearer am_test_"):
            return HttpResponse(401, b'{"message": "invalid key"}')
        path = url.removeprefix(agentmail.API)
        data = json.loads(body) if body else {}
        if method == "GET" and path.startswith("/inboxes"):
            return HttpResponse(200, json.dumps({"inboxes": list(self.inboxes.values())}).encode())
        if method == "POST" and path == "/inboxes":
            made = self.inboxes.setdefault(
                data["client_id"],
                {
                    "inbox_id": f"{data['username']}@fake-mail.test",
                    "email": f"{data['username']}@fake-mail.test",
                },
            )
            return HttpResponse(200, json.dumps(made).encode())
        if method == "POST" and path == "/webhooks":
            return HttpResponse(200, b'{"webhook_id": "w1", "secret": "whsec_fake"}')
        return HttpResponse(404, b'{"message": "unscripted"}')


class FakeAid:
    """Agent Identity stand-in (S4-T11 screen check): an organisation key, one identity, one inbound email and one
    outbound DRAFT the agent may or may not have made. ``events`` is not served, so only the list path pulls."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        form: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        path = url.removeprefix(agentidentity.API)
        self.requests.append((method, path))
        if not str((headers or {}).get("Authorization", "")).startswith("Bearer am_test_"):
            return HttpResponse(401, b'{"error": {"code": "invalid_key"}}')
        ok = lambda data: HttpResponse(200, json.dumps(data).encode())  # noqa: E731
        if method == "GET" and path == "/me":
            return ok({"actor_type": "user"})
        if method == "POST" and path == "/identities":
            handle = json.loads(body or b"{}")["handle"]
            return ok({"id": "idn_demo", "mailbox_address": f"{handle}@fake-aid.test"})
        if method == "GET" and path == "/identities/idn_demo/mail/messages":
            inbound = {
                "id": "msg_in_1",
                "thread_id": "th_1",
                "direction": "inbound",
                "status": "received",
                "from": [{"address": "jane@example.com", "name": "Jane"}],
                "to": [{"address": "research-agent@fake-aid.test", "name": None}],
                "subject": "Quote for the spring offer",
                "text_body": "Please send a quote.",
                "created_at": "2026-12-07T09:00:00Z",
            }
            draft = {
                "id": "draft_demo_1",
                "thread_id": "th_1",
                "direction": "outbound",
                "status": "draft",
                "created_at": "2026-12-07T09:00:05Z",
                "to": [{"address": "jane@example.com"}],
            }
            return ok({"items": [inbound, draft], "next_cursor": None})
        return HttpResponse(404, b'{"error": {"code": "not_found"}}')


def install(production: Any) -> FakeMail:
    """Make the API's provider catalog use the stand-in for AgentMail (everything else as built)."""
    fake = FakeMail()
    original = production.build_connector_catalog

    def catalog(environ: Mapping[str, str]) -> Any:
        cipher, _ = original(environ)
        providers = [
            gmail.GmailProvider(gmail.load_config(environ)),
            agentmail.AgentMailProvider(fake),
            agentidentity.AgentIdentityProvider(FakeAid()),
            slack.SlackProvider(),
            agentidentity_phone.AgentIdentityPhoneProvider(),
        ]
        return cipher, ToolRegistry(providers)

    production.build_connector_catalog = catalog
    return fake
