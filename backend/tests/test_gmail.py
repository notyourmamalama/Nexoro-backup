"""Gmail provider behaviour against mocked Google endpoints (offline, no network)."""

import base64
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email import message_from_bytes
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.connectors import gmail
from app.connectors.gmail import COMPOSE, READONLY, GmailProvider, GoogleOAuthConfig
from app.connectors.http import HttpResponse
from app.connectors.provider import ProviderError, ToolRegistry
from app.db.errors import DatabaseConfigError

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
CONFIG = GoogleOAuthConfig(
    "client-id.apps.example", "client-secret-VALUE", "https://app.example/cb"
)
ACCESS = "ya29.ACCESS-SECRET"


class Google:
    """A scripted Google: records every request, answers by URL."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: dict[str, httpx.Response] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for prefix, response in self.responses.items():
            if str(request.url).startswith(prefix):
                return response
        return httpx.Response(404, json={"error": "unscripted"})

    def provider(self, config: GoogleOAuthConfig | None = CONFIG) -> GmailProvider:
        return GmailProvider(config, MockTransport(self), clock=lambda: NOW)


class MockTransport:
    """An ``HttpTransport`` over a scripted handler, behaving like the real one: any status is a
    response, a network failure is the fixed ``provider_unavailable`` error."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self._handler = handler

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
        try:
            request = httpx.Request(
                method, url, headers=headers, params=params, data=form, content=body
            )
            response = self._handler(request)
            return HttpResponse(response.status_code, response.content)
        except httpx.HTTPError:
            raise ProviderError("provider_unavailable") from None


@pytest.fixture
def google() -> Google:
    return Google()


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


# ------------------------------------------------------------------ catalog and least privilege


def test_the_scopes_are_least_privilege_and_every_tool_is_registered_with_valid_schemas() -> None:
    assert set(gmail.SPEC.scopes) == {READONLY, COMPOSE, gmail.SEND}  # no modify, no full mailbox
    registry = ToolRegistry([GmailProvider(None)])
    assert [t.id for t in registry.tools()] == [
        "gmail.create_draft",
        "gmail.get_message",
        "gmail.list_messages",
        "gmail.search_messages",
        "gmail.send_message",
    ]
    for tool in registry.tools():
        assert tool.connector_id == "gmail" and tool.enabled and tool.version == 1
        assert set(tool.required_scopes) <= set(gmail.SPEC.scopes)
    needs = {t.id: t.required_scopes for t in registry.tools()}
    assert needs["gmail.create_draft"] == (COMPOSE,) and needs["gmail.send_message"] == (
        gmail.SEND,
    )
    assert all(
        v == (READONLY,)
        for k, v in needs.items()
        if k not in ("gmail.create_draft", "gmail.send_message")
    )
    assert [t.id for t in registry.tools() if "send" in t.id] == [
        "gmail.send_message"
    ]  # the one send tool


def test_the_registry_refuses_duplicates_and_tools_needing_scopes_the_connector_lacks() -> None:
    with pytest.raises(ValueError, match="duplicate connector"):
        ToolRegistry([GmailProvider(None), GmailProvider(None)])
    wider = gmail.TOOLS[0].model_copy(update={"required_scopes": ("https://mail.google.com/",)})

    class Wide(GmailProvider):
        tools = (wider, *gmail.TOOLS[1:])

    with pytest.raises(ValueError, match="scope its connector does not offer"):
        ToolRegistry([Wide(None)])


# ------------------------------------------------------------------ configuration


def test_configuration_is_all_or_nothing_and_never_names_a_value() -> None:
    assert gmail.load_config({}) is None
    config = gmail.load_config(
        {
            gmail.CLIENT_ID_VARIABLE: "id",
            gmail.CLIENT_SECRET_VARIABLE: "s3cret-VALUE",
            gmail.REDIRECT_URI_VARIABLE: "https://app.example/cb",
        }
    )
    assert config is not None and "s3cret-VALUE" not in repr(config)
    for environ in (
        {gmail.CLIENT_ID_VARIABLE: "id"},
        {
            gmail.CLIENT_ID_VARIABLE: "id",
            gmail.CLIENT_SECRET_VARIABLE: "s3cret-VALUE",
            gmail.REDIRECT_URI_VARIABLE: "http://evil.example/cb",
        },
    ):
        with pytest.raises(DatabaseConfigError) as raised:
            gmail.load_config(environ)
        assert "s3cret-VALUE" not in str(raised.value) and "evil.example" not in str(raised.value)


def test_an_unconfigured_provider_does_nothing_over_the_network(google: Google) -> None:
    provider = google.provider(None)
    assert provider.configured is False
    for call in (
        lambda: provider.authorization_url(state="s", code_challenge="c", scopes=[READONLY]),
        lambda: provider.exchange_code("code", "verifier"),
        lambda: provider.refresh("r"),
    ):
        with pytest.raises(ProviderError) as raised:
            call()
        assert raised.value.code == "not_configured"
    assert google.requests == []


