# ruff: noqa: E501, T201
"""S7-T03 against a REAL desktop: people of the workspace watch an agent work, and another client cannot.

One machine, no retry, no model: a scripted agent opens two pages and pauses on each. The real ``TaskRunner``,
``SandboxManager``, ``E2BBackend``, screen listener, screen client and API route. A picture is asked for every 3 seconds,
as the page does, and twice a second while the agent opens the second page.

SCOPE. The repositories are IN MEMORY and the sign-in is the test world's: not the hosted worker, API or PostgreSQL.
Evidence: a new folder ``nexoro-watch-live-<id>`` in the temp folder with the checks and one picture of each page.

    pytest tests/live/test_e2b_live_screen_live.py --run-e2b-live -s
"""

import base64
import contextlib
import dataclasses
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.api.client.tasks import get_screen_client, get_task_service
from app.connectors.computer import ComputerProvider
from app.execution.runner import TaskRunner
from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_sandbox_backend,
)
from app.llm.contracts import ModelRequest, ModelResponse
from app.sandbox.desktop import InMemoryDesktops
from app.sandbox.driver_runtime.config import SCREEN_HEIGHT, SCREEN_WIDTH
from app.sandbox.e2b_backend import E2BBackend, Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import MARKER, Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from app.sandbox.screen_view import ScreenClient, ScreenServer, ScreenUnavailable
from tests.browser_agent_world import ALIAS, HIDDEN, gateway_for, response
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import Check, LedgeredBackend, provider_kill, provider_running
from tests.rbac_support import TENANT_A, TENANT_C
from tests.test_browser_environment import Rig
from tests.test_connectors import OWNER

EVERY = 3.0  # seconds between two pictures, as on the page
PICTURES = 4  # of each page
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=1), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]


class Machine(LedgeredBackend):
    """One machine behind the ledger; counts the pictures that were really taken on it."""

    pictures = 0

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        result = super().execute(handle, credential, action)
        self.pictures += action.get("tool") == "computer.screenshot"
        return result


class Watchers:
    """Stands where the model would, between two moves of the agent, and asks for its screen through the API."""

    name = "watchers"

    def __init__(self) -> None:
        self.rig: Any = None
        self.machine: Any = None
        self.screens: Any = None
        self.task: UUID | None = None
        self.pages: list[list[bytes]] = []  # what the owner saw of each page
        self.seconds: list[float] = []  # how long each new picture took
        self.fresh: list[bool] = []  # each of them was really taken on the machine
        self.shared = False
        self.refused: dict[str, Any] = {}
        self.meanwhile: list[int] = []  # answers while the agent opened the second page
        self.failed: list[BaseException] = []  # the runner swallows an error of a model
        self._moved, self._polling = threading.Event(), threading.Thread(target=self._poll)

    def ask(self, user: str | None, tenant: UUID = TENANT_A) -> Any:
        return self.rig.env.send("GET", tenant, f"/tasks/{self.task}/screen", user)

    def complete(self, request: ModelRequest) -> ModelResponse:
        try:
            if self._polling.ident is not None:
                self._moved.set()
                self._polling.join(60)
            self._watch()
            if len(self.pages) == 1:
                self._strangers()
                self._polling.start()
        except BaseException as failed:  # noqa: BLE001 - raised again after the clean-up
            self.failed.append(failed)
        return response(text="done")

    def _watch(self) -> None:
        seen: list[bytes] = []
        for _ in range(PICTURES):
            time.sleep(EVERY)  # also lets the picture before it be forgotten
            before, began = self.machine.pictures, time.monotonic()
            reply = self.ask("owner_a")
            assert reply.status_code == 200, reply.text
            self.seconds.append(round(time.monotonic() - began, 2))
            self.fresh.append(self.machine.pictures == before + 1)
            seen.append(reply.content)
        self.pages.append(seen)

    def _strangers(self) -> None:
        time.sleep(EVERY)
        before = self.machine.pictures
        self.refused = {
            "another client, this workspace": self.ask("outsider").status_code,
            "another client, their own workspace": self.ask("outsider", TENANT_C).status_code,
            "someone who may only read": self.ask("viewer_a").status_code,
            "nobody signed in": self.ask(None).status_code,
        }
        try:  # even a correctly signed question of another workspace, straight to the worker
            self.screens.live(tenant=TENANT_C, agent=self.rig.agent, task=self.task)
        except ScreenUnavailable as refused:
            self.refused["another workspace at the worker"] = refused.code
        self.refused["pictures taken"] = self.machine.pictures - before
        first, second = self.ask("owner_a"), self.ask("member_a")
        self.shared = (
            first.status_code == second.status_code == 200
            and first.content == second.content
            and self.machine.pictures == before + 1
        )

    def _poll(self) -> None:
        while not self._moved.is_set():
            self.meanwhile.append(self.ask("owner_a").status_code)
            self._moved.wait(0.5)

    def stop(self) -> None:
        self._moved.set()
        if self._polling.ident is not None:
            self._polling.join(60)


