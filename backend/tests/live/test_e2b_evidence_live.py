# ruff: noqa: E501, T201
"""S7-T05 against a REAL desktop: what the agent did is kept, and can be looked at once its machine is gone.

ONE machine, no retry, no model. A scripted agent opens Nexoro's synthetic page, looks, asks to click "Next page", looks
again and ends. The owner approves the click on the local approvals page. The machine is deleted; only then the owner
opens the finished task and presses "Show pictures". The machine starts after the sign-in.

SCOPE. The real ``TaskRunner``, ``SandboxManager``, ``E2BBackend``, API routes and built web page. The repositories are IN
MEMORY (the PostgreSQL side: ``tests/test_pg_evidence.py``) and the sign-in is the test world's: not the hosted worker,
API or database. Evidence: a new folder ``nexoro-evidence-live-<id>`` in the temp folder.

    pytest tests/live/test_e2b_evidence_live.py --run-e2b-live -s
"""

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
from fastapi import Request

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
from app.tasks.evidence import InMemoryEvidence
from app.tasks.models import ApprovalStatus
from tests.browser_agent_world import ALIAS, call, gateway_for, response
from tests.live.test_e2b_screen_review_live import Watched, owner_in_the_browser, serving
from tests.live.test_e2b_takeover_live import API_PORT, SIGN_IN_PORT, WEB, free
from tests.live.test_e2b_worker_live import Check, provider_kill, provider_running
from tests.rbac_support import TENANT_A
from tests.test_browser_environment import Rig
from tests.test_connectors import MEMBER, OWNER, Clock

PICTURE = Path(__file__).with_name(
    "synthetic_index_kiosk.png"
)  # the page as a desktop shows it now
NEXT = (40, 123)  # the middle of "Next page" on it
LAST_SECONDS = 90  # kept for what follows the approval; the machine ends at the gate's timeout
LOOK_SECONDS = 600  # to open the finished task; no machine runs meanwhile
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=1), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"


class Agent:
    """Stands where the model would: look, click, look again, done."""

    name = "scripted"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.calls == 2:
            return call("computer_click", {"x": NEXT[0], "y": NEXT[1]}, "click")
        if self.calls in (1, 3):
            return call("computer_screenshot", {}, f"look{self.calls}")
        return response(text="done")


class Machine(Watched):
    """Also remembers the fingerprint of every picture the machine really sent, and how each step went."""

    def __init__(self, inner: Any, ledger: Ledger) -> None:
        super().__init__(inner, ledger)
        self.sent: list[str] = []
        self.steps: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def _noting(self, step: str) -> Iterator[None]:
        began, went = time.monotonic(), "ok"
        try:
            yield
        except BaseException as failed:
            went = getattr(failed, "code", type(failed).__name__)  # a fixed code, never a message
            raise
        finally:
            note = {"step": step, "seconds": round(time.monotonic() - began, 1), "went": went}
            self.steps.append(note)
            print("STEP:", json.dumps(note))

    def provision(self, spec: Any) -> str:
        with self._noting("start"):
            return super().provision(spec)

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        with self._noting(str(action.get("tool"))):
            result = super().execute(handle, credential, action)
        if "image" in result:
            self.sent.append(hashlib.sha256(self.picture).hexdigest())
        return result


def nobody(rig: Rig, url: str) -> None:
    """Live, the owner does it in the browser."""


