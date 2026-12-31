# ruff: noqa: E501, T201
"""S7-T06, S7-T07, S7-T09 against a REAL desktop: the owner pauses an agent, uses its computer and gives it back.

One machine, no retry, no model: a scripted agent opens the synthetic page and waits. The person is real: the script
serves the built web app, the API and a sign-in for the made-up owner on this computer, and starts the machine only once
that owner has signed in. The real ``TaskRunner``, ``SandboxManager``, ``E2BBackend``, listener, client and API routes.

SCOPE. The repositories are IN MEMORY and the sign-in is the test world's: not the hosted worker, API or PostgreSQL.
Evidence: a new folder ``nexoro-takeover-live-<id>`` in the temp folder with the checks and the agent's two pictures.

    pytest tests/live/test_e2b_takeover_live.py --run-e2b-live -s
"""

import base64
import contextlib
import dataclasses
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import uvicorn

from app.api.client.memory import get_memory_repository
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
from app.memory.repository import InMemoryRepository as InMemoryMemory
from app.sandbox.desktop import InMemoryDesktops
from app.sandbox.e2b_backend import E2BBackend, Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from app.sandbox.screen_view import ScreenClient, ScreenServer, ScreenUnavailable
from app.tasks.models import EventType
from tests.browser_agent_world import ALIAS, call, gateway_for, response
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import Check, LedgeredBackend, provider_kill, provider_running
from tests.rbac_support import TENANT_A
from tests.test_browser_environment import Rig
from tests.test_connectors import OWNER, Clock

FRONTEND = Path(__file__).resolve().parents[3] / "frontend"
WEB, API_PORT, SIGN_IN_PORT = "http://localhost:3000", 8000, 8001  # as the web app was built
SIGN_IN_SECONDS = 900  # no machine runs meanwhile
ACTIONS = ("click", "type", "key", "scroll")
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=1), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]


class Machine(LedgeredBackend):
    """One machine behind the ledger; notes what was really done on it. A typed text is kept in memory only."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.did: list[str] = []
        self.typed: list[str] = []
        self.steps: list[tuple[str, float]] = []  # each call to the machine and its seconds

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        kind = str(action.get("tool")).removeprefix("computer.")
        if kind in ACTIONS:
            self.did.append(kind)
            self.typed += [action["text"]] if kind == "type" else []
            print("ARRIVED ON THE MACHINE:", kind)
        began = time.monotonic()
        try:
            return super().execute(handle, credential, action)
        finally:
            self.steps.append((kind, round(time.monotonic() - began, 2)))


class Screens(ScreenClient):
    """The real client; also notes how long each action of the person took, picture included."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.seconds: list[float] = []
        self.refused: list[str] = []

    def act(self, **kw: Any) -> bytes:
        began = time.monotonic()
        try:
            return super().act(**kw)
        except ScreenUnavailable as refused:
            self.refused.append(refused.code)
            print("REFUSED:", refused.code)
            raise
        finally:
            self.seconds.append(round(time.monotonic() - began, 2))


class Agent:
    """Stands where the model would: looks, works until a person pauses it, then looks again and is done."""

    name = "scripted"

    def __init__(self, wait: Callable[[], None]) -> None:
        self.wait, self.seen = wait, list[bytes]()

    def complete(self, request: ModelRequest) -> ModelResponse:
        image = request.turns[-1].image
        if image is None:
            return call("computer_screenshot", {}, f"look{len(self.seen)}")
        self.seen.append(base64.b64decode(image.data))
        if len(self.seen) == 1:
            print("THE AGENT IS WORKING: you can press Pause now")
            self.wait()
        return response(text="done")


def owner_token() -> str:
    """Random, and shaped so the web app can read when it ends. Only this run's API accepts it."""
    end = json.dumps({"exp": int(time.time()) + 7200}).encode()
    return f"{secrets.token_hex(16)}.{base64.urlsafe_b64encode(end).decode().rstrip('=')}.x"


