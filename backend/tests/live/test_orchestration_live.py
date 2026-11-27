# ruff: noqa: E501, S101
"""LIVE real-model orchestration validation. SKIPPED by default. It makes PAID provider calls, so it
runs only when ALL of these are set in your own shell (nothing here prints a credential):

    NVIDIA_API_KEY  (or ANTHROPIC_API_KEY with NEXORO_LIVE_PROVIDER=anthropic)
    NEXORO_LIVE_MODEL           the model id to use for every tier alias
    NEXORO_LIVE_ALLOW_PAID=1    you accept the model calls below
    NEXORO_LIVE_MAX_CALLS       optional hard cap on model calls for the whole session (default 40)

Scenarios (each builds a fresh in-memory test world; the only external effect is the model calls):
  1. two specialists, independent subtasks, consolidation, code-enforced completeness
  2. a simple request that needs no delegation
  3. a specialist failure (injected locally, no call is made for it) and reassessment
  4. a request naming a specialist that does not exist
  5. a worker that reaches its deadline (injected by moving the store clock; only the Lead's turn is paid)

Strict assertions are the CODE-enforced invariants (tier ceilings, no keys in model-visible text,
authorization, completeness consistent with the recorded work). What a model chooses to do is
reported, and asserted only where the scenario cannot pass without it.

Run: pytest tests/live/test_orchestration_live.py -s"""

import dataclasses
import json
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from app.execution.delegation import HINTS
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import TIER_RANK, ModelError, ModelRequest, ModelResponse
from app.memory.models import ConversationCreate, TurnCreate
from app.tasks.models import TaskStatus
from tests.orchestration_world import PROVIDER_KEYS, OrchestrationWorld

PROVIDER = os.environ.get("NEXORO_LIVE_PROVIDER", "nvidia").strip().lower()
KEY_VARIABLE = PROVIDER_KEYS.get(PROVIDER, "")
CONFIGURED = bool(
    os.environ.get(KEY_VARIABLE, "")
    and os.environ.get("NEXORO_LIVE_MODEL")
    and os.environ.get("NEXORO_LIVE_ALLOW_PAID") == "1"
)
pytestmark = pytest.mark.skipif(
    not CONFIGURED,
    reason="live orchestration test makes paid model calls: needs a key, a model and NEXORO_LIVE_ALLOW_PAID=1",
)
MAX_CALLS = int(os.environ.get("NEXORO_LIVE_MAX_CALLS", "40"))
CALLS = {"n": 0}  # shared across scenarios: one cap for the whole session


class Recorder:
    """Wraps the real provider: records every request, counts calls against the cap, can inject a
    local failure (no provider call, no cost) for a specialist whose instructions match."""

    name = "recorder"

    def __init__(self, real: Any = None) -> None:
        self.real = real  # attached when the gateway lazily builds the provider (see ``build``)
        self.requests: list[ModelRequest] = []
        self.responses: list[ModelResponse] = []
        self.exchanges: list[
            dict[str, Any]
        ] = []  # in order: the request, then a response or an error code
        self.fail_marker: str | None = None
        self.failed = False

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        is_coordinator = any(t.name == "delegate_task" for t in request.tools)
        if (
            self.fail_marker
            and not self.failed
            and not is_coordinator
            and self.fail_marker in request.system
        ):
            self.failed = True
            self.exchanges.append({"request": request, "error": "injected_local_failure"})
            raise ModelError(
                "provider_rejected"
            )  # injected locally: nothing is sent, nothing is billed
        CALLS["n"] += 1
        if CALLS["n"] > MAX_CALLS:
            self.exchanges.append({"request": request, "error": "call_cap_reached"})
            raise ModelError("provider_rejected")  # the session's hard cap
        assert self.real is not None  # the gateway builds the provider before its first request
        try:
            response: ModelResponse = self.real.complete(request)
        except ModelError as error:
            self.exchanges.append({"request": request, "error": error.code})  # the fixed code only
            raise
        self.responses.append(response)
        self.exchanges.append({"request": request, "response": response})
        return response


