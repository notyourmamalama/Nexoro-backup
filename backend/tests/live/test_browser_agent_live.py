# ruff: noqa: E501, S101
"""S3-T17 Step B, LIVE: a REAL model chooses the browser actions of ONE bounded task.

The loop is production code (``TaskRunner._model_step`` behind the ``ModelGateway``); the harness only
supplies the model provider and the sandbox backend. Two variants, the SAME loop, goal, limits and checks:

  1. ``test_a_real_nim_model_drives_the_in_process_browser`` - real NVIDIA NIM, in-process pages
     (``FakeBrowserBackend``: the real ``BrowserDriver`` over a dictionary of pages). NO E2B. Paid: NIM only.
  2. ``test_a_real_nim_model_drives_one_e2b_sandbox`` - real NVIDIA NIM + ONE real E2B sandbox against the
     owner's synthetic site. Paid: NIM and E2B. Uses the E2B ledger and its single-sandbox lock.

Both are SKIPPED unless explicitly configured, and neither ever retries, falls back to a script or
provisions a second sandbox.

  NVIDIA_API_KEY, NEXORO_LIVE_MODEL, NEXORO_LIVE_ALLOW_PAID=1          (both)
  NEXORO_NVIDIA_OPTIONS (optional, e.g. {"chat_template_kwargs":{"enable_thinking":false}})
  the E2B live gate (see ``app.sandbox.live_gate``) and ``--run-e2b-live``   (variant 2 only)

Repositories are IN MEMORY: this proves the loop, the tool path and the cleanup, not PostgreSQL durability.
Evidence: one NEW json file per run in the temp folder; it holds ids, tool names and inputs, counts,
timings, token usage and the final answer, never request text, page text or a credential."""

import json
import os
import secrets
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_sandbox_backend,
)
from app.llm.contracts import ModelProvider
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from app.sandbox.e2b_backend import Resolver, Sdk, resolve_ipv4
from app.sandbox.environment import environment_key
from app.sandbox.live_gate import Ledger, LiveConfig, LiveGateError, require, verify_target
from app.sandbox.models import Limits
from tests.browser_agent_world import (
    BROWSER_TOOLS,
    HIDDEN,
    MAX_ACTIONS,
    MAX_TURNS,
    WALL_SECONDS,
    Recorder,
    build_rig,
    final_text,
    gateway_for,
    goal_for,
    submit,
    synthetic_site,
)
from tests.conftest import REAL_TEMP
from tests.fake_browser import FakeBrowserBackend
from tests.live.test_e2b_browser_live import Plan
from tests.live.test_e2b_worker_live import (
    Check,
    LedgeredBackend,
    clean_up,
    provider_kill,
    provider_running,
)
from tests.test_browser_environment import HOME, MASTER, Rig
from tests.test_connectors import OWNER

KEY_VARIABLE = "NVIDIA_API_KEY"
MODEL = os.environ.get("NEXORO_LIVE_MODEL", "").strip()


def nim_ready(environ: Mapping[str, str]) -> bool:
    """A paid NIM run needs ALL of: the key, a model id and the explicit paid-use flag."""
    return bool(
        environ.get(KEY_VARIABLE)
        and environ.get("NEXORO_LIVE_MODEL", "").strip()
        and environ.get("NEXORO_LIVE_ALLOW_PAID") == "1"
    )


NIM_READY = nim_ready(os.environ)
SCOPE = "in-memory repositories; not the production worker, API or PostgreSQL"
E2B_WALL_SECONDS = WALL_SECONDS  # 180: the provider's own timeout is this plus its 60 s margin


def write_evidence(path: Path, data: dict[str, Any]) -> None:
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(partial, path)  # atomic: the file is always complete JSON


