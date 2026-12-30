# ruff: noqa: E501, T201
"""S7-T01 against REAL E2B: two agents work on their own desktops AT THE SAME TIME, then the first agent gets a new one.

SCOPE. The real ``TaskRunner``, ``SandboxManager``, ``ToolExecutor``, browser and computer connectors, ``E2BBackend``
and the desktop template. The repositories are IN MEMORY: the database's own rules (one live desktop per agent, only its
own task, queueing in the claim) are proven on PostgreSQL in ``tests/test_pg_desktops.py``, not here. No model is called.

Three machines, no retry: agent A opens the first page and agent B the second, each photographs its own screen while
BOTH machines exist (they wait for each other), then a second task of agent A photographs a screen that must be new and
empty. Evidence: a new folder ``nexoro-desktops-live-<id>`` in the temp folder with the checks and the three pictures.

    pytest tests/live/test_e2b_desktops_live.py --run-e2b-live -s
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

from app.connectors.computer import PLACEHOLDER_KEY, ComputerProvider
from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_sandbox_backend,
)
from app.sandbox.desktop import DesktopError, InMemoryDesktops
from app.sandbox.driver_runtime.config import SCREEN_HEIGHT, SCREEN_WIDTH
from app.sandbox.e2b_backend import E2BBackend, Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import MARKER, Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import Check, provider_kill, provider_running
from tests.test_browser_environment import Rig
from tests.test_connectors import OWNER

MACHINES = 3
MEET_SECONDS = 150  # how long one desktop waits for the other one to exist
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=MACHINES), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]


class Machines:
    """The real backend behind the ledger and the plan of three. The first two screenshots wait for each other, so
    both machines exist while they are taken; ``together`` records what was true at that moment."""

    def __init__(self, inner: E2BBackend, ledger: Ledger, desktops: InMemoryDesktops) -> None:
        self._inner, self._ledger, self._desktops = inner, ledger, desktops
        self._plan, self._lock, self._holding = Plan(MACHINES), threading.Lock(), False
        self._meet = threading.Barrier(2, action=self._look)
        self.name, self.isolation, self.profile = inner.name, inner.isolation, inner.profile
        self.owner: dict[str, UUID] = {}  # machine -> agent, as asked for
        self.seconds: list[float] = []  # how long each machine took to be ready
        self.alive: set[str] = set()
        self.together: dict[str, Any] = {}
        self.shots: dict[str, dict[str, Any]] = {}  # the task itself keeps only a picture's hash

    def _look(self) -> None:
        live = self._desktops.list_live(OWNER)
        self.together = {
            "machines": len(self.alive),
            "answering": sum(self._inner.ping(h) for h in self.alive),
            "owners": {d.agent_id for d in live},
        }
        try:  # another task of an agent that is at work
            self._desktops.open(OWNER, live[0].agent_id, uuid4(), "e2b")
        except DesktopError as taken:
            self.together["second"] = taken.code

    def provision(self, spec: Any) -> str:
        with self._lock:
            self._plan.take()
            if self._holding:
                self._ledger.reserve_another()
            else:
                self._ledger.acquire()
                self._holding = True
        started = time.monotonic()
        handle = self._inner.provision(spec)
        self.seconds.append(round(time.monotonic() - started, 1))
        self.owner[handle] = spec.agent_id
        self.alive.add(handle)
        return handle

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        if action.get("tool") == "computer.screenshot" and not self.together:
            self._meet.wait(MEET_SECONDS)
        result = self._inner.execute(handle, credential, action)
        if "image" in result:
            self.shots[handle] = dict(result)
        return result

    def ping(self, handle: str) -> bool:
        return self._inner.ping(handle)

    def destroy(self, handle: str) -> None:
        self._inner.destroy(handle)
        self.alive.discard(handle)

    def live(self) -> int:
        return self._inner.live()

    def finish(self) -> None:
        if self._holding:
            self._holding = False
            self._ledger.release()


def run_desktops(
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
    if ledger.remaining() < MACHINES:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover three sandboxes")
    verify(gate)
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-desktops-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("DESKTOP EVIDENCE:", folder)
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
    desktops = InMemoryDesktops()
    machines = Machines(inner, ledger, desktops)
    rig = Rig(
        machines, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
        limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
    )  # fmt: skip
    rig.sandbox._desktops = desktops
    screen = rig.service.connect_api_key(OWNER, "computer", "desk", PLACEHOLDER_KEY)

    def agent_task(agent: UUID, skill: UUID, page: str | None) -> UUID:
        def call(tool: str, connection: UUID, **args: Any) -> dict[str, Any]:
            made = rig.call(tool, **args)
            made["tool_call"].update(connection_id=str(connection), skill_id=str(skill))
            return made

        rig.agent = agent
        steps = [call("browser.navigate", rig.connection.id, url=page)] if page else []
        shot = call("computer.screenshot", screen.id)
        task: UUID = rig.task([*steps, shot], max_attempts=1).id
        return task

    a, b = rig.agent, rig.env.agent()
    rig.service.grant(OWNER, rig.connection.id, b)
    for agent in (a, b):
        rig.service.grant(OWNER, screen.id, agent)
    skill_b = rig.env.skill(b, rig.scope)
    first = agent_task(a, rig.skill, gate.target_url)
    other = agent_task(b, skill_b, f"{gate.target_url.rstrip('/')}/second.html")
    tasks = [first, other]
    reports: list[Any] = []
    stopped: list[BaseException] = []

    def work(name: str) -> None:
        try:
            reports.append(rig.runner.run_once(OWNER, name))
        except BaseException as failed:  # noqa: BLE001 - re-raised below, after the clean-up
            stopped.append(failed)

    left: list[Any] | None = None
    try:
        workers = [threading.Thread(target=work, args=(f"w{i}",)) for i in (1, 2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        if not stopped and [r.outcome for r in reports] == ["completed", "completed"]:
            tasks.append(agent_task(a, rig.skill, None))
            work("w1")
    finally:
        try:
            for handle in list(machines.alive):
                with contextlib.suppress(Exception):
                    machines.destroy(handle)
            for task in tasks:  # also finds a machine whose handle never reached us
                for box in running(gate, task):
                    kill(gate, box)
            left = [box for task in tasks for box in running(gate, task)]
        finally:
            machines.finish()
            print(
                "CLEANUP:",
                "not confirmed; the provider ends every machine at its timeout"
                if left is None
                else f"{len(left)} machine(s) still running",
            )
    if stopped:
        raise stopped[0]

    outputs = [rig.outputs(task) for task in tasks]
    pages = [(o[0] or {}).get("result", {}) for o in outputs[:2]]
    handles = sorted(machines.owner, key=lambda h: machines.owner[h] != a)  # agent A's first
    if len(handles) == 3:
        handles = [handles[0], handles[2], handles[1]]  # A, B, then A's next task
    shots = [machines.shots.get(h, {}) for h in handles]
    images = [shot.get("image") for shot in shots]
    names = ("agent-a.png", "agent-b.png", "agent-a-next-task.png")
    for name, shot in zip(names, shots, strict=False):
        (folder / name).write_bytes(base64.b64decode(shot.get("image", "")))
    together = machines.together
    owners = list(machines.owner.values())
    seen = " ".join(rig.everything(task) for task in tasks)
    hidden = [gate.api_key.get_secret_value(), master.hex()]
    hidden += [environment_key(master, h).hex() for h in handles]
    checks = [
        Check(
            "all three tasks completed",
            [r.outcome for r in reports] == ["completed"] * 3,
            " ".join(f"{r.outcome}/{r.error_code or 'ok'}" for r in reports),
        ),
        Check(
            "both agents' machines existed and answered at the same moment",
            (together.get("machines"), together.get("answering")) == (2, 2),
        ),
        Check("each belonged to its own agent", together.get("owners") == {a, b}),
        Check(
            "a second task of a working agent got no desktop",
            together.get("second") == "desktop_busy",
        ),
        Check(
            "three different machines: two for agent A, one for agent B",
            len(set(handles)) == 3 and sorted(owners, key=str) == sorted([a, a, b], key=str),
        ),
        Check(
            "each agent was on its own page",
            len(pages) == 2
            and MARKER in str(pages[0].get("text"))
            and MARKER not in str(pages[1].get("text"))
            and str(pages[1].get("url")).endswith("/second.html"),
        ),
        Check(
            "every picture shows a whole screen, and no two are the same",
            len(images) == 3
            and len(set(images)) == 3
            and all(
                (s.get("width"), s.get("height")) == (SCREEN_WIDTH, SCREEN_HEIGHT) for s in shots
            ),
            f"sizes={[len(i or '') for i in images]}",
        ),
        Check(
            "every desktop is closed after its task",
            len(desktops.rows) == 3
            and all(d.close_reason == "task_ended" for d in desktops.rows.values()),
        ),
        Check("a destroyed machine no longer answers", not any(inner.ping(h) for h in handles)),
        Check("no machine of these tasks runs at the provider", left == []),
        Check("no key in results, audit or records", all(secret not in seen for secret in hidden)),
    ]
    result = {
        "scope": "in-memory repositories; not the hosted worker or API",
        "template": gate.template,
        "ready_seconds": machines.seconds,
        "ledger_attempts": ledger.attempts(),
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("SECONDS UNTIL READY:", machines.seconds)
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


def test_two_agents_work_on_their_own_real_desktops() -> None:
    assert GATE is not None
    checks = run_desktops(GATE, Ledger(), secrets.token_bytes(32))
    assert [c.name for c in checks if not c.ok] == []
