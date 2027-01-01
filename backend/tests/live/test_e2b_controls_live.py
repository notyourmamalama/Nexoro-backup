# ruff: noqa: E501, T201
"""S7-T08 against REAL desktops: Stop, the emergency stop and the time limit each delete a working machine at once.

Three machines, one after the other, no retry, no model, no person. A scripted agent looks at its screen and works on:

1. Stop: the task is cancelled through the real API route while the agent still "thinks".
2. Emergency stop: staff stop the agent in the middle of a tool call. That call goes on asking the machine for pictures
   until the machine no longer answers.
3. Time limit: the 25 minutes are set to 90 seconds, for this case only; the agent "thinks" past it. Runs second.

The worker's own watcher thread does the deleting, at its real pace. "Gone" is read from the provider's own list.

SCOPE. The real ``TaskRunner``, ``Worker`` watcher, ``SandboxManager``, ``E2BBackend`` and API route. The repositories
are IN MEMORY and the staff stop is their stand-in (the real one: ``tests/test_pg_agent_stop.py``, ``test_pg_takeover.py``):
not the hosted worker, API or PostgreSQL. Evidence: a new folder ``nexoro-controls-live-<id>`` in the temp folder.

    pytest tests/live/test_e2b_controls_live.py --run-e2b-live -s
"""

import contextlib
import dataclasses
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from app.api.client.tasks import get_task_service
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
from app.sandbox.e2b_backend import E2BBackend, Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from app.worker import Worker
from tests.browser_agent_world import ALIAS, call, gateway_for, response
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import Check, LedgeredBackend, provider_kill, provider_running
from tests.rbac_support import TENANT_A
from tests.test_browser_environment import Rig
from tests.test_connectors import OWNER, Clock

MACHINES = 3
LIMIT_SECONDS = 90.0  # the time limit of the time-limit case
SOON = 10.0  # D2: a machine must be gone this fast
GIVE_UP = 40.0  # a machine still there by then fails its case
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=MACHINES), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]


