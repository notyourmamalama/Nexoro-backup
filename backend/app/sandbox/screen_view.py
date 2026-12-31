"""The screen of an agent's desktop, for a person: the waiting one before a click or a text is
approved (S4-T17), and the working one, live (S7-T03). And the way in for the person who pauses the
agent and uses its computer (S7-T06).

The environment is known only to the worker process; the owner's browser talks only to
the API. ``ScreenServer`` (worker) answers "what is on the screen now?" of exactly this waiting
session, or of exactly this running task, and ``ScreenClient`` (API) asks it. Every kind of request
is signed differently: one can never be used as another.

- A look carries no action, and it neither resumes nor extends a session. A pause or an action of a
  person is encrypted, and the signature covers exactly that person and that action.
- The request is signed, for one tenant, task and session, for seconds and one use. The answer is
  encrypted for that one request. Both keys come from ``NEXORO_SCREEN_VIEW_KEY``, which only those
  two processes hold, so the network between them learns nothing and can forge nothing.
- The picture is never stored or logged on either side.

Off unless configured: the worker needs the key and ``NEXORO_SCREEN_VIEW_LISTEN`` (``host:port``; a
loopback or private address, never public), the API the key and ``NEXORO_SCREEN_VIEW_URL``. Off
means no computer action can be approved or run."""

import hashlib
import json
import logging
import re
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
MAX_REQUEST = 32_768  # a text of 1000 characters, as JSON, encrypted
TIMEOUT = 45.0  # longer than one action may take at the provider (E2BSettings.action_timeout)
_LOOK = {"look": True}  # what every request is signed for; an environment has no such action
_WATCH = {"look": "live"}  # the same, for the working screen
_STATUS = {"session_lost": 410, "too_soon": 429}  # anything else: 503
_REFUSED = 422  # a pause or an action was refused; the body says why, encrypted
_CODE = re.compile(r"[a-z][a-z_]{0,63}")
_KEY_ID = "screen"


class ScreenUnavailable(Exception):  # noqa: N818 - an outcome, not a fault
    """No picture. ``code``: session_lost, too_soon, screen_unavailable, or why it was refused."""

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
    def _bound(tenant: UUID, token: str, purpose: str) -> dict[str, Any]:
        return {
            "purpose": purpose,
            "tenant_id": tenant,
            "record_id": hashlib.sha256(token.encode()).hexdigest(),
        }

    def seal(self, body: bytes, tenant: UUID, token: str, purpose: str = "screen_view") -> bytes:
        sealed = self._cipher.seal(body, **self._bound(tenant, token, purpose))
        return sealed.nonce + sealed.ciphertext

    def open(self, body: bytes, tenant: UUID, token: str, purpose: str = "screen_view") -> bytes:
        sealed = SealedSecret(_KEY_ID, body[:NONCE_BYTES], body[NONCE_BYTES:])
        return self._cipher.open(sealed, **self._bound(tenant, token, purpose))


