"""The standard-library HTTP transport (offline: the opener is replaced, nothing is sent)."""

import io
import urllib.error
import urllib.request
from email.message import Message
from typing import Any

import pytest

from app.connectors.http import MAX_RESPONSE_BYTES, TIMEOUT_SECONDS, UrllibTransport, _NoRedirect
from app.connectors.provider import ProviderError


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *rest: object) -> None:
        return None

    def read(self, limit: int = -1) -> bytes:
        return self._body[:limit]


class Opener:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.sent: list[tuple[urllib.request.Request, float]] = []

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        self.sent.append((request, timeout))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def transport(outcome: Any) -> tuple[UrllibTransport, Opener]:
    opener = Opener(outcome)
    t = UrllibTransport()
    t._opener = opener  # type: ignore[assignment]
    return t, opener


def test_only_https_is_ever_requested_and_nothing_is_sent_otherwise() -> None:
    t, opener = transport(FakeResponse(200, b"{}"))
    for url in ("http://oauth2.googleapis.com/token", "file:///etc/passwd", "ftp://x/y", "//x/y"):
        with pytest.raises(ProviderError) as raised:
            t.request("GET", url)
        assert raised.value.code == "provider_unavailable"
    assert opener.sent == []


def test_query_form_and_body_are_encoded_headers_pass_and_a_timeout_applies() -> None:
    t, opener = transport(FakeResponse(200, b'{"ok": true}'))
    response = t.request(
        "GET",
        "https://gmail.googleapis.com/x",
        headers={"Authorization": "Bearer t"},
        params={"labelIds": ["A", "B"], "q": "a b&c"},
    )
    request, timeout = opener.sent[0]
    assert (response.status, response.body) == (200, b'{"ok": true}') and timeout == TIMEOUT_SECONDS
    assert request.full_url == "https://gmail.googleapis.com/x?labelIds=A&labelIds=B&q=a+b%26c"
    assert request.get_header("Authorization") == "Bearer t" and request.data is None
    t.request("POST", "https://oauth2.googleapis.com/token", form={"code": "a b", "k": "v"})
    form = opener.sent[1][0]
    assert form.data == b"code=a+b&k=v" and form.get_method() == "POST"
    assert form.get_header("Content-type") == "application/x-www-form-urlencoded"
    t.request(
        "POST",
        "https://gmail.googleapis.com/d",
        body=b"{}",
        headers={"Content-Type": "application/json"},
    )
    assert opener.sent[2][0].data == b"{}"


def test_error_statuses_are_responses_and_network_failures_are_a_fixed_error() -> None:
    http_error = urllib.error.HTTPError(
        "https://x",
        403,
        "Forbidden",
        Message(),
        io.BytesIO(b'{"error": "SECRET-BODY"}'),
    )
    t, _ = transport(http_error)
    response = t.request("GET", "https://gmail.googleapis.com/x")
    assert response.status == 403 and b"SECRET-BODY" in response.body
    assert "SECRET-BODY" not in repr(response)  # the body is not in the object's repr
    for failure in (
        urllib.error.URLError("secret host"),
        TimeoutError("secret"),
        OSError("secret"),
    ):
        t, _ = transport(failure)
        with pytest.raises(ProviderError) as raised:
            t.request("GET", "https://gmail.googleapis.com/x")
        assert raised.value.code == "provider_unavailable" and "secret" not in repr(raised.value)


def test_the_response_size_is_bounded() -> None:
    t, _ = transport(FakeResponse(200, b"x" * (MAX_RESPONSE_BYTES + 10)))
    assert len(t.request("GET", "https://gmail.googleapis.com/x").body) == MAX_RESPONSE_BYTES


def test_redirects_are_never_followed_so_a_token_cannot_leave_for_another_host() -> None:
    handler = _NoRedirect()
    request = urllib.request.Request("https://gmail.googleapis.com/x")
    refused = handler.redirect_request(  # type: ignore[func-returns-value]
        request, None, 302, "Found", {}, "https://evil.example/"
    )
    assert refused is None
    real = UrllibTransport()
    assert any(isinstance(h, _NoRedirect) for h in real._opener.handlers)  # type: ignore[attr-defined]
