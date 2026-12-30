"""S4-T17: the owner sees the waiting screen before approving a click or a text.

The environment that waits is known only to the worker process; the owner's browser talks only to
the API. ``ScreenServer`` (worker) answers one question, "what is on the screen of exactly this
waiting session now?", and ``ScreenClient`` (API) asks it.

- It can only look: the request carries no action, and it neither resumes nor extends a session.
- The request is signed, for one tenant, task and session, for seconds and one use. The answer is
  encrypted for that one request. Both keys come from ``NEXORO_SCREEN_VIEW_KEY``, which only those
  two processes hold, so the network between them learns nothing and can forge nothing.
- The picture is never stored or logged on either side.

Off unless configured: the worker needs the key and ``NEXORO_SCREEN_VIEW_LISTEN`` (``host:port``; a
loopback or private address, never public), the API the key and ``NEXORO_SCREEN_VIEW_URL``. Off
means no computer action can be approved or run."""

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.connectors.crypto import (
    NONCE_BYTES,
    CredentialCipher,
    CredentialError,
    CredentialKey,
    SealedSecret,
)
from app.db.errors import DatabaseConfigError
from app.sandbox.environment import (
    KEY_BYTES,
    CredentialRejected,
    action_digest,
    environment_key,
    issue,
    verify,
)

logger = logging.getLogger("nexoro.sandbox")
KEY_VARIABLE = "NEXORO_SCREEN_VIEW_KEY"  # 64+ hex characters; the same value in both processes
LISTEN_VARIABLE = "NEXORO_SCREEN_VIEW_LISTEN"
URL_VARIABLE = "NEXORO_SCREEN_VIEW_URL"
PATH = "/screen"
MAX_REQUEST = 4096
TIMEOUT = 45.0  # longer than one action may take at the provider (E2BSettings.action_timeout)
_LOOK = {"look": True}  # what every request is signed for; an environment has no such action
_STATUS = {"session_lost": 410, "too_soon": 429}  # anything else: 503
_KEY_ID = "screen"


class ScreenUnavailable(Exception):  # noqa: N818 - an outcome, not a fault
    """No picture. ``code``: session_lost, too_soon or screen_unavailable."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Link:
    """The two keys, derived so neither can be used for the other purpose or for an environment."""

    def __init__(self, master: bytes) -> None:
        self.signing = environment_key(master, "screen-view.request")
        reply = environment_key(master, "screen-view.reply")
        self._cipher = CredentialCipher(CredentialKey(_KEY_ID, reply))

    @staticmethod
    def _bound(tenant: UUID, token: str) -> dict[str, Any]:
        return {
            "purpose": "screen_view",
            "tenant_id": tenant,
            "record_id": hashlib.sha256(token.encode()).hexdigest(),
        }

    def seal(self, picture: bytes, tenant: UUID, token: str) -> bytes:
        sealed = self._cipher.seal(picture, **self._bound(tenant, token))
        return sealed.nonce + sealed.ciphertext

    def open(self, body: bytes, tenant: UUID, token: str) -> bytes:
        sealed = SealedSecret(_KEY_ID, body[:NONCE_BYTES], body[NONCE_BYTES:])
        return self._cipher.open(sealed, **self._bound(tenant, token))


class ScreenClient:
    def __init__(
        self, master: bytes, url: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._link = _Link(master)
        self._url = url.rstrip("/") + PATH
        self._http = httpx.Client(timeout=TIMEOUT, transport=transport, trust_env=False)

    def picture(self, *, tenant: UUID, agent: UUID, task: UUID, session: str) -> bytes:
        """The PNG on that session's screen now, or ``ScreenUnavailable``."""
        token = issue(
            self._link.signing, tenant=tenant, agent=agent, task=task, attempt=0, env=session,
            action=_LOOK, now=time.time(),
        )  # fmt: skip
        try:
            reply = self._http.post(self._url, content=token)
            if reply.status_code == 200:
                return self._link.open(reply.content, tenant, token)
        except (httpx.HTTPError, CredentialError):
            raise ScreenUnavailable("screen_unavailable") from None
        codes = {status: code for code, status in _STATUS.items()}
        raise ScreenUnavailable(codes.get(reply.status_code, "screen_unavailable"))


