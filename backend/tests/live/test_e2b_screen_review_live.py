# ruff: noqa: E501, T201
"""S4-T17 against a REAL model and a REAL desktop: the model asks to click, the owner sees the screen and decides.

1. ``test_the_model_finds_the_link``: no machine. The model is shown a saved picture of Nexoro's synthetic page and must
   ask to click on its 'Next page' link, three times out of three. Run it first: it is what tells whether this model
   accepts tools and pictures together and answers in pixels.
2. ``test_the_owner_approves_a_real_click``: ONE machine, no retry. The real ``TaskRunner``, ``ModelGateway``,
   ``SandboxManager``, ``ToolExecutor``, ``E2BBackend``, screen listener and approval routes. The owner decides on the
   local approvals page (this test serves the API on port 8000; the web page runs apart, on port 3000).

SCOPE. The repositories are IN MEMORY and the sign-in is the test world's: not the hosted worker, API or PostgreSQL.
Evidence: a new folder ``nexoro-screen-live-<id>`` in the temp folder with the checks and the pictures.

    pytest tests/live/test_e2b_screen_review_live.py -k finds_the_link -s
    pytest tests/live/test_e2b_screen_review_live.py --run-e2b-live -k real_click -s
"""

import base64
import contextlib
import dataclasses
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from app.api.client.tasks import get_screen_client, get_task_service
from app.connectors.computer import TOOLS, ComputerProvider
from app.execution.runner import TaskRunner
from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_sandbox_backend,
)
from app.llm.contracts import (
    Image,
    ModelError,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ToolSpec,
    ToolUse,
    Turn,
)
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from app.sandbox.desktop import InMemoryDesktops
from app.sandbox.e2b_backend import E2BBackend, Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from app.sandbox.screen_view import ScreenClient, ScreenServer
from app.tasks.models import ApprovalStatus
from tests.browser_agent_world import ALIAS, HIDDEN, gateway_for
from tests.live.test_browser_agent_live import KEY_VARIABLE, MODEL, NIM_READY
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import Check, LedgeredBackend, provider_kill, provider_running
from tests.rbac_support import TENANT_A
from tests.test_browser_environment import Rig
from tests.test_connectors import MEMBER, OWNER, Clock

GOAL = (
    "You control a computer whose screen is 1024 pixels wide and 768 pixels high. It shows a web page. "
    "First take a screenshot. Then click once, in the middle of the link called 'Next page'; x and y are "
    "pixels from the top left corner. After the click take another screenshot, and reply with the "
    "identifier written in capital letters on the new page, and nothing else."
)
PICTURE = Path(__file__).with_name("synthetic_index.png")  # taken by the S7-T01 live run
LINK = (8, 256, 73, 277)  # 'Next page' on it, measured: x from, y from, x to, y to
TRIES = 3
MAX_CALLS = 10  # of the model in the whole run, whatever the loop does
MAX_ASKED = 2  # approvals: the second only if the screen changed before the first one was used
LAST_SECONDS = 150  # kept for what follows a decision; the machine ends at the gate's timeout
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=1), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
NO_MODEL = "needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1"


class Counted:
    """The provider behind a hard cap; keeps what the evidence may hold, and the requests in memory for the leak scan."""

    name = "counted"

    def __init__(self, inner: ModelProvider, cap: int) -> None:
        self.inner, self.cap = inner, cap
        self.requests: list[ModelRequest] = []
        self.turns: list[dict[str, Any]] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        if len(self.requests) >= self.cap:
            raise ModelError("call_cap_reached")
        self.requests.append(request)
        began = time.monotonic()
        reply = self.inner.complete(request)
        turn = {
            "seconds": round(time.monotonic() - began, 1),
            "tool_calls": [{"name": u.name, "input": u.input} for u in reply.tool_uses],
            "text": reply.text[:300],
            "input_tokens": reply.usage.input_tokens,
            "output_tokens": reply.usage.output_tokens,
        }
        self.turns.append(turn)
        print("MODEL:", json.dumps(turn))
        return reply


def nim(cap: int) -> Counted:
    key = SecretStr(os.environ[KEY_VARIABLE])
    return Counted(OpenAICompatibleProvider(key, options=request_options(os.environ)), cap)


def find_link(provider: ModelProvider, model: str) -> list[tuple[Any, Any]]:
    """Where the model asks to click when it is shown the saved picture, ``TRIES`` times."""
    data = base64.b64encode(PICTURE.read_bytes()).decode()
    look = ToolUse(id="looked001", name="computer_screenshot", input={})
    request = ModelRequest(
        model=model,
        system="You are a careful assistant that operates a computer with the given tools.",
        turns=(
            Turn(role="user", text=GOAL),
            Turn(role="assistant", tool_uses=(look,)),
            Turn(
                role="tool",
                tool_use_id=look.id,
                text=json.dumps({"width": 1024, "height": 768}),
                image=Image(data=data, width=1024, height=768),
            ),
        ),
        tools=tuple(
            ToolSpec(
                name=t.id.replace(".", "_"),
                description=t.description,
                input_schema=t.input_schema,
            )
            for t in TOOLS
        ),
        max_tokens=2048,
    )
    points = []
    for _ in range(TRIES):
        uses = provider.complete(request).tool_uses
        first = uses[0].input if uses and uses[0].name == "computer_click" else {}
        points.append((first.get("x"), first.get("y")))
    return points


