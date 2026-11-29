"""The one outbound HTTP surface of the connectors, on the standard library.

Why not ``httpx``: it is a dev-only dependency, and ``tests/test_auth_signature.py`` pins that the
runtime manifest adds no HTTP client (a recorded Stage 1 decision). Adding one is a decision for the
owner, not for this module; the surface is small enough that ``urllib`` is adequate, and everything
above this file depends on ``HttpTransport``, so swapping in ``httpx`` later changes only this file.

Safety properties, all enforced here and tested: https only (no ``file:``/``ftp:``/plain http),
redirects are refused (a token must never follow a redirect to another host), a hard timeout, and
a network failure is a fixed ``ProviderError`` that carries no host, path or message.
"""

import errno
import http.client
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode

from app.connectors.provider import ProviderError

TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 60.0  # a caller may ask for longer than the default, never for unbounded
MAX_RESPONSE_BYTES = 2_000_000


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes = field(repr=False)


class HttpTransport(Protocol):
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
        """Any HTTP status is an ``HttpResponse``; a failure to get one is ``ProviderError`` whose
        ``reason`` names how it failed. ``timeout`` (seconds) overrides the default for one call."""
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the 3xx is then returned as an error response, never followed


def classify_failure(error: BaseException) -> str:
    """A fixed word for how a request failed before any answer: ``timeout``, ``tls``, ``dns``,
    ``reset``, ``unreachable``, ``protocol`` or ``network``. Looks only at the exception TYPE, never
    its text, so no host, path, credential or provider message can reach a log through it."""
    cause: BaseException = (
        error.reason
        if isinstance(error, urllib.error.URLError) and isinstance(error.reason, BaseException)
        else error
    )
    if isinstance(cause, TimeoutError):  # socket.timeout is TimeoutError
        return "timeout"
    if isinstance(cause, ssl.SSLError):
        return "tls"
    if isinstance(cause, socket.gaierror):
        return "dns"
    if isinstance(cause, ConnectionResetError | ConnectionAbortedError | BrokenPipeError):
        return "reset"
    if isinstance(cause, ConnectionRefusedError) or (
        isinstance(cause, OSError)
        and cause.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN)
    ):
        return "unreachable"
    if isinstance(cause, http.client.HTTPException):
        return "protocol"
    return "network"


class UrllibTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)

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
        if not url.startswith("https://"):
            raise ProviderError(
                "provider_unavailable", "scheme"
            )  # never plain http, never another scheme
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        data = urlencode(form).encode() if form is not None else body
        sent = dict(headers or {})
        if form is not None:
            sent["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=data, headers=sent, method=method)  # noqa: S310 - https only, checked above
        try:
            limit = (
                TIMEOUT_SECONDS if timeout is None else min(max(timeout, 1.0), MAX_TIMEOUT_SECONDS)
            )
            with self._opener.open(request, timeout=limit) as response:  # noqa: S310
                return HttpResponse(response.status, response.read(MAX_RESPONSE_BYTES))
        except urllib.error.HTTPError as error:  # 4xx, 5xx and refused redirects carry a status
            return HttpResponse(error.code, error.read(MAX_RESPONSE_BYTES))
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            raise ProviderError("provider_unavailable", classify_failure(error)) from None