@contextlib.contextmanager
def web_app(token: str) -> Iterator[Callable[[], None]]:
    """The built web app and its development sign-in, on this computer only. Yields: wait until the owner signed in."""
    signed_in = threading.Event()

    class SignIn(BaseHTTPRequestHandler):
        def _answer(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", WEB)
            self.send_header("Access-Control-Allow-Headers", "content-type")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._answer(b"")

        def do_POST(self) -> None:  # noqa: N802
            self._answer(json.dumps({"access_token": token}).encode())
            signed_in.set()

        def log_message(self, *args: Any) -> None:
            return None

    def wait() -> None:
        print(f"OPEN {WEB}/login AND PRESS 'Continue as demo user' (the machine starts after that)")
        if not signed_in.wait(SIGN_IN_SECONDS):
            pytest.fail("nobody signed in: no machine was started")

    issuer = ThreadingHTTPServer(("127.0.0.1", SIGN_IN_PORT), SignIn)
    threading.Thread(target=issuer.serve_forever, daemon=True).start()
    program = str(FRONTEND / "node_modules/next/dist/bin/next")
    web = subprocess.Popen(  # noqa: S603
        ["node", program, "start", str(FRONTEND), "-p", "3000", "-H", "127.0.0.1"],  # noqa: S607
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("NEXORO_")},  # it needs no key
    )  # fmt: skip
    try:
        listening(3000)
        yield wait
    finally:
        web.kill()
        web.wait(10)
        issuer.shutdown()
        issuer.server_close()


def listening(port: int) -> None:
    for _ in range(120):
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
            return
        time.sleep(0.25)
    pytest.fail(f"nothing answers on port {port}: no machine was started")


def free(port: int) -> None:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 0.5):
        pytest.fail(f"port {port} is in use, close that program first: no machine was started")