def new_evidence(
    out_dir: Path | None, kind: str, meta: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    path = (
        out_dir or Path(tempfile.gettempdir())
    ) / f"nexoro-agent-live-{kind}-{uuid4().hex[:12]}.json"
    data: dict[str, Any] = {
        "scope": SCOPE,
        "kind": kind,
        "state": "running",
        "metadata": meta,
        "turns": [],
        "checks": [],
    }
    with path.open("x", encoding="utf-8") as sink:  # never overwrites an earlier file
        json.dump(data, sink, indent=2)
    return path, data


def execution_evidence(rig: Rig, task_id: UUID) -> dict[str, Any]:
    """The worker's own records of the task: the sandbox execution row(s) and the tool audit."""
    rows = [
        {
            "backend": r.backend,
            "isolation": r.isolation,
            "status": r.status.value,
            "cleanup": r.cleanup,
            "tool_calls": r.tool_calls,
            "steps_run": r.steps_run,
            "attempt": r.attempt,
        }
        for r in rig.sandbox.list_executions(OWNER, task_id)
    ]
    audit = [{"tool": e.tool_id, "status": e.status.value} for e in rig.env.repo._executions]
    return {"executions": rows, "tool_audit": audit}


def real_provider(max_calls: int = MAX_TURNS) -> Recorder:
    """The real NVIDIA NIM adapter behind a hard call cap. Needs the key in the environment."""
    inner = OpenAICompatibleProvider(
        SecretStr(os.environ[KEY_VARIABLE]), options=request_options(os.environ)
    )
    return Recorder(inner, max_calls=max_calls)


def agent_checks(
    rig: Rig,
    task_id: UUID,
    recorder: Recorder,
    *,
    goal: str,
    seconds: float,
    secrets_: list[str],
) -> list[Check]:
    """The twelve acceptance criteria of Step B, each one a separate check."""
    turns = recorder.turns
    steps = [s.input for s in rig.tasks.steps(OWNER, task_id)]
    audit = [(e.tool_id, e.status.value) for e in rig.env.repo._executions]
    done = [tool for tool, status in audit if status == "succeeded"]
    answer = final_text(rig, task_id)
    first = recorder.requests[0] if recorder.requests else None
    shown = [t["observed_hidden"] for t in turns]
    final_reply = str(turns[-1]["final_text"]).strip() if turns else ""
    # EXACTLY the identifier (whitespace trimmed), and nothing but the model's own last reply
    exact = answer.strip() == HIDDEN and final_reply == HIDDEN
    everything = rig.everything(task_id) + json.dumps(turns)
    return [
        Check(
            "1 the model gets a goal in words, not an action list",
            first is not None
            and [t.role for t in first.turns] == ["user"]
            and first.turns[0].text == goal
            and all(set(s) == {"model"} for s in steps),
        ),  # fmt: skip
        Check(
            "2+3 the model chose at least two browser actions",
            len(done) >= 2 and all(t.startswith("browser.") for t in done),
            f"actions={len(done)}",
        ),  # fmt: skip
        Check(
            "4+5 later decisions were taken after observations",
            len(turns) >= 3 and all(t["observed_url"] for t in turns[1:]),
            f"turns={len(turns)}",
        ),  # fmt: skip
        Check(
            "6 the task ended with a final answer",
            rig.tasks.get(OWNER, task_id).status.value == "completed" and bool(answer),
        ),  # fmt: skip
        Check(
            "7 the answer holds a fact seen only after interacting",
            exact and not shown[0] and shown[-1],
            f"exact={answer.strip() == HIDDEN} is_last_model_reply={answer.strip() == final_reply} hidden_seen_per_turn={shown}",
        ),  # fmt: skip
        Check(
            "8 the worker recorded the task and its execution evidence",
            len(rig.sandbox.list_executions(OWNER, task_id)) == 1 and len(audit) >= 2,
        ),  # fmt: skip
        Check(
            "9 it ended inside its limits",
            len(turns) <= MAX_TURNS and len(audit) <= MAX_ACTIONS and seconds <= WALL_SECONDS,
            f"turns={len(turns)} actions={len(audit)} seconds={seconds:.0f}",
        ),  # fmt: skip
        Check(
            "11 no credential in the results, audit or model traffic",
            all(s not in everything for s in secrets_ if s),
        ),  # fmt: skip
        Check(
            "12 only the granted browser tools were offered and used",
            all(set(t["tools_offered"]) == BROWSER_TOOLS for t in turns)
            and rig.env.gmail_calls() == [],
        ),  # fmt: skip
    ]


# ---------------------------------------------------------------- variant 1: in-process pages


def run_in_process(
    provider: ModelProvider,
    *,
    out_dir: Path | None = None,
    model_id: str = "reactive-1",
    max_calls: int = MAX_TURNS,
) -> list[Check]:
    recorder = (
        provider if isinstance(provider, Recorder) else Recorder(provider, max_calls=max_calls)
    )
    backend = FakeBrowserBackend(MASTER, synthetic_site())
    goal = goal_for(HOME)
    path, data = new_evidence(
        out_dir,
        "in-process",
        {
            "model": model_id,
            "max_turns": MAX_TURNS,
            "max_actions": MAX_ACTIONS,
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    print("AGENT-LOOP EVIDENCE:", path)
    rig = build_rig(backend, model=recorder, gateway=gateway_for(recorder, model_id=model_id))
    task = submit(rig, goal=goal)
    began = time.monotonic()
    report = rig.run()
    seconds = time.monotonic() - began
    checks = agent_checks(
        rig,
        task.id,
        recorder,
        goal=goal,
        seconds=seconds,
        secrets_=[MASTER.hex(), *backend.credentials],
    )
    checks += [
        Check("10 the sandbox was cleaned up", backend.live() == 0 and backend.destroyed == 1)
    ]
    data.update(
        state=report.outcome,
        turns=recorder.turns,
        answer=final_text(rig, task.id),
        error_code=report.error_code,
        checks=[c.__dict__ for c in checks],
        seconds=round(seconds, 2),
        **execution_evidence(rig, task.id),
    )
    data["usage"] = {
        "input_tokens": sum(t["input_tokens"] for t in recorder.turns),
        "output_tokens": sum(t["output_tokens"] for t in recorder.turns),
        "calls": len(recorder.turns),
    }
    write_evidence(path, data)
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL':5} {c.name} {c.detail}")
    return checks


# ---------------------------------------------------------------- variant 2: one real E2B sandbox


def run_e2b(
    gate: LiveConfig,
    ledger: Ledger,
    master: bytes,
    provider: ModelProvider,
    *,
    model_id: str,
    sdk: Sdk | None = None,
    resolver: Resolver = resolve_ipv4,
    running: Callable[[LiveConfig, UUID], list[Any]] = provider_running,
    kill: Callable[[LiveConfig, Any], None] = provider_kill,
    verify: Callable[[LiveConfig], None] = verify_target,
    base_env: Mapping[str, str] | None = None,
    out_dir: Path | None = None,
) -> list[Check]:
    """The same loop against ONE real sandbox. Raises before provisioning if a precondition fails; after
    that, whatever stops the run is re-raised only once the evidence and the cleanup outcome are written."""
    if ledger.remaining() < 1:
        pytest.fail("live_attempts_insufficient: the ledger cannot cover one sandbox")
    verify(gate)  # the target must be Nexoro's own synthetic site, before any sandbox exists
    host, start = gate.target_host, gate.target_url
    goal = goal_for(start)
    before = ledger.attempts()
    recorder = provider if isinstance(provider, Recorder) else Recorder(provider)
    path, data = new_evidence(
        out_dir,
        "e2b",
        {
            "target_host": host,
            "template": gate.template,
            "model": model_id,
            "max_turns": MAX_TURNS,
            "max_actions": MAX_ACTIONS,
            "wall_seconds": E2B_WALL_SECONDS,
            "max_sandboxes": 1,
            "retries": 0,
            "ledger_attempts_before": before,
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    print("AGENT-LOOP EVIDENCE:", path)
    env = {
        **(os.environ if base_env is None else base_env),
        SANDBOX_BACKEND_VARIABLE: "e2b",
        SANDBOX_KEY_VARIABLE: master.hex(),
        "NEXORO_E2B_API_KEY": gate.api_key.get_secret_value(),
        "NEXORO_E2B_TEMPLATE": gate.template,
        PLATFORM_EGRESS_VARIABLE: host,
    }
    inner, key = build_sandbox_backend(env, sdk, resolver)  # the worker's own factory
    assert key == master
    events: list[dict[str, str]] = data.setdefault("events", [])

    def note(name: str, detail: str = "") -> None:
        events.append(
            {
                "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "event": name,
                "detail": detail[:200],
            }
        )

    backend = LedgeredBackend(inner, ledger, Plan(1), note)
    limits = Limits(
        wall_seconds=E2B_WALL_SECONDS, max_steps=MAX_TURNS + 2, max_tool_calls=MAX_ACTIONS
    )
    rig = build_rig(
        backend,
        model=recorder,
        gateway=gateway_for(recorder, model_id=model_id),
        domains=host,
        platform=(host,),
        heartbeat=10,
        master=master,
        limits=limits,
    )
    task = submit(rig, goal=goal)
    data["metadata"]["task_id"] = str(task.id)
    checks: list[Check] = []
    original: BaseException | None = None
    began = time.monotonic()
    try:
        report = rig.run()
        data.update(state=report.outcome, error_code=report.error_code)
        secrets_ = [
            gate.api_key.get_secret_value(),
            master.hex(),
            *(environment_key(master, h).hex() for h in backend.handles),
        ]
        checks += agent_checks(
            rig, task.id, recorder, goal=goal, seconds=time.monotonic() - began, secrets_=secrets_
        )
        checks += [
            Check(
                "the snapshot-bearing observation was on the allowed host",
                all(t["observed_url"] is None or host in t["observed_url"] for t in recorder.turns),
            )
        ]
    except (
        BaseException
    ) as stopped:  # Ctrl+C included: record it, clean up, then re-raise THIS exception
        original = stopped
        data["state"] = (
            "interrupted" if isinstance(stopped, KeyboardInterrupt | SystemExit) else "failed"
        )
    cleanup = clean_up(
        gate,
        task.id,
        backend,
        running,
        kill,
        note,
    )
    delta = ledger.attempts() - before
    checks += [
        Check(
            "one provision: the ledger counted exactly one attempt", delta == 1, f"delta={delta}"
        ),
        Check("the single-sandbox lock was given back", not backend.holds_lock),
        Check(
            "10 no sandbox of this task is running at the provider",
            cleanup["status"] in ("confirmed_none_running", "not_needed"),
            f"{cleanup['status']} {cleanup['reason']}".strip(),
        ),
        Check("the backend holds no live environment", backend.live() == 0),
    ]
    data.update(
        turns=recorder.turns,
        answer=final_text(rig, task.id) if original is None else "",
        cleanup=cleanup,
        checks=[c.__dict__ for c in checks],
        seconds=round(time.monotonic() - began, 2),
        sandbox_ids=list(backend.handles),
        **execution_evidence(rig, task.id),
    )
    data["usage"] = {
        "input_tokens": sum(t["input_tokens"] for t in recorder.turns),
        "output_tokens": sum(t["output_tokens"] for t in recorder.turns),
        "calls": len(recorder.turns),
    }
    if original is None:
        data["state"] = "completed" if all(c.ok for c in checks) else "completed_with_failures"
    write_evidence(path, data)
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL':5} {c.name} {c.detail}")
    print("CLEANUP:", cleanup["status"], cleanup.get("reason", ""))
    if original is not None:
        raise original
    return checks


# ---------------------------------------------------------------- the paid tests (skipped by default)

needs_nim = pytest.mark.skipif(
    not NIM_READY,
    reason="live NIM test: needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1",
)


@needs_nim
def test_a_real_nim_model_drives_the_in_process_browser() -> None:
    checks = run_in_process(
        real_provider(), model_id=MODEL, out_dir=Path(REAL_TEMP)
    )  # the real temp folder, not the offline sandbox
    assert [c.name for c in checks if not c.ok] == []


@needs_nim
@pytest.mark.e2b_live
def test_a_real_nim_model_drives_one_e2b_sandbox() -> None:
    try:
        gate = require(os.environ, sandboxes=1)  # this test provisions exactly ONE sandbox
    except LiveGateError as refused:
        pytest.skip(f"live gate closed: {refused.code}")
    checks = run_e2b(gate, Ledger(), secrets.token_bytes(32), real_provider(), model_id=MODEL)
    assert [c.name for c in checks if not c.ok] == []