class ScreenClient:
    def __init__(
        self, master: bytes, url: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._link = _Link(master)
        self._url = url.rstrip("/") + PATH
        self._http = httpx.Client(timeout=TIMEOUT, transport=transport, trust_env=False)

    def picture(self, *, tenant: UUID, agent: UUID, task: UUID, session: str) -> bytes:
        """The PNG on that waiting session's screen now, or ``ScreenUnavailable``."""
        return self._ask(tenant, agent, task, session, _LOOK)

    def live(self, *, tenant: UUID, agent: UUID, task: UUID) -> bytes:
        """The PNG on that running task's screen now, or ``ScreenUnavailable``."""
        return self._ask(tenant, agent, task, "", _WATCH)

    def pause(self, *, tenant: UUID, agent: UUID, task: UUID, by: UUID) -> None:
        """Ask the worker to pause that running task, or ``ScreenUnavailable``."""
        self._ask(tenant, agent, task, "", {"pause": True, "by": str(by)}, secret=True)

    def act(
        self, *, tenant: UUID, agent: UUID, task: UUID, by: UUID, action: dict[str, Any]
    ) -> bytes:
        """One action of the person who holds that paused task's computer, and the PNG after it."""
        question = {"action": action, "by": str(by)}
        return self._ask(tenant, agent, task, "", question, secret=True)

    def _ask(
        self, tenant: UUID, agent: UUID, task: UUID, env: str, question: dict[str, Any],
        secret: bool = False,
    ) -> bytes:  # fmt: skip
        token = issue(
            self._link.signing, tenant=tenant, agent=agent, task=task, attempt=0, env=env,
            action=question, now=time.time(),
        )  # fmt: skip
        content = token.encode()
        if secret:  # the question itself travels too, unreadable on the way
            plain = json.dumps(question).encode()
            content += b"\n" + self._link.seal(plain, tenant, token, "screen_control")
        refusal = ""
        try:
            reply = self._http.post(self._url, content=content)
            if reply.status_code == 200:
                return self._link.open(reply.content, tenant, token)
            if reply.status_code == _REFUSED:
                refusal = self._link.open(reply.content, tenant, token).decode()
        except (httpx.HTTPError, CredentialError):
            raise ScreenUnavailable("screen_unavailable") from None
        if _CODE.fullmatch(refusal):
            raise ScreenUnavailable(refusal)
        codes = {status: code for code, status in _STATUS.items()}
        raise ScreenUnavailable(codes.get(reply.status_code, "screen_unavailable"))


class ScreenServer:
    """``look(tenant, task, session)`` and ``watch(tenant, task)`` return the PNG or raise
    ``ScreenUnavailable``; so may ``pause(tenant, task, person)`` and ``control(tenant, task,
    action)``, which returns the PNG after the action. What is left out cannot be asked for."""

    def __init__(
        self,
        master: bytes,
        address: tuple[str, int],
        look: Callable[[UUID, UUID, UUID], bytes],
        watch: Callable[[UUID, UUID], bytes] | None = None,
        pause: Callable[[UUID, UUID, UUID], None] | None = None,
        control: Callable[[UUID, UUID, dict[str, Any]], bytes] | None = None,
    ) -> None:
        self._link, self._address = _Link(master), address
        self._look, self._watch = look, watch
        self._pause, self._control = pause, control
        self._used: dict[str, int] = {}  # request id -> when it expires anyway
        self._lock = threading.Lock()
        self._http: ThreadingHTTPServer | None = None

    def _admit(self, token: str, sealed: bytes) -> tuple[UUID, UUID, UUID | None, dict[str, Any]]:
        """(tenant, task, the waiting session, what a person asks for). Neither of the last two: the
        working screen is asked for."""
        now = time.time()
        claims = verify(self._link.signing, token, now=now)
        asked: dict[str, Any] = {}
        if sealed:
            plain = self._link.open(sealed, UUID(claims["tenant"]), token, "screen_control")
            asked = json.loads(plain)
        live = claims.get("act") == action_digest(_WATCH)
        if asked:
            if claims.get("act") != action_digest(asked) or "look" in asked:
                raise CredentialRejected("credential_binding")
        elif not live and claims.get("act") != action_digest(_LOOK):
            raise CredentialRejected("credential_binding")
        with self._lock:
            self._used = {k: exp for k, exp in self._used.items() if exp >= now}
            if claims["jti"] in self._used:
                raise CredentialRejected("credential_replayed")
            self._used[claims["jti"]] = claims["exp"]
        session = None if live or asked else UUID(claims["env"])
        return UUID(claims["tenant"]), UUID(claims["task"]), session, asked

    def answer(self, token: str, sealed: bytes = b"") -> tuple[int, bytes]:
        """(HTTP status, body). A body is always encrypted."""
        try:
            tenant, task, session, asked = self._admit(token, sealed)
        except (CredentialRejected, CredentialError, KeyError, ValueError):
            return 403, b""
        try:
            if "pause" in asked and self._pause is not None:
                self._pause(tenant, task, UUID(asked["by"]))
                picture = b"pausing"
            elif "action" in asked and self._control is not None:
                picture = self._control(tenant, task, asked["action"])
            elif asked:
                return 503, b""
            elif session is not None:
                picture = self._look(tenant, task, session)
            elif self._watch is not None:
                picture = self._watch(tenant, task)
            else:
                return 503, b""
            return 200, self._link.seal(picture, tenant, token)
        except ScreenUnavailable as refused:
            if asked and refused.code not in _STATUS:
                return _REFUSED, self._link.seal(refused.code.encode(), tenant, token)
            return _STATUS.get(refused.code, 503), b""
        except Exception:
            logger.warning("a screen could not be shown (details withheld)")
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
                    token, _, sealed = self.rfile.read(int(size)).partition(b"\n")
                    status, body = outer.answer(token.decode("latin-1"), sealed)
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
    environ: Mapping[str, str],
    look: Callable[[UUID, UUID, UUID], bytes],
    watch: Callable[[UUID, UUID], bytes] | None = None,
    pause: Callable[[UUID, UUID, UUID], None] | None = None,
    control: Callable[[UUID, UUID, dict[str, Any]], bytes] | None = None,
) -> ScreenServer | None:
    found = _configured(environ, LISTEN_VARIABLE)
    if found is None:
        return None
    host, _, port = found[1].rpartition(":")
    if not host or not port.isdecimal() or not 0 < int(port) < 65536:
        raise DatabaseConfigError(f"{LISTEN_VARIABLE} must be host:port")
    return ScreenServer(found[0], (host, int(port)), look, watch, pause, control)