# ------------------------------------------------------------------ OAuth


def test_the_authorization_url_uses_pkce_offline_access_and_the_configured_redirect(
    google: Google,
) -> None:
    url = google.provider().authorization_url(
        state="STATE", code_challenge="CHAL", scopes=[READONLY]
    )
    parsed = urlparse(url)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == gmail.AUTH_URL
    assert query == {
        "response_type": "code",
        "client_id": CONFIG.client_id,
        "redirect_uri": CONFIG.redirect_uri,
        "scope": READONLY,
        "state": "STATE",
        "code_challenge": "CHAL",
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    assert CONFIG.client_secret not in url


def test_a_code_is_exchanged_with_its_verifier_and_the_tokens_are_parsed(google: Google) -> None:
    google.responses[gmail.TOKEN_URL] = httpx.Response(
        200,
        json={
            "access_token": ACCESS,
            "refresh_token": "1//REFRESH",
            "expires_in": 3600,
            "scope": f"{READONLY} {COMPOSE}",
        },
    )
    tokens = google.provider().exchange_code("the-code", "the-verifier")
    sent = parse_qs(google.requests[0].content.decode())
    assert sent["grant_type"] == ["authorization_code"] and sent["code"] == ["the-code"]
    assert sent["code_verifier"] == ["the-verifier"] and sent["redirect_uri"] == [
        CONFIG.redirect_uri
    ]
    assert (tokens.access_token, tokens.refresh_token) == (ACCESS, "1//REFRESH")
    assert tokens.scopes == (READONLY, COMPOSE) and tokens.expires_at is not None
    assert ACCESS not in repr(tokens) and "1//REFRESH" not in repr(tokens)


def test_a_refresh_keeps_the_refresh_token_google_does_not_repeat(google: Google) -> None:
    google.responses[gmail.TOKEN_URL] = httpx.Response(
        200, json={"access_token": "ya29.NEW", "expires_in": 3599, "scope": READONLY}
    )
    tokens = google.provider().refresh("1//KEEP")
    assert tokens.refresh_token == "1//KEEP" and tokens.access_token == "ya29.NEW"
    assert parse_qs(google.requests[0].content.decode())["grant_type"] == ["refresh_token"]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (
            httpx.Response(400, json={"error": "invalid_grant", "detail": "SECRET-BODY"}),
            "bad_request",
        ),
        (httpx.Response(401, text="SECRET-BODY"), "unauthorized"),
        (httpx.Response(403, text="SECRET-BODY"), "forbidden"),
        (httpx.Response(404, text="SECRET-BODY"), "not_found"),
        (httpx.Response(429, text="SECRET-BODY"), "rate_limited"),
        (httpx.Response(503, text="SECRET-BODY"), "provider_unavailable"),
        (httpx.Response(200, text="not json SECRET-BODY"), "bad_response"),
        (httpx.Response(200, json=["a list"]), "bad_response"),
        (httpx.Response(200, json={"access_token": "", "expires_in": 5}), "bad_response"),
    ],
)
def test_provider_failures_become_fixed_codes_that_never_carry_the_response(
    google: Google, response: httpx.Response, code: str
) -> None:
    google.responses[gmail.TOKEN_URL] = response
    with pytest.raises(ProviderError) as raised:
        google.provider().refresh("1//R")
    assert raised.value.code == code and "SECRET-BODY" not in repr(raised.value)


def test_a_network_failure_is_provider_unavailable(google: Google) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret host details", request=request)

    provider = GmailProvider(CONFIG, MockTransport(boom))
    with pytest.raises(ProviderError) as raised:
        provider.refresh("r")
    assert raised.value.code == "provider_unavailable" and "secret" not in repr(raised.value)
    with pytest.raises(ProviderError):
        provider.revoke("t")


def test_revoke_posts_the_token_to_googles_revocation_endpoint(google: Google) -> None:
    google.responses[gmail.REVOKE_URL] = httpx.Response(200)
    google.provider().revoke("1//R")
    assert parse_qs(google.requests[0].content.decode()) == {"token": ["1//R"]}


# ------------------------------------------------------------------ tools