def run_takeover(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    *,
    serve: Callable[[str], contextlib.AbstractContextManager[Callable[[], None]]] = web_app,
    ports: tuple[int, ...] = (API_PORT, SIGN_IN_PORT, 3000),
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
    for port in ports:
        free(port)
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-takeover-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("TAKEOVER EVIDENCE:", folder)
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
    with patch.object(Clock, "now", lambda self: datetime.now(UTC)):  # a person needs real time
        return _with_a_person(gate, ledger, master, machine, folder, serve, ports[0], running, kill)


def _with_a_person(
    gate: LiveConfig, ledger: Ledger, master: bytes, machine: Machine, folder: Path,
    serve: Any, api_port: int, running: Any, kill: Any,
) -> list[Check]:  # fmt: skip
    rig = Rig(
        machine, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
        limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
    )  # fmt: skip
    rig.sandbox._desktops = InMemoryDesktops()
    rig.scope = ["browser.navigate", "computer.screenshot"]
    page = rig.call("browser.navigate", url=gate.target_url)
    look = {"model": {"model": ALIAS, "prompt": "Look.", "max_turns": 6, "max_tokens": 64}}
    task: UUID = rig.task([page, look], max_attempts=1).id
    end = [time.monotonic() + 3600]  # set once the machine is asked for

    def until_paused() -> None:
        while time.monotonic() < end[0]:
            context = rig.sandbox.registry.of_task(TENANT_A, task)
            if context is None or context.pausing is not None:
                return
            time.sleep(0.2)

    agent = Agent(until_paused)
    rig.runner = TaskRunner(
        rig.tasks, rig.executor, rig.sandbox, model=gateway_for(agent),
        lease_seconds=60, heartbeat_seconds=10,
    )  # fmt: skip
    link, box = secrets.token_bytes(32), rig.sandbox
    listener = ScreenServer(link, ("127.0.0.1", 0), box.view, box.watch, box.ask_pause, box.control)
    screens = Screens(link, f"http://127.0.0.1:{listener.start()}")
    app, memory = rig.env.w.app, InMemoryMemory(rig.env.clock.now)
    app.dependency_overrides[get_task_service] = lambda: rig.tasks
    app.dependency_overrides[get_screen_client] = lambda: screens
    app.dependency_overrides[get_memory_repository] = lambda: memory
    app.state.tier_aliases = dict.fromkeys(("standard", "premium", "economy", "fast", "strong"), "standard")  # fmt: skip
    token = owner_token()
    rig.env.w.verifier.register(token, OWNER.user_id)
    api = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=api_port, log_level="warning", lifespan="off")
    )
    threading.Thread(target=api.run, daemon=True).start()

    def ask(what: str, user: str, body: Any = None) -> int:
        status: int = rig.env.send(
            "POST", TENANT_A, f"/tasks/{task}/{what}", user, body
        ).status_code
        return status

    outcomes: list[str] = []
    others: dict[str, int] = {}
    left: list[Any] | None = None
    began = time.monotonic()
    try:
        listening(api_port)
        with serve(token) as signed_in:
            signed_in()
            began = time.monotonic()
            end[0] = began + gate.sandbox_timeout - 60
            outcomes.append(rig.runner.run_once(OWNER, "w1").outcome)
            while outcomes[-1] == "paused" and time.monotonic() < end[0]:
                if rig.tasks.get(OWNER, task).status.value != "paused":
                    outcomes.append(rig.runner.run_once(OWNER, "w1").outcome)
                elif not others and rig.tasks.controller(OWNER, task) is not None:
                    for user in ("member_a", "viewer_a", "outsider"):
                        others[f"{user} takes control"] = ask("control", user)
                        others[f"{user} clicks"] = ask("control/action", user, {"do": "click", "x": 1, "y": 1})  # fmt: skip
                time.sleep(0.2)
            time.sleep(2)  # the page shows the end before the web app goes away
    finally:
        api.should_exit = True
        listener.stop()
        try:
            if machine.live():  # given back too late, or never
                for handle in machine.handles:
                    with contextlib.suppress(Exception):
                        machine.destroy(handle)
            for found in running(gate, task):  # also one whose handle never reached us
                kill(gate, found)
            left = list(running(gate, task))
        finally:
            print(
                "CLEANUP:",
                "not confirmed; the provider ends the machine at its timeout"
                if left is None
                else f"{len(left)} machine(s) still running",
            )

    for name, picture in zip(("1-before.png", "2-after.png"), agent.seen, strict=False):
        (folder / name).write_bytes(picture)
    events = rig.tasks.events(OWNER, task)
    human = [e for e in events if e.type.value.startswith("control.")]
    recorded = [str(e.data["do"]) for e in human if e.type is EventType.CONTROL_ACTION]
    in_order = iter(recorded)
    everything = rig.everything(task) + "".join(e.model_dump_json() for e in events)
    hidden = [gate.api_key.get_secret_value(), master.hex(), link.hex(), token]
    hidden += [environment_key(master, h).hex() for h in machine.handles]
    kinds = [e.type for e in events]
    checks = [
        Check("the agent was paused, given back and finished", outcomes == ["paused", "completed"], str(outcomes)),
        Check("a click, a text, a key and a scroll of the owner arrived on the machine", set(machine.did) == set(ACTIONS), str(machine.did)),
        Check("the agent found the screen changed by the owner", len(agent.seen) == 2 and agent.seen[0] != agent.seen[1]),
        Check("every action of the owner was answered with a picture, or needed a text field first", set(screens.refused) <= {"no_text_field", "password_field_refused"}, str(screens.refused)),
        Check("nobody else could take control or click", len(others) == 6 and set(others.values()) <= {403, 404}, json.dumps(others)),
        Check(
            "the history has the pause, the control, every action and the hand-back, all by the owner",
            all(kinds.count(k) >= 1 for k in (EventType.PAUSED, EventType.CONTROL_TAKEN, EventType.CONTROL_RETURNED, EventType.RESUMED))
            and bool(machine.did) and all(did in in_order for did in machine.did)
            and all(e.actor_id == OWNER.user_id for e in human),
            str(recorded),
        ),
        Check("the typed text is in no result, audit or history", bool(machine.typed) and all(json.dumps(t)[1:-1] not in everything for t in machine.typed)),
        Check("one machine for both halves, destroyed, and none runs at the provider", len(machine.handles) == 1 and not machine._inner.ping(machine.handles[0]) and left == []),
        Check("no key in results, audit or history", all(s not in everything for s in hidden)),
    ]  # fmt: skip
    result = {
        "scope": "in-memory repositories; not the hosted worker, API or PostgreSQL",
        "template": gate.template,
        "seconds_per_action": screens.seconds,
        "seconds_per_machine_call": machine.steps,
        "refused": screens.refused,
        "run_seconds": round(time.monotonic() - began, 1),
        "ledger_attempts": ledger.attempts(),
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("SECONDS PER ACTION:", screens.seconds)
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


def test_the_owner_takes_over_a_real_desktop_and_gives_it_back() -> None:
    assert GATE is not None
    checks = run_takeover(GATE, Ledger(), secrets.token_bytes(32))
    assert [c.name for c in checks if not c.ok] == []
