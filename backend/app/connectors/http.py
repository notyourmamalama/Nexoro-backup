"""The one outbound HTTP surface of the connectors, on the standard library.

Why not ``httpx``: it is a dev-only dependency, and ``tests/test_auth_signature.py`` pins that the
runtime manifest adds no HTTP client (a recorded Stage 1 decision). Adding one is a decision for the
owner, not for this module; the surface is small enough that ``urllib`` is adequate, and everything
above this file depends on ``HttpTransport``, so swapping in ``httpx`` later changes only this file.

Safety properties, all enforced here and tested: https only (no ``file:``/``ftp:``/plain http),
redirects are refused (a token must never follow a redirect to another host), a hard timeout, and
a network failure is a fixed ``ProviderError`` that carries no host, path or message.
"""

import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode

from app.connectors.provider import ProviderError

TIMEOUT_SECONDS = 10.0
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
    ) -> HttpResponse:
        """Any HTTP status is an ``HttpResponse``; a failure to get one is ``ProviderError``."""
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the 3xx is then returned as an error response, never followed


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
    ) -> HttpResponse:
        if not url.startswith("https://"):
            raise ProviderError("provider_unavailable")  # never plain http, never another scheme
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        data = urlencode(form).encode() if form is not None else body
        sent = dict(headers or {})
        if form is not None:
            sent["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=data, headers=sent, method=method)  # noqa: S310 - https only, checked above
        try:
            with self._opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
                return HttpResponse(response.status, response.read(MAX_RESPONSE_BYTES))
        except urllib.error.HTTPError as error:  # 4xx, 5xx and refused redirects carry a status
            return HttpResponse(error.code, error.read(MAX_RESPONSE_BYTES))
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProviderError("provider_unavailable") from None