def run(google: Google, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return google.provider().execute(tool, args, ACCESS)


def test_list_and_search_map_the_response_and_send_bounded_parameters(google: Google) -> None:
    google.responses[f"{gmail.API}/messages"] = httpx.Response(
        200,
        json={
            "messages": [{"id": "m1", "threadId": "t1"}, {"id": "m2", "threadId": "t2"}],
            "nextPageToken": "NEXT",
            "resultSizeEstimate": 2,
        },
    )
    listed = run(google, "gmail.list_messages", {"label_ids": ["INBOX"], "max_results": 2})
    assert listed == {
        "messages": [{"id": "m1", "thread_id": "t1"}, {"id": "m2", "thread_id": "t2"}],
        "next_page_token": "NEXT",
        "result_size_estimate": 2,
    }
    request = google.requests[0]
    assert request.headers["authorization"] == f"Bearer {ACCESS}" and request.method == "GET"
    assert parse_qs(urlparse(str(request.url)).query) == {
        "maxResults": ["2"],
        "labelIds": ["INBOX"],
    }
    run(google, "gmail.search_messages", {"query": "from:a@b.c is:unread", "page_token": "P"})
    query = parse_qs(urlparse(str(google.requests[1].url)).query)
    assert query["q"] == ["from:a@b.c is:unread"] and query["pageToken"] == ["P"]
    assert query["maxResults"] == ["10"]


def test_an_empty_mailbox_lists_no_messages(google: Google) -> None:
    google.responses[f"{gmail.API}/messages"] = httpx.Response(200, json={"resultSizeEstimate": 0})
    assert run(google, "gmail.list_messages", {}) == {"messages": [], "result_size_estimate": 0}


def test_get_message_returns_metadata_or_the_plain_text_body(google: Google) -> None:
    message = {
        "id": "m1",
        "threadId": "t1",
        "snippet": "hello",
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "Subject", "value": "Invoice"},
                {"name": "From", "value": "a@example.com"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Date", "value": "Mon, 16 Nov 2026 09:00:00 +0000"},
                {"name": "X-Other", "value": "dropped"},
            ],
            "parts": [
                {"mimeType": "text/html", "body": {"data": b64("<b>no</b>")}},
                {"mimeType": "text/plain", "body": {"data": b64("Pay by Friday")}},
            ],
        },
    }
    google.responses[f"{gmail.API}/messages/m1"] = httpx.Response(200, json=message)
    meta = run(google, "gmail.get_message", {"message_id": "m1"})
    assert meta["subject"] == "Invoice" and meta["from"] == "a@example.com"
    assert (
        "body_text" not in meta
        and "x-other" not in meta
        and meta["label_ids"] == ["INBOX", "UNREAD"]
    )
    assert parse_qs(urlparse(str(google.requests[0].url)).query)["format"] == ["metadata"]
    full = run(google, "gmail.get_message", {"message_id": "m1", "format": "full"})
    assert full["body_text"] == "Pay by Friday"
    assert parse_qs(urlparse(str(google.requests[1].url)).query)["format"] == ["full"]


def test_a_huge_body_is_cut_to_the_output_limit(google: Google) -> None:
    google.responses[f"{gmail.API}/messages/m1"] = httpx.Response(
        200,
        json={
            "id": "m1",
            "threadId": "t",
            "payload": {"mimeType": "text/plain", "body": {"data": b64("x" * 50_000)}},
        },
    )
    assert (
        len(run(google, "gmail.get_message", {"message_id": "m1", "format": "full"})["body_text"])
        == 20_000
    )


def test_create_draft_builds_one_rfc822_message_and_never_sends(google: Google) -> None:
    google.responses[f"{gmail.API}/drafts"] = httpx.Response(
        200, json={"id": "d1", "message": {"id": "m9", "threadId": "t9"}}
    )
    out = run(
        google,
        "gmail.create_draft",
        {
            "to": ["a@example.com", "b@example.com"],
            "cc": ["c@example.com"],
            "subject": "Hi",
            "body": "Body ü",
        },
    )
    assert out == {"draft_id": "d1", "message_id": "m9"}
    [request] = google.requests
    assert request.method == "POST" and request.url.path.endswith("/drafts")
    assert not any("send" in str(r.url) for r in google.requests)
    raw = json.loads(request.content)["message"]["raw"]
    parsed = message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    assert parsed["To"] == "a@example.com, b@example.com" and parsed["Cc"] == "c@example.com"
    assert parsed["Subject"] == "Hi" and "Body" in parsed.get_payload(decode=True).decode()  # type: ignore[union-attr]


def test_a_header_injection_attempt_is_refused_before_anything_is_sent(google: Google) -> None:
    with pytest.raises(ProviderError) as raised:
        run(
            google,
            "gmail.create_draft",
            {"to": ["a@example.com"], "subject": "Hi\nBcc: x@y.z", "body": "b"},
        )
    assert raised.value.code == "bad_request" and google.requests == []


def test_an_unknown_tool_is_refused(google: Google) -> None:
    with pytest.raises(ProviderError) as raised:
        run(google, "gmail.delete_message", {})
    assert raised.value.code == "unknown_tool" and google.requests == []
