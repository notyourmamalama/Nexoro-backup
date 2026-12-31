# ruff: noqa: E501 - prose docstrings
"""The in-environment browser driver contract (Stage 3 M2, S3).

This is the code that will run INSIDE the isolated environment, in front of a real browser engine.
Everything that decides is here and testable offline; the engine (Chromium through Playwright) is a
narrow ``BrowserEngine`` Protocol, supplied later. What this module enforces, for every action:

- the credential: signature, expiry, one use (replay), and every binding (tenant, agent, task, attempt,
  environment, the exact action, the egress policy digest). A revoked or destroyed environment accepts
  nothing. The key it holds is derived for THIS environment only, so it cannot be used for another;
- the action: only the five browser tools, strict fields, references issued by the previous
  observation, never a password or file field, no script, no download, no upload;
- the network: ``RequestGate`` sits between the engine and the world for EVERY request, redirect and
  download: GET and HEAD only, HTTPS to a host in the policy only. The engine must ask it before it
  sends anything; a request it refuses is reported (host and reason, never the URL);
- the result: bounded text. The page's own content is returned as data; nothing here executes it.

This is a contract and a reference implementation of the decisions, tested against a scripted engine.
It is not evidence that a real browser or network is contained: that needs the real engine and a real
egress boundary, proven live (SECURITY_PLAN §4.8). The module imports nothing outside the standard
library and the two sandbox modules it needs, so it can be shipped into an environment on its own."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from app.sandbox.egress import EgressPolicy, UrlRejected
from app.sandbox.environment import CredentialRejected, action_digest, verify

MAX_TEXT = 12_000
MAX_TITLE = 200
MAX_REFS = 100
MAX_NAME = 120
MAX_BLOCKED = 20
MAX_TYPED = 1000
MAX_SEEN = 10_000  # remembered credential ids per environment: far above what one attempt can use
ALLOWED_METHODS = frozenset({"GET", "HEAD"})
FIELDS = {
    "browser.navigate": {"url"},
    "browser.snapshot": set(),
    "browser.click": {"ref"},
    "browser.type": {"ref", "text"},
    "browser.back": set(),
}
SCREENSHOT = "computer.screenshot"  # only where the environment has a screen
CLICK, TYPE = "computer.click", "computer.type"  # the same; a person approved each one
# only for a person who has taken control (S7-T06): no agent has such a tool
KEY, SCROLL = "computer.key", "computer.scroll"
KEYS = ("Enter", "Tab", "Backspace")
DIRECTIONS = {"up": -400, "down": 400}  # pixels, one step


class DriverRefusal(Exception):  # noqa: N818 - a policy outcome, not a fault
    """The action is refused. ``code`` is fixed; nothing the page or the model said is echoed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NavigationBlocked(DriverRefusal):  # noqa: N818
    """The engine could not complete a navigation because the gate refused a hop."""


@dataclass(frozen=True)
class Element:
    ref: str
    role: str
    name: str
    input_type: str = ""  # "password", "file", "text"...: set by the engine for form controls


@dataclass
class RawPage:
    url: str
    title: str
    text: str
    elements: list[Element] = field(default_factory=list)


class RequestGate:
    """What the engine asks before it sends ANY request, follows ANY redirect, or saves ANY download."""

    def __init__(self, policy: EgressPolicy) -> None:
        self._policy = policy
        self._blocked: dict[tuple[str, str], None] = {}

    def _note(self, url: str, reason: str) -> None:
        try:
            host = (urlsplit(url).hostname or "unparseable")[:100]
        except ValueError:
            host = "unparseable"
        self._blocked.setdefault((host, reason), None)

    def request(self, method: str, url: str) -> bool:
        if method.upper() not in ALLOWED_METHODS:
            self._note(url, "method_not_allowed")
            return False
        try:
            self._policy.check_url(url)
        except UrlRejected as refused:
            self._note(url, refused.code)
            return False
        return True

    def redirect(self, url: str) -> bool:
        return self.request("GET", url)

    def download(self, url: str) -> None:
        """A download is never accepted; the engine must discard it and call this."""
        self._note(url, "download_refused")

    def report(self) -> list[dict[str, str]]:
        return [{"host": h, "reason": r} for h, r in list(self._blocked)[:MAX_BLOCKED]]