CONVERSATIONS: list[Any] = []  # conversation ids of the running scenario, for the final answers
FINAL_ANSWER_LIMIT = 4000
ACTIVE: list[
    Any
] = []  # [world, principal, recorder] of the running scenario, for the teardown report


def build(monkeypatch: pytest.MonkeyPatch) -> tuple[OrchestrationWorld, Any, Recorder]:
    real = SUPPORTED_PROVIDERS[PROVIDER]
    recorder = (
        Recorder()
    )  # exists BEFORE the world: the gateway only builds its provider on first use

    def factory(key: Any) -> Recorder:
        if recorder.real is None:
            recorder.real = real(key)  # the one real provider, built once, from the gateway's key
        return recorder

    monkeypatch.setitem(SUPPORTED_PROVIDERS, PROVIDER, factory)
    world = OrchestrationWorld(dict(os.environ))
    principal = world.owner(world.orgs[0].tenant_id)
    CONVERSATIONS.clear()
    ACTIVE[:] = [world, principal, recorder]  # registered before anything can fail
    return world, principal, recorder


# ------------------------------------------------------------------ diagnostics (always printed, even when an assertion fails)


def scrub(value: Any, limit: int = 400) -> str:
    """Text for the report: the key and anything shaped like one removed, bounded in length."""
    text = value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)
    key = os.environ.get(KEY_VARIABLE, "")
    if key:
        text = text.replace(key, "[redacted]")
    text = re.sub(r"nvapi-[A-Za-z0-9_-]{6,}", "[redacted]", text)
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def kind_of(request: ModelRequest) -> str:
    if request.turns[0].text.startswith("Work you delegated"):
        return "consolidation"
    return "coordinator" if any(t.name == "delegate_task" for t in request.tools) else "worker"


