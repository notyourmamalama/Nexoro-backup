# ruff: noqa: E501
"""The REAL execution stack against REAL E2B, with in-memory repositories: ONE task, ONE sandbox.

SCOPE (read this before drawing a conclusion). This validates ``TaskRunner``, ``SandboxManager``,
``ToolExecutor``, the ``browser`` connector, ``E2BBackend`` (built by the worker's own factory,
``build_sandbox_backend``) and the validated template working together. The repositories are IN MEMORY.
It does NOT validate the production worker process (``runtime_from_environ``), the API, the PostgreSQL
repositories, the dispatcher, the model gateway, or the API-to-worker deployment path: none of those run here.

One task: ``browser.navigate`` to the synthetic root, then ``browser.snapshot``. Exactly one sandbox may be
provisioned: the ledger (attempt counted, single-sandbox lock) and a one-sandbox plan are enforced where the
sandbox is created, and retries are off.

EVIDENCE. One NEW file per run, ``nexoro-worker-live-<id>.json`` in the temp folder, created BEFORE anything
is provisioned (no evidence file, no provisioning) and rewritten atomically after every lifecycle event. It
never touches ``nexoro-live-results.json`` or any earlier evidence. An interrupted run (Ctrl+C or any other
``BaseException``) still ends with a bounded cleanup of this task's sandboxes at the provider and an explicit
cleanup outcome: ``confirmed_none_running`` is written only after the provider's own list came back empty,
otherwise ``unconfirmed`` or ``interrupted`` with the provider timeout that bounds the sandbox's life. The
original exception is always the one that propagates.

    pytest tests/live/test_e2b_worker_live.py --run-e2b-live -s
"""

import contextlib
import json
import os
import secrets
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pytest

from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_sandbox_backend,
)
from app.sandbox.e2b_backend import Resolver, Sdk, resolve_ipv4
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import (
    MARKER,
    Ledger,
    LiveConfig,
    LiveGateError,
    require,
    verify_target,
)
from app.sandbox.models import Limits
from tests.live.test_e2b_browser_live import Plan
from tests.test_browser_environment import Rig
from tests.test_connectors import OWNER

WALL_SECONDS = (
    60  # the sandbox's own wall limit; the provider's backstop is this plus its 60 s margin
)
PROVIDER_BACKSTOP_SECONDS = WALL_SECONDS + 60
MAX_KILLS = 5  # the most leftover sandboxes one cleanup will try to kill
SCOPE = "in-memory repositories; not the production worker or API"
GATE: LiveConfig | None
SKIP: str | None
try:
    GATE, SKIP = require(os.environ, sandboxes=1), None  # this test provisions exactly ONE sandbox
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""  # fixed text and counts only: never page text, a key or a credential


class Journal:
    """The run's evidence file: created first (an OSError here stops the run before it provisions anything),
    then rewritten atomically after every event. A later write failure is counted, never raised."""

    def __init__(self, out_dir: Path | None, metadata: dict[str, Any], hidden: list[str]) -> None:
        folder = out_dir or Path(tempfile.gettempdir())
        self.path = folder / f"nexoro-worker-live-{uuid4().hex[:12]}.json"
        self._hidden = hidden
        self.write_errors = 0
        self.data: dict[str, Any] = {
            "scope": SCOPE,
            "run_id": self.path.stem.rsplit("-", 1)[-1],
            "state": "running",
            "metadata": metadata,
            "events": [],
            "checks": [],
            "cleanup": {"status": "not_run"},
        }
        with self.path.open("x", encoding="utf-8") as sink:  # never overwrites an earlier file
            json.dump(self.data, sink, indent=2)

    def _clean(self, text: str) -> str:
        for secret in self._hidden:
            if secret:
                text = text.replace(secret, "[redacted]")
        return text[:300]

    def event(self, name: str, detail: str = "") -> None:
        self.data["events"].append(
            {
                "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "event": name,
                "detail": self._clean(detail),
            }
        )
        self.flush()

    def flush(self) -> None:
        try:
            partial = self.path.with_suffix(".part")
            partial.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(partial, self.path)  # atomic: the file is always complete JSON
        except OSError:
            self.write_errors += 1