class Machines(LedgeredBackend):
    """Each machine behind the ledger. ``during`` runs inside one tool call, before it reaches the machine."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.during: Callable[[], None] | None = None
        self.made = 0.0
        self.ready: list[float] = []  # seconds until each machine could be used
        self.pictures = 0

    def provision(self, spec: Any) -> str:
        began = time.monotonic()
        handle = super().provision(spec)
        self.made = time.monotonic()  # the session's time starts here, when the machine is ready
        self.ready.append(round(self.made - began, 1))
        return handle

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        if action.get("tool") == "computer.screenshot" and self.during is not None:
            during, self.during = self.during, None
            during()
        result = super().execute(handle, credential, action)
        self.pictures += "image" in result
        return result


class Agent:
    """Stands where the model would: looks, thinks (``think`` runs during that answer), looks again."""

    name = "scripted"

    def __init__(self) -> None:
        self.think: Callable[[], None] = lambda: None
        self.asked = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.asked += 1
        if self.asked == 2:
            self.think()
        return call("computer_screenshot", {}, f"look{self.asked}") if self.asked < 4 else response(text="done")  # fmt: skip


@contextlib.contextmanager
def watching(runner: TaskRunner) -> Iterator[None]:
    """The worker's own watcher thread, at its real pace, without the rest of the worker."""
    worker = Worker(cast(Any, None), 1.0, watch=runner.end_due)
    thread = threading.Thread(target=worker._watching, args=(runner.end_due,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        worker.stop()
        thread.join(30)


def run_controls(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    *,
    limit_seconds: float = LIMIT_SECONDS,
    sdk: Sdk | None = None,
    resolver: Resolver = resolve_ipv4,
    running: Callable[[LiveConfig, UUID], list[Any]] = provider_running,
    kill: Callable[[LiveConfig, Any], None] = provider_kill,
    verify: Callable[[LiveConfig], None] = verify_target,
    base_env: Mapping[str, str] | None = None,
    out_dir: Path | None = None,
) -> list[Check]:
    if ledger.remaining() < MACHINES:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover three sandboxes")
    verify(gate)
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-controls-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("CONTROLS EVIDENCE:", folder)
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
    machines = Machines(inner, ledger, Plan(MACHINES), lambda name, detail: print("MACHINE:", name))
    rig = Rig(
        machines, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
        limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
    )  # fmt: skip
    rig.sandbox._desktops = InMemoryDesktops()
    rig.scope = ["browser.navigate", "computer.screenshot"]
    rig.env.w.app.dependency_overrides[get_task_service] = lambda: rig.tasks
    agent = Agent()
    rig.runner = TaskRunner(
        rig.tasks, rig.executor, rig.sandbox, model=gateway_for(agent),
        lease_seconds=60, heartbeat_seconds=10,
    )  # fmt: skip
    look = {"model": {"model": ALIAS, "prompt": "Look.", "max_turns": 6, "max_tokens": 64}}
    tasks: list[UUID] = []
    done: list[dict[str, Any]] = []
    left: list[Any] | None = None

    def case(name: str, arrange: Callable[[UUID, dict[str, Any]], None]) -> None:
        print("CASE:", name)
        page = rig.call("browser.navigate", url=gate.target_url)
        task: UUID = rig.task([page, look], max_attempts=2).id  # a second start would be possible
        tasks.append(task)
        agent.asked, agent.think, machines.during, machines.pictures = 0, lambda: None, None, 0
        seen: dict[str, Any] = {"case": name, "there": None, "gone_after": None}
        arrange(task, seen)
        report = rig.runner.run_once(OWNER, "w1")
        stored = rig.tasks.get(OWNER, task)
        again = rig.runner.run_once(OWNER, "w1").outcome
        seen.update(
            outcome=report.outcome, status=stored.status.value, code=stored.error_code,
            started_again=again != "idle", pictures=machines.pictures, answers=agent.asked,
        )  # fmt: skip
        done.append(seen)
        print("  ", json.dumps(seen))

    def until_gone(task: UUID, seen: dict[str, Any], since: float) -> None:
        """Asks the provider's own list. ``since`` is the moment the machine should have gone."""
        while time.monotonic() < since + GIVE_UP:
            with contextlib.suppress(Exception):  # no answer is not "gone": ask again
                if not running(gate, task):
                    seen["gone_after"] = round(time.monotonic() - since, 1)
                    return
            time.sleep(0.5)

    def stop_button(task: UUID, seen: dict[str, Any]) -> None:
        def think() -> None:
            seen["there"] = len(running(gate, task))
            reply = rig.env.send("POST", TENANT_A, f"/tasks/{task}/cancel", "member_a")
            seen["reply"] = reply.status_code
            until_gone(task, seen, time.monotonic())

        agent.think = think

    def emergency(task: UUID, seen: dict[str, Any]) -> None:
        def in_the_call() -> None:
            seen["there"] = len(running(gate, task))
            context = rig.sandbox.registry.of_task(TENANT_A, task)
            assert context is not None
            repo: Any = rig.tasks._repo
            repo.stop_agent(TENANT_A, rig.agent)
            stopped = time.monotonic()
            # beside the call: the last answer of a deleted machine may take long
            watch = threading.Thread(target=until_gone, args=(task, seen, stopped))
            watch.start()
            seen["calls_after_the_stop"] = 0
            while time.monotonic() < stopped + GIVE_UP:
                try:
                    context.environment.look()
                    seen["calls_after_the_stop"] += 1
                except Exception as refused:  # noqa: BLE001 - the point of this case
                    seen["refused_after"] = round(time.monotonic() - stopped, 1)
                    seen["refused_with"] = getattr(refused, "code", type(refused).__name__)
                    break
            watch.join()

        machines.during = in_the_call

    def time_limit(task: UUID, seen: dict[str, Any]) -> None:
        def think() -> None:
            seen["there"] = len(running(gate, task))
            over = machines.made + limit_seconds
            time.sleep(max(0.0, over - 2 - time.monotonic()))
            seen["there_before_the_end"] = len(running(gate, task))
            time.sleep(max(0.0, over - time.monotonic()))
            until_gone(task, seen, over)

        agent.think = think

    began = time.monotonic()
    try:
        with (
            patch.object(Clock, "now", lambda self: datetime.now(UTC)),
            watching(rig.runner),
        ):
            case("stop", stop_button)
            with patch("app.sandbox.service.SESSION_SECONDS", limit_seconds):
                case("time limit", time_limit)
            case("emergency stop", emergency)  # last: the agent stays stopped
    finally:
        try:
            if machines.live():
                for handle in machines.handles:
                    with contextlib.suppress(Exception):
                        machines.destroy(handle)
            for task in tasks:  # also one whose handle never reached us
                for found in running(gate, task):
                    kill(gate, found)
            left = [found for task in tasks for found in running(gate, task)]
        finally:
            print(
                "CLEANUP:",
                "not confirmed; the provider ends every machine at its timeout"
                if left is None
                else f"{len(left)} machine(s) still running",
            )

    stop, limit, emergency_stop = done
    seen_text = " ".join(rig.everything(task) for task in tasks)
    hidden = [gate.api_key.get_secret_value(), master.hex()]
    hidden += [environment_key(master, h).hex() for h in machines.handles]

    def soon(seen: dict[str, Any]) -> bool:
        return seen["there"] == 1 and seen["gone_after"] is not None and seen["gone_after"] <= SOON

    checks = [
        Check("Stop: the machine was there, and gone within 10 seconds while the agent still thought", stop.get("reply") == 200 and soon(stop), f"{stop['gone_after']} s"),
        Check("Stop: the task is cancelled, and nothing more was done on the machine", (stop["outcome"], stop["status"], stop["pictures"]) == ("lost_claim", "cancelled", 1), str(stop)),
        Check("Emergency stop: gone within 10 seconds, in the middle of a tool call", soon(emergency_stop), f"{emergency_stop['gone_after']} s"),
        Check("Emergency stop: the running tool call got no more answers from the machine", emergency_stop.get("refused_after") is not None, f"{emergency_stop.get('refused_after')} s, {emergency_stop.get('refused_with')}"),
        Check("Emergency stop: the task ended because staff stopped the agent", (emergency_stop["outcome"], emergency_stop["status"], emergency_stop["code"]) == ("stopped", "failed", "agent_stopped")),
        Check("Time limit: the machine was there shortly before its time was over, and gone within 10 seconds after", limit.get("there_before_the_end") == 1 and soon(limit), f"{limit['gone_after']} s"),
        Check("Time limit: the task ended with that reason", (limit["outcome"], limit["status"], limit["code"]) == ("failed", "failed", "session_time_limit")),
        Check("no stopped task started again", not any(seen["started_again"] for seen in done)),
        Check("three machines, and none runs at the provider", len(set(machines.handles)) == MACHINES and left == []),
        Check("no key in results or audit", all(secret not in seen_text for secret in hidden)),
    ]  # fmt: skip
    result = {
        "scope": "in-memory repositories; not the hosted worker, API or PostgreSQL",
        "template": gate.template,
        "time_limit_seconds": limit_seconds,
        "seconds_until_ready": machines.ready,
        "cases": done,
        "run_seconds": round(time.monotonic() - began, 1),
        "ledger_attempts": ledger.attempts(),
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


def test_stop_time_limit_and_emergency_stop_on_real_desktops() -> None:
    assert GATE is not None
    checks = run_controls(GATE, Ledger(), secrets.token_bytes(32))
    assert [c.name for c in checks if not c.ok] == []