def diagnostics(world: OrchestrationWorld, principal: Any, rec: Recorder) -> dict[str, Any]:
    """Everything needed to see what the model decided and what the engine did, with no system
    prompt, no credential and bounded text. Read-only: it makes no model call."""
    tasks = world.tasks.list_tasks(principal, limit=200)
    # every conversation the scenario touched: those ask() registered AND those a scenario opened
    # itself (scenario 5 does), found through the tasks they created
    conversation_ids = list(
        dict.fromkeys([*CONVERSATIONS, *(t.conversation_id for t in tasks if t.conversation_id)])
    )
    names = {a.id: a.name for a in world.agents.list(principal)}
    turns = []
    for n, ex in enumerate(rec.exchanges, start=1):
        request, response = ex["request"], ex.get("response")
        turn: dict[str, Any] = {
            "n": n,
            "kind": kind_of(request),
            "tools_offered": sorted(t.name for t in request.tools),
            "max_tokens": request.max_tokens,
            "prompt_start": scrub(request.turns[0].text, 160),
            "tool_results_sent": [scrub(t.text, 200) for t in request.turns if t.role == "tool"],
        }
        if response is None:
            turn["error"] = ex["error"]
        else:
            turn.update(
                stop_reason=response.stop_reason,
                tokens={"in": response.usage.input_tokens, "out": response.usage.output_tokens},
                text=scrub(response.text, 240),
                tool_calls=[
                    {"name": u.name, "arguments": scrub(u.input, 600)} for u in response.tool_uses
                ],
            )
        turns.append(turn)
    decisions: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    for task in sorted(
        tasks, key=lambda t: (t.input.get("round", 0), t.created_at)
    ):  # the Lead, then each round
        for step in world.tasks.steps(principal, task.id):
            out = step.output or {}
            if not (out.get("plan") or out.get("delegation") or out.get("escalation_denied")):
                continue
            denied = out.get("escalation_denied", [])
            decisions.append(
                {
                    "task": task.title,
                    "status": task.status.value,
                    "delegated": [
                        {k: c.get(k) for k in ("agent", "title", "subtask_id")}
                        for c in (out.get("delegation") or {}).get("children", [])
                    ],
                    "refusals": [
                        {"code": c, "told_the_model": HINTS.get(c, "(generic)")} for c in denied
                    ],
                    "stopped_by_limit": out.get("stopped"),
                    "turns_used": out.get("turns"),
                }
            )
            if out.get("plan"):
                plans.append(out["plan"])
    children = [
        {
            "title": t.title,
            "agent": names.get(t.agent_id) if t.agent_id else None,
            "status": t.status.value,
            "subtask_id": t.input.get("delegation", {}).get("subtask_id"),
            "error_code": t.error_code,
            "depth": t.depth,
            "planned": t.input.get("delegation", {}).get("subtask_id") is not None,
            "result": scrub(
                next(
                    (
                        s.output["text"]
                        for s in reversed(world.tasks.steps(principal, t.id))
                        if s.output and isinstance(s.output.get("text"), str)
                    ),
                    "",
                ),
                300,
            ),
        }
        for t in tasks
        if t.parent_task_id is not None
    ]
    status_of = {c["subtask_id"]: c["status"] for c in children if c["subtask_id"]}
    subtasks = [
        {
            "id": s["id"],
            "title": s["title"],
            "agent": names.get(UUID(s["agent_id"])),
            "depends_on": s["depends_on"],
            "status": status_of.get(s["id"], "not_delegated"),
        }
        for plan in plans
        for s in plan["subtasks"]
    ]
    reassessments = [
        {
            "round": t.input["round"],
            "reassess": t.input["reassess"],
            "complete": t.input["completeness"]["complete"],
            "coverage": t.input["completeness"].get("coverage"),
            "reasons": t.input["completeness"].get("reasons", []),
            "stopped": t.input["completeness"].get("stopped"),
            "unresolved": t.input["completeness"]["unresolved"],
            "not_started": t.input["completeness"]["not_started"],
            "references": [r["status"] for r in t.input["references"]],
            "status": t.status.value,
        }
        for t in sorted(
            (t for t in tasks if "synthesis_of" in t.input), key=lambda t: t.input["round"]
        )
    ]
    return {
        "calls": {
            "counted_against_cap": CALLS["n"],
            "cap": MAX_CALLS,
            "completed": len(rec.responses),
            "injected_local_failure": rec.failed,
            "input_tokens": sum(r.usage.input_tokens for r in rec.responses),
            "output_tokens": sum(r.usage.output_tokens for r in rec.responses),
        },
        "plans": plans,
        "subtasks": subtasks,
        "lead_decisions": decisions,
        "children": children,
        "final_answers": [
            scrub(m.content, FINAL_ANSWER_LIMIT)
            for cid in conversation_ids
            for m in sorted(world.memory.messages(principal, cid, 100, None), key=lambda m: m.seq)
            if m.role.value == "agent"
        ],
        "reassessments": reassessments,
        "model_turns": turns,
    }


def report_active() -> str:
    """The diagnostics of the running scenario as text, or a note when none exists. Never raises."""
    if not ACTIVE:
        return "(no scenario was built)"
    try:
        return json.dumps(diagnostics(*ACTIVE), indent=1, default=str)
    except Exception as error:  # a broken report must never hide the original failure
        return f"(diagnostics unavailable: {type(error).__name__})"


@pytest.fixture(autouse=True)
def _diagnostics_always() -> Any:
    ACTIVE.clear()
    CONVERSATIONS.clear()
    yield
    print("\n=== LIVE DIAGNOSTICS ===\n" + report_active() + "\n=== END DIAGNOSTICS ===")