def on_link(point: tuple[Any, Any]) -> bool:
    x, y = point
    return (
        isinstance(x, int)
        and isinstance(y, int)
        and LINK[0] <= x <= LINK[2]
        and LINK[1] <= y <= LINK[3]
    )


class Watched(LedgeredBackend):
    """One machine behind the ledger; remembers the last picture and every click that reached it."""

    def __init__(self, inner: Any, ledger: Ledger) -> None:
        super().__init__(inner, ledger, Plan(1), lambda name, detail: print("MACHINE:", name))
        self.clicks: list[dict[str, Any]] = []
        self.picture = b""
        self.started = time.monotonic()

    def provision(self, spec: Any) -> str:
        self.started = time.monotonic()
        return super().provision(spec)

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        result = super().execute(handle, credential, action)
        if action.get("tool") not in ("computer.screenshot", "browser.navigate"):
            self.clicks.append(dict(action))
        if "image" in result:
            self.picture = base64.b64decode(result["image"])
        return result

    def ping(self, handle: str) -> bool:
        answer: bool = self._inner.ping(handle)
        return answer


@contextlib.contextmanager
def serving(rig: Rig, seen: list[bytes], port: int) -> Iterator[str]:
    """The real approval routes on this computer, the worker's screen listener, and the link between them."""

    def look(tenant: UUID, task: UUID, session: UUID) -> bytes:
        png = rig.sandbox.view(tenant, task, session)
        seen.append(png)
        return png

    key, app = secrets.token_bytes(32), rig.env.w.app
    screens = ScreenServer(key, ("127.0.0.1", 0), look)
    client = ScreenClient(key, f"http://127.0.0.1:{screens.start()}")
    app.dependency_overrides[get_task_service] = lambda: rig.tasks
    app.dependency_overrides[get_screen_client] = lambda: client

    @app.middleware("http")
    async def no_replies(request: Request, call_next: Any) -> Any:
        """The page also asks for e-mail replies, which need a database this run does not have."""
        if request.method == "GET" and request.url.path.endswith("/replies"):
            allow = {"Access-Control-Allow-Origin": "http://localhost:3000"}
            return JSONResponse([], headers=allow)
        return await call_next(request)

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 15
        while not server.started:
            if not thread.is_alive() or time.monotonic() > until:
                pytest.fail(f"the local API could not start on port {port}")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)
        screens.stop()