class ScreenServer:
    """``look(tenant, task, session)`` returns the PNG or raises ``ScreenUnavailable``."""

    def __init__(
        self, master: bytes, address: tuple[str, int], look: Callable[[UUID, UUID, UUID], bytes]
    ) -> None:
        self._link, self._address, self._look = _Link(master), address, look
        self._used: dict[str, int] = {}  # request id -> when it expires anyway
        self._lock = threading.Lock()
        self._http: ThreadingHTTPServer | None = None

    def _admit(self, token: str) -> tuple[UUID, UUID, UUID]:
        now = time.time()
        claims = verify(self._link.signing, token, now=now)
        if claims.get("act") != action_digest(_LOOK):
            raise CredentialRejected("credential_binding")
        with self._lock:
            self._used = {k: exp for k, exp in self._used.items() if exp >= now}
            if claims["jti"] in self._used:
                raise CredentialRejected("credential_replayed")
            self._used[claims["jti"]] = claims["exp"]
        return UUID(claims["tenant"]), UUID(claims["task"]), UUID(claims["env"])

    def answer(self, token: str) -> tuple[int, bytes]:
        """(HTTP status, body). Only a 200 has a body, and it is encrypted."""
        try:
            tenant, task, session = self._admit(token)
        except (CredentialRejected, KeyError, ValueError):
            return 403, b""
        try:
            return 200, self._link.seal(self._look(tenant, task, session), tenant, token)
        except ScreenUnavailable as refused:
            return _STATUS.get(refused.code, 503), b""
        except Exception:
            logger.warning("a waiting screen could not be shown (details withheld)")
            return 503, b""

    def start(self) -> int:
        """Listen in the background; returns the port. ``OSError`` if the address is not free."""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10  # a caller that sends nothing is dropped

            def do_POST(self) -> None:  # noqa: N802 - the http.server contract
                size = self.headers.get("Content-Length", "")
                if self.path != PATH or not size.isdecimal() or int(size) > MAX_REQUEST:
                    status, body = 404, b""
                else:
                    status, body = outer.answer(self.rfile.read(int(size)).decode("latin-1"))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                return None

        self._http = ThreadingHTTPServer(self._address, Handler)
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        return int(self._http.server_address[1])

    def stop(self) -> None:
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()


def _configured(environ: Mapping[str, str], other: str) -> tuple[bytes, str] | None:
    raw, value = environ.get(KEY_VARIABLE, "").strip(), environ.get(other, "").strip()
    if not raw and not value:
        return None
    if not raw or not value:
        raise DatabaseConfigError(f"{KEY_VARIABLE} and {other} must be set together")
    try:
        master = bytes.fromhex(raw)
    except ValueError:
        raise DatabaseConfigError(f"{KEY_VARIABLE} must be hexadecimal") from None
    if len(master) < KEY_BYTES:
        raise DatabaseConfigError(f"{KEY_VARIABLE} must be at least 64 hex characters")
    return master, value


def client_from_environ(environ: Mapping[str, str]) -> ScreenClient | None:
    found = _configured(environ, URL_VARIABLE)
    if found is None:
        return None
    url = urlsplit(found[1])
    if url.scheme not in ("http", "https") or not url.hostname or url.path.strip("/") or url.query:
        raise DatabaseConfigError(f"{URL_VARIABLE} must be http(s)://host:port")
    return ScreenClient(*found)


def server_from_environ(
    environ: Mapping[str, str], look: Callable[[UUID, UUID, UUID], bytes]
) -> ScreenServer | None:
    found = _configured(environ, LISTEN_VARIABLE)
    if found is None:
        return None
    host, _, port = found[1].rpartition(":")
    if not host or not port.isdecimal() or not 0 < int(port) < 65536:
        raise DatabaseConfigError(f"{LISTEN_VARIABLE} must be host:port")
    return ScreenServer(found[0], (host, int(port)), look)
