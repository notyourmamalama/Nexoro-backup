# ruff: noqa: E501
"""TEST-ONLY scripted browser: a ``BrowserEngine`` over a dictionary of synthetic pages, and a backend
that wraps the REAL ``BrowserDriver`` around it, playing the environment side of the M1/M2 seam.

The engine is deliberately as honest as a real one would have to be: every request, redirect and
download goes through the ``RequestGate`` it is handed, and it keeps a log (``sent``) of what it
actually let through, so a test can prove that a refused request was never made. Nothing here
isolates anything: ``isolation`` is a parameter a test claims."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.sandbox.browser_driver import (
    BrowserDriver,
    Element,
    NavigationBlocked,
    RawPage,
    RequestGate,
)
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import CredentialRejected, environment_key
from app.sandbox.models import SandboxSpec


@dataclass
class El:
    name: str
    role: str = "link"
    input_type: str = ""
    method: str = "GET"
    target: str | None = None  # what activating it requests


@dataclass
class Spec:
    title: str = "page"
    text: str = ""
    elements: list[El] = field(default_factory=list)
    subrequests: list[tuple[str, str]] = field(default_factory=list)
    redirect: str | None = None
    download: bool = False


class FakeBrowserEngine:
    def __init__(self, site: dict[str, Spec]) -> None:
        self.site = site
        self.sent: list[tuple[str, str]] = []  # (method, url) that really went out
        self.typed: dict[str, str] = {}
        self.closed = False
        self._now: str | None = None
        self._history: list[str] = []
        self.misbehave_final: str | None = None  # an engine bug: report ending somewhere else

    def _page(self, url: str) -> RawPage:
        spec = self.site.get(url, Spec(title="404", text="not found"))
        els = [
            Element(f"e{i}", e.role, e.name, e.input_type) for i, e in enumerate(spec.elements, 1)
        ]
        return RawPage(self.misbehave_final or url, spec.title, spec.text, els)

    def _load(self, url: str, gate: RequestGate) -> bool:
        """Follow redirects and sub-requests through the gate; False when a download was refused."""
        hops = 0
        while True:
            if not gate.request("GET", url):
                raise NavigationBlocked("destination_not_allowed")
            self.sent.append(("GET", url))
            spec = self.site.get(url, Spec())
            if spec.redirect is None:
                break
            hops += 1
            if hops > 5 or not gate.redirect(spec.redirect):
                raise NavigationBlocked("destination_not_allowed")
            url = spec.redirect
        if spec.download:
            gate.download(url)
            return False
        for method, sub in spec.subrequests:
            if gate.request(method, sub):
                self.sent.append((method, sub))
        if self._now is not None:
            self._history.append(self._now)
        self._now = url
        return True

    def navigate(self, url: str, gate: RequestGate) -> RawPage:
        self._load(url, gate)
        assert self._now is not None
        return self._page(self._now)

    def snapshot(self) -> RawPage:
        assert self._now is not None
        return self._page(self._now)

    def click(self, ref: str, gate: RequestGate) -> RawPage:
        assert self._now is not None
        el = self.site[self._now].elements[int(ref[1:]) - 1]
        if el.target is not None:
            if el.method.upper() != "GET" or el.input_type == "submit":
                if gate.request(el.method, el.target):
                    self.sent.append((el.method, el.target))  # only if the gate allowed it
            else:
                self._load(el.target, gate)
        return self._page(self._now)

    def type_text(self, ref: str, text: str, gate: RequestGate) -> RawPage:
        assert self._now is not None
        self.typed[ref] = text
        return self._page(self._now)

    def back(self, gate: RequestGate) -> RawPage:
        if self._history:
            self._now = self._history.pop()
        assert self._now is not None
        return self._page(self._now)

    def close(self) -> None:
        self.closed = True


class FakeBrowserBackend:
    """The environment side: one real driver per provisioned environment."""

    name = "scripted_browser"
    profile: Literal["production", "local", "test"] = "test"

    def __init__(
        self,
        master: bytes,
        site: dict[str, Spec],
        isolation: str = "microvm",
        wall: Callable[[], float] = time.time,
        before: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.isolation, self._master, self._site, self._wall, self._before = (
            isolation, master, site, wall, before,
        )  # fmt: skip
        self._lock = threading.Lock()
        self.drivers: dict[str, BrowserDriver] = {}
        self.engines: dict[str, FakeBrowserEngine] = {}
        self.provisioned = 0
        self.destroyed = 0
        self.executed: list[dict[str, Any]] = []
        self.credentials: list[str] = []

    def provision(self, spec: SandboxSpec) -> str:
        policy = EgressPolicy(spec.egress_allow)
        if policy.digest != spec.egress_digest and (spec.egress_allow or spec.egress_digest):
            raise RuntimeError("egress policy digest mismatch")  # the environment refuses to start
        handle = f"env{self.provisioned}-{spec.task_id.hex[:8]}"
        engine = FakeBrowserEngine(self._site)
        driver = BrowserDriver(
            key=environment_key(self._master, handle), handle=handle, tenant=spec.tenant_id,
            agent=spec.agent_id, task=spec.task_id, attempt=spec.attempt, policy=policy,
            engine=engine, wall=self._wall,
        )  # fmt: skip
        with self._lock:
            self.drivers[handle], self.engines[handle] = driver, engine
            self.provisioned += 1
        return handle

    def destroy(self, handle: str) -> None:
        with self._lock:
            driver = self.drivers.pop(handle, None)
        if driver is not None:
            driver.revoke()
            self.destroyed += 1

    def live(self) -> int:
        with self._lock:
            return len(self.drivers)

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        self.credentials.append(credential)
        with self._lock:
            driver = self.drivers.get(handle)
        if driver is None:
            raise CredentialRejected("environment_unknown")
        if self._before is not None:
            self._before(action)
        self.executed.append(action)
        return driver.handle(credential, action)