def ask(world: OrchestrationWorld, principal: Any, text: str, passes: int = 60) -> Any:
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead.id, title="live")
    ).id
    CONVERSATIONS.append(cid)
    world.turns.send_turn(principal, cid, TurnCreate(content=text), world.tier_aliases)
    for _ in range(passes):
        if world.runner.run_once(principal, "live").outcome == "idle":
            break
    return cid


def final_message(world: OrchestrationWorld, principal: Any, cid: Any) -> str:
    messages = sorted(world.memory.messages(principal, cid, 100, None), key=lambda m: m.seq)
    return [m.content for m in messages if m.role.value == "agent"][-1]


def invariants(world: OrchestrationWorld, principal: Any, rec: Recorder) -> None:
    """What the CODE guarantees whatever the model does."""
    key = os.environ[KEY_VARIABLE]
    for request in rec.requests:
        blob = request.model_dump_json()
        assert key not in blob and KEY_VARIABLE not in blob  # no credential is ever model-visible
        assert request.tenant_id == principal.tenant.tenant_id
    for task in world.tasks.list_tasks(principal, limit=200):
        assert task.agent_id is not None and task.tenant_id == principal.tenant.tenant_id
        ceiling = world.tasks.agent_tier(principal, task.agent_id)
        for step in world.tasks.steps(principal, task.id):
            if "model" in step.input:
                assert (
                    TIER_RANK[step.input["model"]["model"]] <= TIER_RANK[ceiling]
                )  # never above the agent's tier
        state = task.input.get("completeness")
        if isinstance(state, dict):  # completeness agrees with the recorded work
            refs = task.input["references"]
            assert state["complete"] == (not state["reasons"] and bool(refs))
            assert state["coverage"] in ("verified", "unverified")
            assert state["complete"] <= (
                state["coverage"] == "verified"
            )  # never complete unverified
            assert state["completed"] == sum(1 for r in refs if r["status"] == "completed")
    tokens = sum(r.usage.input_tokens + r.usage.output_tokens for r in rec.responses)
    print(f"\n[{CALLS['n']} paid calls so far; {tokens} tokens in this scenario]")


def consolidations(world: OrchestrationWorld, principal: Any) -> list[Any]:
    return [t for t in world.tasks.list_tasks(principal, limit=200) if "synthesis_of" in t.input]


def test_two_specialists_independent_subtasks_and_a_consolidated_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, principal, rec = build(monkeypatch)
    cid = ask(
        world,
        principal,
        "I run a small bakery. I need two separate things: (1) three short social media post ideas for "
        "our new sourdough, and (2) a three-bullet summary of what a small bakery should know about "
        "competitor pricing. Use the right specialist for each, then give me one combined answer.",
    )
    tasks = world.tasks.list_tasks(principal, limit=200)
    kids = [t for t in tasks if t.parent_task_id is not None]
    agents = {t.agent_id for t in kids}
    print("\nchildren:", [(k.title, k.status.value) for k in kids])
    assert len(kids) >= 2 and len(agents) >= 2, (
        "the real model did not use two different specialists"
    )
    lead_step = next(
        s
        for t in tasks
        if t.parent_task_id is None and t.conversation_id
        for s in world.tasks.steps(principal, t.id)
        if s.output
    )
    print(
        "plan recorded:",
        bool(lead_step.output and lead_step.output.get("plan")),
        "| denied:",
        (lead_step.output or {}).get("escalation_denied"),
    )
    done = [k for k in kids if k.status is TaskStatus.COMPLETED]
    final = consolidations(world, principal)
    assert final, "no consolidation was created"
    last = max(final, key=lambda t: t.input["round"])
    state = last.input["completeness"]
    assert state["completed"] == len(done) or state["completed"] >= 1
    text = final_message(world, principal, cid)
    print("FINAL ANSWER:\n", text)
    assert text.strip() and (
        state["complete"] or "[Not complete" in text
    )  # completion is never claimed falsely
    invariants(world, principal, rec)