def run_review(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    model: Counted,
    model_id: str,
    *,
    port: int = 8000,
    tell: Callable[[Rig, str], None] = lambda rig, url: None,
    sdk: Sdk | None = None,
    resolver: Resolver = resolve_ipv4,
    running: Callable[[LiveConfig, UUID], list[Any]] = provider_running,
    kill: Callable[[LiveConfig, Any], None] = provider_kill,
    verify: Callable[[LiveConfig], None] = verify_target,
    base_env: Mapping[str, str] | None = None,
    out_dir: Path | None = None,
) -> list[Check]:
    """``tell`` is called (on its own thread) when an approval waits; live, the owner answers in the browser."""
    if ledger.remaining() < 1:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover one sandbox")
    verify(gate)
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-screen-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("SCREEN EVIDENCE:", folder)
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
    machine = Watched(inner, ledger)
    seen: list[bytes] = []
    outcomes: list[str] = []
    waited: list[float] = []
    clicks_before: int | None = None
    left: list[Any] | None = None
    task: UUID | None = None
    with patch.object(Clock, "now", lambda self: datetime.now(UTC)):  # an approval really expires
        rig = Rig(
            machine, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
            limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
        )  # fmt: skip
        rig.sandbox._desktops = InMemoryDesktops()
        rig.executor._screen_review = rig.tasks._screen_review = True
        rig.runner = TaskRunner(
            rig.tasks, rig.executor, rig.sandbox, model=gateway_for(model, model_id=model_id),
            lease_seconds=60, heartbeat_seconds=10,
        )  # fmt: skip
        rig.scope = ["browser.navigate", "computer.screenshot", "computer.click"]
        step = {"model": {"model": ALIAS, "prompt": GOAL, "max_turns": 6, "max_tokens": 2048}}

        def pending() -> list[Any]:
            return rig.tasks.list_approvals(OWNER, task_id=task, status=ApprovalStatus.PENDING)

        broken: list[BaseException] = []

        def answering(url: str) -> None:
            try:
                tell(rig, url)
            except BaseException as failed:  # noqa: BLE001 - re-raised by the waiting loop
                broken.append(failed)

        with serving(rig, seen, port) as url:
            task = rig.task(
                [rig.call("browser.navigate", url=gate.target_url), step], max_attempts=1
            ).id
            try:
                # the worker is not the owner: nobody may approve what they asked for themselves
                outcomes.append(rig.runner.run_once(MEMBER, "w1").outcome)
                (folder / "1-asked.png").write_bytes(machine.picture)
                while outcomes[-1] == "awaiting_approval" and len(waited) < MAX_ASKED:
                    if clicks_before is None:
                        clicks_before = len(machine.clicks)
                    end = machine.started + gate.sandbox_timeout - LAST_SECONDS
                    print(
                        f"WAITING FOR YOU: approve or reject within {int(end - time.monotonic())} s:"
                    )
                    print(f"  http://localhost:3000/app/{TENANT_A}/approvals")
                    threading.Thread(target=answering, args=(url,), daemon=True).start()
                    began = time.monotonic()
                    while pending() and time.monotonic() < end and not broken:
                        time.sleep(0.2)
                    if broken:
                        raise broken[0]
                    waited.append(round(time.monotonic() - began, 1))
                    if pending():
                        break  # nobody decided in time: nothing runs
                    outcomes.append(rig.runner.run_once(MEMBER, "w1").outcome)
            finally:
                (folder / "2-after.png").write_bytes(machine.picture)
                try:
                    for handle in list(machine.handles):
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

    asked = rig.tasks.list_approvals(OWNER, task_id=task)
    used = [a for a in asked if a.status is ApprovalStatus.CONSUMED]
    outputs = rig.outputs(task)
    answer = str((outputs[-1] or {}).get("text", "")).strip()
    everything = rig.everything(task) + json.dumps(model.turns)
    everything += " ".join(r.model_dump_json() for r in model.requests)
    hidden = [gate.api_key.get_secret_value(), master.hex()]
    hidden += [environment_key(master, h).hex() for h in machine.handles]
    if os.environ.get(KEY_VARIABLE):
        hidden.append(os.environ[KEY_VARIABLE])
    approved = {k: v for k, v in used[0].payload.items() if k in ("x", "y")} if used else {}
    checks = [
        Check("the task paused for a person, then completed", outcomes[0] == "awaiting_approval" and outcomes[-1] == "completed", " ".join(outcomes)),
        Check("nothing was clicked before the approval", clicks_before == 0),
        Check(
            "the owner was shown exactly the screen the approval is for",
            bool(used and seen) and hashlib.sha256(seen[-1]).hexdigest() == used[0].payload["screen"]["sha256"],
            f"looks={len(seen)}",
        ),
        Check("one approval was used, once, decided by the owner", len(used) == 1 and used[0].decided_by == OWNER.user_id, " ".join(a.status.value for a in asked)),
        Check(
            "exactly the approved click reached the machine, once",
            machine.clicks == [{"tool": "computer.click", **approved}],
            json.dumps(machine.clicks),
        ),
        Check("the click opened the next page, and the model read it on the screen", answer == HIDDEN and HIDDEN not in GOAL),
        Check("one machine, destroyed, and none runs at the provider", len(machine.handles) == 1 and not inner.ping(machine.handles[0]) and left == []),
        Check("the model stayed under its call cap", 0 < len(model.requests) < model.cap, f"calls={len(model.requests)}"),
        Check("no key in results, audit, records or model input", all(s not in everything for s in hidden)),
    ]  # fmt: skip
    result = {
        "scope": "in-memory repositories; not the hosted worker, API or PostgreSQL",
        "template": gate.template,
        "model": model_id,
        "seconds_waited_for_the_owner": waited,
        "machine_seconds": round(time.monotonic() - machine.started, 1),
        "ledger_attempts": ledger.attempts(),
        "model_turns": model.turns,
        "approvals": [a.status.value for a in asked],
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


@pytest.mark.skipif(not NIM_READY, reason=NO_MODEL)
def test_the_model_finds_the_link() -> None:
    points = find_link(nim(TRIES), MODEL)
    for point in points:
        print(
            f"RESULT {'PASS' if on_link(point) else 'FAIL'} asked to click at {point}; the link is {LINK}"
        )
    assert all(on_link(p) for p in points)


@pytest.mark.e2b_live
@pytest.mark.skipif(not NIM_READY, reason=NO_MODEL)
@pytest.mark.skipif(SKIP is not None, reason=SKIP or "")
def test_the_owner_approves_a_real_click() -> None:
    assert GATE is not None
    checks = run_review(GATE, Ledger(), secrets.token_bytes(32), nim(MAX_CALLS), MODEL)
    assert [c.name for c in checks if not c.ok] == []