class LedgeredBackend:
    """The real backend behind the live ledger and a one-sandbox plan. Provisioning counts an attempt and
    takes the single-sandbox lock, or raises BEFORE anything is created; a second provision is refused;
    destroying (or a failed provision) gives the lock back. Each step is reported to ``note``."""

    def __init__(
        self,
        inner: Any,
        ledger: Ledger,
        plan: Plan,
        note: Callable[[str, str], None] = lambda name, detail: None,
    ) -> None:
        self._inner, self._ledger, self._plan, self._note = inner, ledger, plan, note
        self.name, self.isolation, self.profile = inner.name, inner.isolation, inner.profile
        self.handles: list[str] = []
        self.holds_lock = False
        self.provision_started = False  # a provider call may exist from here on

    def provision(self, spec: Any) -> str:
        self._plan.take()
        self._ledger.acquire()
        self.holds_lock = True
        self.provision_started = True
        self._note("ledger_acquired", f"attempts={self._ledger.attempts()}")
        try:
            handle: str = self._inner.provision(spec)
        except BaseException as failed:
            self._note("provision_failed", type(failed).__name__)
            self._release()
            raise
        self.handles.append(handle)
        self._note("sandbox_created", handle)
        return handle

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = self._inner.execute(handle, credential, action)
        return result

    def destroy(self, handle: str) -> None:
        self._note("destroy_requested", handle)
        try:
            self._inner.destroy(handle)
            self._note("destroy_returned", handle)  # the call returned: NOT a confirmation
        except BaseException as failed:
            self._note("destroy_failed", type(failed).__name__)
            raise
        finally:
            self._release()

    def live(self) -> int:
        count: int = self._inner.live()
        return count

    def _release(self) -> None:
        if self.holds_lock:  # only the instance that took the lock may give it back
            self.holds_lock = False
            self._ledger.release()


def _params(gate: LiveConfig) -> dict[str, Any]:
    return {
        "api_key": gate.api_key.get_secret_value(),
        "domain": "e2b.app",
        "api_url": "https://api.e2b.app",
        "debug": False,
    }


def provider_running(gate: LiveConfig, task_id: UUID) -> list[Any]:
    """Sandboxes of this task still running at the provider (the provider's own list, by our task metadata)."""
    import e2b

    return list(
        e2b.Sandbox.list(
            query=e2b.SandboxQuery(
                metadata={"task": str(task_id)}, state=[e2b.SandboxState.RUNNING]
            ),
            **_params(gate),
        ).next_items()
    )


def provider_kill(gate: LiveConfig, sandbox: Any) -> None:
    import e2b

    e2b.Sandbox.kill(getattr(sandbox, "sandbox_id", str(sandbox)), **_params(gate))