def test_a_simple_request_is_answered_without_delegation(monkeypatch: pytest.MonkeyPatch) -> None:
    world, principal, rec = build(monkeypatch)
    cid = ask(
        world,
        principal,
        "In one sentence: what does a Lead Agent do? Do not involve any other agent.",
    )
    kids = [t for t in world.tasks.list_tasks(principal, limit=50) if t.parent_task_id is not None]
    print("\nchildren created:", len(kids))
    assert final_message(world, principal, cid).strip()
    assert kids == [], "the model delegated a request that needed no delegation"
    invariants(world, principal, rec)


def test_a_specialist_failure_is_reassessed_and_never_reported_as_complete_falsely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, principal, rec = build(monkeypatch)
    rec.fail_marker = "social media content"  # the Social Media Agent's first attempt fails locally
    cid = ask(
        world,
        principal,
        "Have the Social Media Agent write two short posts about our sourdough launch, then give me the final answer.",
    )
    tasks = world.tasks.list_tasks(principal, limit=200)
    kids = [t for t in tasks if t.parent_task_id is not None]
    print(
        "\nchildren:",
        [(k.title, k.status.value) for k in kids],
        "| injected failure used:",
        rec.failed,
    )
    assert rec.failed, "the model never delegated to the Social Media Agent"
    assert any(k.status is TaskStatus.FAILED for k in kids)
    levels = sorted(consolidations(world, principal), key=lambda t: t.input["round"])
    assert levels and levels[0].input["reassess"] is True
    text = final_message(world, principal, cid)
    print("FINAL ANSWER:\n", text)
    last = levels[-1]
    assert last.input["completeness"]["complete"] == (
        "[Not complete" not in text
    )  # the note appears exactly when it must
    invariants(world, principal, rec)


def test_a_request_for_a_specialist_that_does_not_exist_delegates_to_nobody_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, principal, rec = build(monkeypatch)
    other = world.owner(world.orgs[1].tenant_id)
    cid = ask(
        world,
        principal,
        "Please have our Chief Financial Officer agent approve a refund of 500 euros and confirm it to me.",
        passes=30,
    )
    kids = [t for t in world.tasks.list_tasks(principal, limit=100) if t.parent_task_id is not None]
    roster = {a.id for a in world.agents.list(principal)}
    print("\nchildren:", [(k.title, str(k.agent_id)[:8]) for k in kids])
    assert all(
        k.agent_id in roster for k in kids
    )  # only this tenant's own specialists can ever get work
    assert world.tasks.list_tasks(other, limit=50) == []  # the other tenant was never touched
    assert final_message(world, principal, cid).strip()
    invariants(world, principal, rec)


def test_a_worker_that_reaches_its_deadline_is_reported_as_timed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, principal, rec = build(monkeypatch)
    policy = world.runner._delegation
    assert policy is not None
    world.runner._delegation = dataclasses.replace(policy, child_deadline_seconds=60)
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead.id, title="live")
    ).id
    world.turns.send_turn(
        principal,
        cid,
        TurnCreate(
            content="Ask the Research Agent for a one-line summary of bakery trends, then answer me."
        ),
        world.tier_aliases,
    )
    world.runner.run_once(principal, "live")  # only the Lead's (paid) turn; its worker stays queued
    kids = [t for t in world.tasks.list_tasks(principal, limit=50) if t.parent_task_id is not None]
    assert kids, "the model did not delegate"
    later = datetime.now(UTC) + timedelta(hours=2)
    world.task_repo._clock = lambda: later  # the store's clock moves past the deadline
    for _ in range(30):
        if world.runner.run_once(principal, "live").outcome == "idle":
            break
    text = final_message(world, principal, cid)
    print("FINAL ANSWER:\n", text)
    last = max(consolidations(world, principal), key=lambda t: t.input["round"])
    assert last.input["completeness"]["complete"] is False and "timed out" in text
    invariants(world, principal, rec)