def run_watch(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    *,
    sdk: Sdk | None = None,
    resolver: Resolver = resolve_ipv4,
    running: Callable[[LiveConfig, UUID], list[Any]] = provider_running,
    kill: Callable[[LiveConfig, Any], None] = provider_kill,
    verify: Callable[[LiveConfig], None] = verify_target,
    base_env: Mapping[str, str] | None = None,
    out_dir: Path | None = None,
) -> list[Check]:
    if ledger.remaining() < 1:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover one sandbox")
    verify(gate)
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-watch-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("WATCH EVIDENCE:", folder)
    env = {
        **(os.environ if base_env is None else base_env),
        SANDBOX_BACKEND_VARIABLE: "e2b",
        SANDBOX_KEY_VARIABLE: master.hex(),
        "NEXORO_E2B_API_KEY": gate.api_key.get_secret_value(),
        "NEXORO_E2B_TEMPLATE": gate.template,
        PLATFORM_EGRESS_VARIABLE: gate.target_host,
    }
    inner, _ = build_sandbox_backend(env, sdk, resolver)
    assert isinstance(inner, E2BBackend)
    # the gate's cost bound counts on its own timeout, not on the 30 minutes a desktop has in production
    inner._settings = dataclasses.replace(inner._settings, desktop_timeout=gate.sandbox_timeout)
    machine = Machine(inner, ledger, Plan(1), lambda name, detail: print("MACHINE:", name))
    rig = Rig(
        machine, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
        limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
    )  # fmt: skip
    rig.sandbox._desktops = InMemoryDesktops()
    rig.scope = ["browser.navigate", "computer.screenshot"]
    watchers = Watchers()
    rig.runner = TaskRunner(
        rig.tasks, rig.executor, rig.sandbox, model=gateway_for(watchers),
        lease_seconds=60, heartbeat_seconds=10,
    )  # fmt: skip
    link = secrets.token_bytes(32)
    listener = ScreenServer(link, ("127.0.0.1", 0), rig.sandbox.view, rig.sandbox.watch)
    screens = ScreenClient(link, f"http://127.0.0.1:{listener.start()}")
    rig.env.w.app.dependency_overrides[get_task_service] = lambda: rig.tasks
    rig.env.w.app.dependency_overrides[get_screen_client] = lambda: screens

    pause = {"model": {"model": ALIAS, "prompt": "Wait.", "max_tokens": 64}}
    second = f"{gate.target_url.rstrip('/')}/second.html"
    pages = [rig.call("browser.navigate", url=url) for url in (gate.target_url, second)]
    task: UUID = rig.task([pages[0], pause, pages[1], pause], max_attempts=1).id
    watchers.rig, watchers.machine, watchers.screens, watchers.task = rig, machine, screens, task
    left: list[Any] | None = None
    began = time.monotonic()
    before_start = watchers.ask("owner_a").status_code
    try:
        report = rig.runner.run_once(OWNER, "w1")
        after_end = watchers.ask("owner_a").status_code
    finally:
        watchers.stop()
        listener.stop()
        try:
            if inner.live():  # the manager already destroys; this only catches a leak we know about
                for handle in machine.handles:
                    with contextlib.suppress(Exception):
                        machine.destroy(handle)
            for box in running(gate, task):  # also one whose handle never reached us
                kill(gate, box)
            left = list(running(gate, task))
        finally:
            print(
                "CLEANUP:",
                "not confirmed; the provider ends the machine at its timeout"
                if left is None
                else f"{len(left)} machine(s) still running",
            )
    if watchers.failed:
        raise watchers.failed[0]

    outputs = rig.outputs(task)
    texts = [str(((outputs[i] or {}).get("result") or {}).get("text")) for i in (0, 2)]
    seen = watchers.pages
    for name, pictures in zip(("1-first-page.png", "2-second-page.png"), seen, strict=False):
        (folder / name).write_bytes(pictures[-1])
    size = SCREEN_WIDTH.to_bytes(4, "big") + SCREEN_HEIGHT.to_bytes(4, "big")
    everything = rig.everything(task)
    hidden = [gate.api_key.get_secret_value(), master.hex(), link.hex()]
    hidden += [environment_key(master, h).hex() for h in machine.handles]
    refused = watchers.refused
    checks = [
        Check("the agent finished both pages while it was watched", report.outcome == "completed" and MARKER in texts[0] and HIDDEN in texts[1], f"{report.outcome}/{report.error_code or 'ok'}"),
        Check(
            "the owner saw a whole new screen every time",
            len(watchers.fresh) == 2 * PICTURES and all(watchers.fresh)
            and all(p[:8] == b"\x89PNG\r\n\x1a\n" and p[16:24] == size for page in seen for p in page),
            f"seconds={watchers.seconds}",
        ),
        Check("the picture followed the agent to the next page", len(seen) == 2 and not set(seen[0]) & set(seen[1])),
        Check("two people were served by one picture", watchers.shared),
        Check(
            "another client, a reader and a stranger were refused, and no picture was taken for them",
            refused.get("another client, this workspace") in (403, 404)
            and refused.get("another client, their own workspace") == 404
            and refused.get("someone who may only read") == 403
            and refused.get("nobody signed in") == 401
            and refused.get("another workspace at the worker") == "session_lost"
            and refused.get("pictures taken") == 0,
            json.dumps(refused),
        ),
        Check("watching while the agent acts gives a picture or 'too soon', never an error", bool(watchers.meanwhile) and set(watchers.meanwhile) <= {200, 429}, str(watchers.meanwhile)),
        Check("nothing to see before the start and after the end", (before_start, after_end) == (409, 409), f"{before_start} {after_end}"),
        Check("no picture in results, audit or records", all(base64.b64encode(p).decode()[:200] not in everything for page in seen for p in page)),
        Check("one machine, destroyed, and none runs at the provider", len(machine.handles) == 1 and not inner.ping(machine.handles[0]) and left == []),
        Check("no key in results, audit or records", all(s not in everything for s in hidden)),
    ]  # fmt: skip
    result = {
        "scope": "in-memory repositories; not the hosted worker, API or PostgreSQL",
        "template": gate.template,
        "seconds_per_picture": watchers.seconds,
        "answers_while_the_agent_acted": watchers.meanwhile,
        "run_seconds": round(time.monotonic() - began, 1),
        "ledger_attempts": ledger.attempts(),
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


def test_people_watch_a_real_desktop_and_another_client_cannot() -> None:
    assert GATE is not None
    checks = run_watch(GATE, Ledger(), secrets.token_bytes(32))
    assert [c.name for c in checks if not c.ok] == []