def clean_up(
    gate: LiveConfig,
    task_id: UUID,
    backend: LedgeredBackend,
    running: Callable[[LiveConfig, UUID], list[Any]],
    kill: Callable[[LiveConfig, Any], None],
    note: Callable[[str, str], None],
) -> dict[str, Any]:
    """Bounded cleanup of this task's sandboxes. At most two provider listings and ``MAX_KILLS`` kills, no loop.
    ``confirmed_none_running`` only when the provider's own list came back empty; anything else says so and names
    the timeout that bounds the sandbox's life. A second interrupt is recorded, never hidden."""
    outcome: dict[str, Any] = {"status": "unconfirmed", "reason": "", "killed": 0, "listings": 0}
    try:
        if backend.live():  # the manager already destroys; this only catches a leak we know about
            for handle in backend.handles:
                with contextlib.suppress(Exception):
                    backend.destroy(handle)
        if not backend.provision_started:
            outcome.update(status="not_needed", reason="no provision was attempted")
            return outcome
        left = running(gate, task_id)  # also finds a sandbox whose handle never reached us
        outcome["listings"] = 1
        for sandbox in left[:MAX_KILLS]:
            try:
                kill(gate, sandbox)
                outcome["killed"] += 1
                note("leftover_kill_requested", str(getattr(sandbox, "sandbox_id", sandbox)))
            except Exception as failed:
                note("leftover_kill_failed", type(failed).__name__)
        if left:
            left = running(gate, task_id)
            outcome["listings"] = 2
        if not left:
            outcome["status"] = "confirmed_none_running"
        else:
            outcome["reason"] = (
                f"{len(left)} sandbox(es) still listed as running after the kill attempts"
            )
    except BaseException as stopped:  # a second Ctrl+C, or a failing provider call
        interrupted = isinstance(stopped, KeyboardInterrupt | SystemExit)
        outcome["status"] = "interrupted" if interrupted else "unconfirmed"
        outcome["reason"] = f"{type(stopped).__name__} during cleanup"
    if outcome["status"] not in ("confirmed_none_running", "not_needed"):
        outcome["backstop"] = (
            f"not confirmed: the provider's own timeout ends the sandbox at most {PROVIDER_BACKSTOP_SECONDS} s after it was created"
        )
    return outcome