class BrowserEngine(Protocol):
    """The real browser, narrowed. Every method that can touch the network takes the gate."""

    def navigate(self, url: str, gate: RequestGate) -> RawPage: ...

    def snapshot(self) -> RawPage: ...

    def click(self, ref: str, gate: RequestGate) -> RawPage: ...

    def type_text(self, ref: str, text: str, gate: RequestGate) -> RawPage: ...

    def back(self, gate: RequestGate) -> RawPage: ...

    def click_at(self, x: int, y: int, gate: RequestGate) -> None: ...

    def insert_text(self, text: str, gate: RequestGate) -> None: ...

    def press(self, key: str, gate: RequestGate) -> None: ...

    def scroll(self, pixels: int, gate: RequestGate) -> None: ...

    def close(self) -> None: ...


def plain_text(text: object) -> bool:
    """Text a person can read exactly as it will be typed: no control, invisible or direction-changing
    character (a Tab would move to another field)."""
    return (
        isinstance(text, str)
        and 0 < len(text) <= MAX_TYPED
        and text.replace("\n", "").isprintable()
    )


class BrowserDriver:
    def __init__(
        self,
        *,
        key: bytes,
        handle: str,
        tenant: UUID,
        agent: UUID,
        task: UUID,
        attempt: int,
        policy: EgressPolicy,
        engine: BrowserEngine,
        wall: Callable[[], float] = time.time,
        screen: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._screen, self._frame = screen, 0
        self._size: tuple[int, int] | None = None  # of the last picture taken
        self._key, self._handle, self._policy, self._engine, self._wall = (
            key,
            handle,
            policy,
            engine,
            wall,
        )
        self._bound = {
            "tenant": str(tenant), "agent": str(agent), "task": str(task), "attempt": attempt,
            "env": handle, "pol": policy.digest,
        }  # fmt: skip
        self._lock = threading.Lock()
        self._seen: set[str] = set()
        self._refs: dict[str, Element] = {}
        self._revoked = False

    def __repr__(self) -> str:  # no key, no handle
        return "<BrowserDriver>"

    def revoke(self) -> None:
        """Called when the environment is destroyed or its claim is gone: nothing is accepted after."""
        with self._lock:
            self._revoked = True
            self._refs.clear()
        self._engine.close()

    # ------------------------------------------------------------------ the one entry point

    def handle(self, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._admit(credential, action)
            return self._perform(action)

    def _admit(self, credential: str, action: dict[str, Any]) -> None:
        if self._revoked:
            raise CredentialRejected("environment_revoked")
        claims = verify(self._key, credential, now=self._wall())
        expected = {**self._bound, "act": action_digest(action)}
        if any(claims.get(k) != v for k, v in expected.items()):
            raise CredentialRejected(
                "credential_binding"
            )  # another tenant, agent, task, env, action...
        jti = claims.get("jti")
        if not isinstance(jti, str) or jti in self._seen or len(self._seen) >= MAX_SEEN:
            raise CredentialRejected("credential_replayed")
        self._seen.add(jti)

    # ------------------------------------------------------------------ the five actions

    def _perform(self, action: dict[str, Any]) -> dict[str, Any]:
        tool = action.get("tool")
        if self._screen is not None and action == {"tool": SCREENSHOT}:
            return self._photograph(self._screen)
        if self._screen is not None and tool in (CLICK, TYPE, KEY, SCROLL):
            return self._use_desktop(action)
        allowed = FIELDS.get(tool) if isinstance(tool, str) else None
        if allowed is None or set(action) - {"tool"} != allowed:
            raise DriverRefusal("action_refused")  # unknown tool, missing or extra field
        gate = RequestGate(self._policy)
        if tool == "browser.navigate":
            try:
                url = self._policy.check_url(action["url"])
            except UrlRejected as refused:
                raise DriverRefusal(refused.code) from None
            page = self._engine.navigate(url, gate)
        elif tool == "browser.snapshot":
            page = self._engine.snapshot()
        elif tool == "browser.back":
            page = self._engine.back(gate)
        else:
            element = self._element(action["ref"])
            if tool == "browser.click":
                page = self._engine.click(element.ref, gate)
            else:
                text = action["text"]
                if not isinstance(text, str) or len(text) > MAX_TYPED:
                    raise DriverRefusal("action_refused")
                page = self._engine.type_text(element.ref, text, gate)
        return self._observe(page, gate)

    def _photograph(self, screen: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """The whole screen, only while the page on it is one the policy allows (or none is open yet)."""
        url = self._engine.snapshot().url
        if url != "about:blank":
            try:
                self._policy.check_url(url)
            except UrlRejected:
                raise DriverRefusal("redirect_outside_policy") from None
        self._frame += 1
        picture = screen()
        self._size = (picture["width"], picture["height"])
        return {"frame": self._frame, **picture}

    def _use_desktop(self, action: dict[str, Any]) -> dict[str, Any]:
        """One click, text, key or scroll step, inside the web page only. The network rules are those of
        every action: nothing but reading, so a form that changes anything is never sent."""
        if self._size is None:
            raise DriverRefusal("screenshot_required")
        gate = RequestGate(self._policy)
        self._refs.clear()  # the page may be another one afterwards
        if action["tool"] == TYPE:
            if set(action) != {"tool", "text"} or not plain_text(action["text"]):
                raise DriverRefusal("action_refused")
            self._engine.insert_text(action["text"], gate)
            return {"frame": self._frame, "typed": len(action["text"])}
        if action["tool"] == KEY:
            if set(action) != {"tool", "key"} or action["key"] not in KEYS:
                raise DriverRefusal("action_refused")
            self._engine.press(action["key"], gate)
            return {"frame": self._frame, "pressed": action["key"]}
        if action["tool"] == SCROLL:
            if set(action) != {"tool", "direction"} or action["direction"] not in ("up", "down"):
                raise DriverRefusal("action_refused")
            self._engine.scroll(DIRECTIONS[action["direction"]], gate)
            return {"frame": self._frame, "scrolled": action["direction"]}
        x, y = action.get("x"), action.get("y")
        if set(action) != {"tool", "x", "y"} or type(x) is not int or type(y) is not int:
            raise DriverRefusal("action_refused")
        if not (0 <= x < self._size[0] and 0 <= y < self._size[1]):
            raise DriverRefusal("outside_screen")
        self._engine.click_at(x, y, gate)
        return {"frame": self._frame, "clicked": [x, y]}

    def _element(self, ref: object) -> Element:
        element = self._refs.get(ref) if isinstance(ref, str) else None
        if element is None:
            raise DriverRefusal("unknown_reference")  # never issued by the last observation
        if element.input_type == "password":
            raise DriverRefusal("password_field_refused")
        if element.input_type == "file":
            raise DriverRefusal("upload_refused")
        return element

    def _observe(self, page: RawPage, gate: RequestGate) -> dict[str, Any]:
        try:
            self._policy.check_url(page.url)  # where the engine ended up, whatever it was told
        except UrlRejected:
            self._refs.clear()
            raise DriverRefusal("redirect_outside_policy") from None
        self._refs = {e.ref: e for e in page.elements[:MAX_REFS]}
        refs = []
        for e in page.elements[:MAX_REFS]:
            entry = {"ref": e.ref, "role": e.role[:40], "name": e.name[:MAX_NAME]}
            if e.input_type:
                entry["type"] = e.input_type[:20]
            refs.append(entry)
        return {
            "url": page.url,
            "title": page.title[:MAX_TITLE],
            "text": page.text[:MAX_TEXT],
            "refs": refs,
            "blocked": gate.report(),
            "truncated": len(page.text) > MAX_TEXT or len(page.elements) > MAX_REFS,
        }
