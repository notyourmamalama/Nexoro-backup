"""LIVE smoke test: a real model, through the real gateway, delegates to a specialist and the Lead
consolidates the persisted result. Skipped unless a provider key and model are configured in the
environment (NVIDIA_API_KEY + NEXORO_LIVE_MODEL, or the provider chosen by NEXORO_LIVE_PROVIDER).
It prints no credential. Run: pytest tests/test_delegation_live.py -s"""

import os

import pytest

from app.memory.models import ConversationCreate, TurnCreate
from app.tasks.models import TaskStatus
from tests.orchestration_world import PROVIDER_KEYS, OrchestrationWorld

provider = os.environ.get("NEXORO_LIVE_PROVIDER", "nvidia").strip().lower()
CONFIGURED = bool(
    os.environ.get(PROVIDER_KEYS.get(provider, ""), "") and os.environ.get("NEXORO_LIVE_MODEL")
)

pytestmark = pytest.mark.skipif(
    not CONFIGURED, reason="no real provider key/model configured: live test not run"
)


def test_a_real_model_delegates_and_the_lead_consolidates() -> None:
    world = OrchestrationWorld(dict(os.environ))
    principal = world.owner(world.orgs[0].tenant_id)
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead.id, title="live")
    ).id
    ask = (
        "Please have your Research Agent write a three-bullet summary of what a small bakery "
        "should know about competitor pricing, then give me the final answer."
    )
    world.turns.send_turn(principal, cid, TurnCreate(content=ask), world.tier_aliases)
    for _ in range(40):
        if world.runner.run_once(principal, "live").outcome == "idle":
            break
    tasks = world.tasks.list_tasks(principal, limit=100)
    kids = [t for t in tasks if t.parent_task_id is not None]
    assert kids, "the real model did not delegate (inspect the Lead's reply)"
    assert all(k.status in (TaskStatus.COMPLETED, TaskStatus.FAILED) for k in kids)
    done = next(k for k in kids if k.status is TaskStatus.COMPLETED)
    out = world.tasks.steps(principal, done.id)[0].output
    assert out is not None and str(out["text"]).strip()
    replies = [
        m
        for m in sorted(world.memory.messages(principal, cid, 100, None), key=lambda m: m.seq)
        if m.role.value == "agent"
    ]
    assert len(replies) >= 2 and replies[-1].content.strip()
    print("\nLEAD FINAL ANSWER:\n", replies[-1].content)