def run_worker_stack(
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
    """Everything the live test does; ``sdk``, ``resolver``, ``running``, ``kill`` and ``verify`` are the seams that
    let the offline tests run it against a fake provider. Raises before anything is provisioned if a precondition
    (ledger room, synthetic target, writable evidence file) fails; after that, whatever stops the run is re-raised
    only after the evidence and the cleanup outcome have been written."""
    if ledger.remaining() < 1:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover one sandbox")
    verify(gate)  # the target must be Nexoro's own synthetic site, before any sandbox exists
    host = gate.target_host
    before = ledger.attempts()
    hidden = [gate.api_key.get_secret_value(), master.hex()]
    journal = Journal(
        out_dir,
        {
            "target_host": host,
            "template": gate.template,
            "wall_seconds": WALL_SECONDS,
            "provider_backstop_seconds": PROVIDER_BACKSTOP_SECONDS,
            "ledger_attempts_before": before,
            "max_sandboxes": 1,
            "retries": 0,
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        hidden,
    )  # an OSError here ends the run NOW, before the backend, the task or any provider call exists
    print("WORKER-STACK EVIDENCE:", journal.path)
    journal.event("started", "preconditions passed; nothing provisioned yet")
    env = {
        **(
            os.environ if base_env is None else base_env
        ),  # an ambient E2B override is refused by the backend
        SANDBOX_BACKEND_VARIABLE: "e2b",
        SANDBOX_KEY_VARIABLE: master.hex(),
        "NEXORO_E2B_API_KEY": gate.api_key.get_secret_value(),
        "NEXORO_E2B_TEMPLATE": gate.template,
        PLATFORM_EGRESS_VARIABLE: host,
    }
    inner, key = build_sandbox_backend(env, sdk, resolver)  # the worker's own factory
    assert key == master
    backend = LedgeredBackend(inner, ledger, Plan(1), journal.event)
    rig = Rig(
        backend, domains=host, platform=(host,), heartbeat=10, master=master,
        limits=Limits(wall_seconds=WALL_SECONDS),
    )  # fmt: skip
    task = rig.task(
        [rig.call("browser.navigate", url=gate.target_url), rig.call("browser.snapshot")],
        max_attempts=1,  # no retry, ever
    )
    journal.data["metadata"]["task_id"] = str(
        task.id
    )  # the handle for a manual look at the provider
    journal.event("task_created", str(task.id))
    checks: list[Check] = []
    original: BaseException | None = None
    journal.event("provision_requested", "the next step may create a sandbox")
    try:
        report = rig.run()
        journal.event("task_finished", f"{report.outcome}/{report.steps_run}")
        checks += verify_outcome(rig, task.id, report, gate, master, backend)
    except (
        BaseException
    ) as stopped:  # Ctrl+C included: record it, clean up, then re-raise THIS exception
        original = stopped
        journal.data["state"] = (
            "interrupted" if isinstance(stopped, KeyboardInterrupt | SystemExit) else "failed"
        )
        journal.event("run_stopped", type(stopped).__name__)
    cleanup = clean_up(gate, task.id, backend, running, kill, journal.event)
    journal.data["cleanup"] = cleanup
    journal.event("cleanup_finished", cleanup["status"])
    delta = ledger.attempts() - before
    checks += [
        Check(
            "one provision: the ledger counted exactly one attempt", delta == 1, f"delta={delta}"
        ),
        Check("the single-sandbox lock was given back", not backend.holds_lock),
        Check(
            "no sandbox of this task is running at the provider",
            cleanup["status"] in ("confirmed_none_running", "not_needed"),
            f"{cleanup['status']} {cleanup['reason']}".strip(),
        ),
        Check("the backend holds no live environment", backend.live() == 0),
    ]
    journal.data["checks"] = [c.__dict__ for c in checks]
    if original is None:
        journal.data["state"] = (
            "completed" if all(c.ok for c in checks) else "completed_with_failures"
        )
    journal.event("finished", str(journal.data["state"]))
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL':5} {c.name} {c.detail}")
    print("CLEANUP:", cleanup["status"], cleanup.get("reason", ""), cleanup.get("backstop", ""))
    if original is not None:
        raise original  # the original exception, with its own traceback
    return checks


def verify_outcome(
    rig: Rig, task_id: UUID, report: Any, gate: LiveConfig, master: bytes, backend: LedgeredBackend
) -> list[Check]:
    host = gate.target_host
    digest = EgressPolicy((host,)).digest
    outs = rig.outputs(task_id)
    first = (outs[0] or {}).get("result", {}) if len(outs) > 0 else {}
    second = (outs[1] or {}).get("result", {}) if len(outs) > 1 else {}
    rows = rig.sandbox.list_executions(OWNER, task_id)
    audit = [(e.tool_id, e.status.value) for e in rig.env.repo._executions]
    everything = rig.everything(task_id)
    secrets_ = [
        gate.api_key.get_secret_value(),
        master.hex(),
        *(environment_key(master, h).hex() for h in backend.handles),
    ]
    row = rows[0] if len(rows) == 1 else None
    return [
        Check(
            "the task completed both steps",
            (report.outcome, report.steps_run) == ("completed", 2),
            f"{report.outcome}/{report.steps_run}",
        ),
        Check(
            "navigate returned a structured page on the allowed host",
            urlparse(str(first.get("url", ""))).hostname == host
            and bool(first.get("text"))
            and isinstance(first.get("refs"), list),
        ),
        Check(
            "snapshot returned the same page", urlparse(str(second.get("url", ""))).hostname == host
        ),
        Check(
            "the snapshot text carries the synthetic page's own marker, not just a successful navigation",
            isinstance(second.get("text"), str) and MARKER in second["text"],
            f"chars={len(second.get('text') or '')}",  # a count, never the page text
        ),
        Check(
            "both results carry the egress policy digest",
            first.get("policy") == digest and second.get("policy") == digest,
        ),
        Check(
            "one execution row: e2b, microvm, cleanup done, two tool calls",
            row is not None
            and (row.backend, row.isolation, row.cleanup, row.tool_calls)
            == ("e2b", "microvm", "done", 2),
            f"rows={len(rows)}",
        ),
        Check(
            "the tool audit shows exactly navigate then snapshot, both succeeded",
            audit == [("browser.navigate", "succeeded"), ("browser.snapshot", "succeeded")],
        ),
        Check(
            "no key, master key or environment key appears in results, audit or model input",
            all(s not in everything for s in secrets_),
        ),
    ]


def test_the_real_execution_stack_runs_one_browser_task_in_one_e2b_sandbox() -> None:
    assert GATE is not None
    checks = run_worker_stack(GATE, Ledger(), secrets.token_bytes(32))
    assert [c.name for c in checks if not c.ok] == []