def run_evidence(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    *,
    port: int = API_PORT,
    approve: Callable[[Rig, str], None] = nobody,
    look: Callable[[Rig, str], None] = nobody,
    owner: Callable[[Rig], contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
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
    folder = (out_dir or Path(tempfile.gettempdir())) / f"nexoro-evidence-live-{uuid4().hex[:12]}"
    folder.mkdir()  # no evidence folder, no machine
    print("EVIDENCE:", folder)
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
    machine, agent = Machine(inner, ledger), Agent()
    outcomes: list[str] = []
    before: int | None = None  # actions on the machine when the person was asked
    left: list[Any] | None = None
    opened: set[str] = set()  # pictures the web page has loaded
    with patch.object(Clock, "now", lambda self: datetime.now(UTC)):
        rig = Rig(
            machine, domains=gate.target_host, platform=(gate.target_host,), heartbeat=10, master=master,
            limits=Limits(wall_seconds=gate.sandbox_timeout - 60), extra=(ComputerProvider(),),
        )  # fmt: skip
        rig.sandbox._desktops = InMemoryDesktops()
        rig.executor._screen_review = rig.tasks._screen_review = True
        app = rig.env.w.app
        store = app.state.evidence = InMemoryEvidence(rig.env.task_repo)
        rig.runner = TaskRunner(
            rig.tasks, rig.executor, rig.sandbox, model=gateway_for(agent),
            lease_seconds=60, heartbeat_seconds=10, evidence=store,
        )  # fmt: skip
        rig.scope = ["browser.navigate", "computer.screenshot", "computer.click"]

        @app.middleware("http")
        async def opens(request: Request, call_next: Any) -> Any:
            answer = await call_next(request)
            parts = request.url.path.split("/")
            if (
                parts[-2] == "pictures"
                and answer.status_code == 200
                and request.headers.get("origin") == WEB
            ):
                opened.add(parts[-1])
            return answer

        with serving(rig, [], port) as url, owner(rig):
            step = {"model": {"model": ALIAS, "prompt": "Look.", "max_turns": 6, "max_tokens": 64}}
            machine.started = time.monotonic()  # the time for the sign-in does not count
            task = rig.task(
                [rig.call("browser.navigate", url=gate.target_url), step], max_attempts=1
            ).id

            def waiting() -> list[Any]:
                return rig.tasks.list_approvals(OWNER, task_id=task, status=ApprovalStatus.PENDING)

            try:
                outcomes.append(rig.runner.run_once(MEMBER, "w1").outcome)
                before = len(machine.actions)
                if waiting():
                    end = machine.started + gate.sandbox_timeout - LAST_SECONDS
                    print(f"1. APPROVE THE CLICK within {int(end - time.monotonic())} s:")
                    print(f"   {WEB}/app/{TENANT_A}/approvals")
                    threading.Thread(target=approve, args=(rig, url), daemon=True).start()
                    while waiting() and time.monotonic() < end:
                        time.sleep(0.2)
                    if not waiting():
                        outcomes.append(rig.runner.run_once(MEMBER, "w1").outcome)
            finally:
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
            seconds = round(time.monotonic() - machine.started, 1)
            kept = store.pictures(OWNER, task)
            if kept:
                print(
                    f"2. THE MACHINE IS GONE. Open the task and press 'Show pictures' within {LOOK_SECONDS} s:"
                )
                print(f"   {WEB}/app/{TENANT_A}/tasks/{task}")
                threading.Thread(
                    target=look, args=(rig, f"{url}/api/v1/client/tenants/{TENANT_A}/tasks/{task}"), daemon=True
                ).start()  # fmt: skip
                end = time.monotonic() + LOOK_SECONDS
                while {str(p.id) for p in kept} != opened and time.monotonic() < end:
                    time.sleep(0.2)
                time.sleep(1)  # the last picture is still on its way to the page

            path = f"/tasks/{task}/pictures"
            listed = rig.env.send("GET", TENANT_A, path, "owner_a").json()["pictures"]
            got = [
                rig.env.send("GET", TENANT_A, f"{path}/{p['id']}", "owner_a").content
                for p in listed
            ]
            others = {
                f"{who} {name}": rig.env.send("GET", TENANT_A, to, who).status_code
                for who in ("viewer_a", "outsider")
                for name, to in (
                    ("list", path),
                    ("picture", f"{path}/{listed[0]['id'] if listed else uuid4()}"),
                )
            }
            events = rig.env.send("GET", TENANT_A, f"/tasks/{task}/events", "owner_a").json()
    for n, (p, png) in enumerate(zip(listed, got, strict=True), 1):
        (folder / f"{n}-{p['moment']}.png").write_bytes(png)
    did = [e["data"] for e in events if e["type"] == "agent.action"]
    used = rig.tasks.list_approvals(OWNER, task_id=task, status=ApprovalStatus.CONSUMED)
    prints = [hashlib.sha256(png).hexdigest() for png in got]
    everything = rig.everything(task) + json.dumps(events)
    hidden = [gate.api_key.get_secret_value(), master.hex()]
    hidden += [environment_key(master, h).hex() for h in machine.handles]
    clicked = [{"tool": "computer.click", "x": NEXT[0], "y": NEXT[1]}]
    checks = [
        Check("the task waited for the owner, clicked once after the approval and completed", outcomes == ["awaiting_approval", "completed"] and before == 0 and machine.actions == clicked, f"{' '.join(outcomes)} {json.dumps(machine.actions)}"),
        Check("the history says what the agent did, without more", did == [{"do": "open", "page": f"{gate.target_host}/"}, {"do": "click", "x": str(NEXT[0]), "y": str(NEXT[1])}], json.dumps(did)),
        Check("three key moments are kept: the question, after the click, the last look", [p["moment"] for p in listed] == ["asked", "after", "seen"], " ".join(p["moment"] for p in listed)),
        Check("every kept picture is one the machine really sent", bool(prints) and set(prints) <= set(machine.sent), f"sent={len(machine.sent)}"),
        Check("the first is exactly the screen the owner was asked about", [a.payload["screen"]["sha256"] for a in used] == prints[:1]),
        Check("the picture after the click shows a different screen", len(prints) == 3 and prints[0] != prints[1]),
        Check("the machine was gone before the task was opened", len(machine.handles) == 1 and not inner.ping(machine.handles[0]) and left == []),
        Check("the owner's page loaded every picture", bool(listed) and {p["id"] for p in listed} == opened, f"{len(opened)} of {len(listed)}"),
        Check("a viewer and another client were refused", set(others.values()) <= {403, 404}, json.dumps(others)),
        Check("no key in results, audit, records or history", all(s not in everything for s in hidden)),
    ]  # fmt: skip
    result = {
        "scope": "in-memory repositories; not the hosted worker, API or PostgreSQL",
        "template": gate.template,
        "machine_seconds": seconds,
        "machine_steps": machine.steps,
        "ledger_attempts": ledger.attempts(),
        "picture_bytes": [len(png) for png in got],
        "checks": [dataclasses.asdict(c) for c in checks],
    }
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL'} {c.name} {c.detail}")
    return checks


@pytest.mark.e2b_live
@pytest.mark.skipif(SKIP is not None, reason=SKIP or "")
def test_a_finished_task_shows_what_the_agent_did() -> None:
    assert GATE is not None
    for port in (API_PORT, SIGN_IN_PORT, 3000):
        free(port)
    checks = run_evidence(GATE, Ledger(), secrets.token_bytes(32), owner=owner_in_the_browser)
    assert [c.name for c in checks if not c.ok] == []
