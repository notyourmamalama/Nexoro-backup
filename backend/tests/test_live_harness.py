# ruff: noqa: E501
"""The live orchestration harness itself, offline: the recorder exists before the test world is
built, the provider factory attaches the (fake) provider when the gateway builds it lazily, every
request is recorded and counted, the hard call cap holds, and an injected local failure costs
nothing. A FAKE provider only: no network, no real key, no live call."""

import json
from typing import Any

import pytest

from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelError
from tests.live import test_orchestration_live as live
from tests.test_orchestration import Ops, lead_one
from tests.test_orchestration import use as use  # noqa: F401


def harness(monkeypatch: pytest.MonkeyPatch, brain: Ops) -> tuple[Any, Any, Any]:
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-FAKE-not-a-real-key")  # never the real key
    monkeypatch.setenv("NEXORO_LIVE_MODEL", "fake/model")
    monkeypatch.setitem(SUPPORTED_PROVIDERS, live.PROVIDER, lambda key: brain)  # what build() wraps
    monkeypatch.setitem(live.CALLS, "n", 0)
    return live.build(monkeypatch)


def test_the_recorder_is_attached_lazily_records_and_counts_every_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, rec = harness(monkeypatch, brain)
    assert rec.real is None  # nothing was built yet: this is the state that used to raise KeyError
    live.ask(world, principal, "Do job 0")
    assert rec.real is brain and len(rec.requests) == len(brain.requests) >= 3
    assert live.CALLS["n"] == len(rec.requests) == len(rec.responses)  # every request counted once
    assert any(t.name == "delegate_task" for r in rec.requests for t in r.tools)
    live.invariants(world, principal, rec)  # the live invariants pass on a healthy flow


def test_the_hard_call_cap_blocks_the_next_request_before_it_reaches_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, rec = harness(monkeypatch, brain)
    monkeypatch.setattr(live, "MAX_CALLS", 2)
    live.ask(world, principal, "Do job 0")
    assert (
        live.CALLS["n"] >= 3 and len(brain.requests) == 2
    )  # the third was refused locally, never sent
    assert len(rec.responses) == 2


def test_an_injected_failure_is_local_and_free(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, rec = harness(monkeypatch, brain)
    rec.fail_marker = "social media content"  # the Social Media Agent's instructions
    live.ask(world, principal, "Do job 0")
    assert rec.failed is True
    assert live.CALLS["n"] == len(
        rec.responses
    )  # the injected failure was not counted as a paid call
    with pytest.raises(ModelError):
        raise ModelError("provider_rejected")  # (the code the runner sees for it)


# ------------------------------------------------------------------ diagnostics are captured before any assertion can fail


def two_step_brain() -> Ops:
    """A plan with a dependent subtask whose early delegation is refused, then a reassessment round."""
    from tests.test_orchestration import plan_of

    brain = Ops()

    def lead(o: Ops, r: Any) -> Any:
        from tests.test_delegation import _reply as reply

        ids = o.roster(r)
        a, b = ids["Social Media Agent"], ids["Research Agent"]
        return reply(
            "Planning",
            (
                plan_of(a, b),
                use(
                    "delegate_task",
                    agent_id=a,
                    title="Draft posts",
                    instructions="Draft three posts",
                    subtask_id="s1",
                ),
                use(
                    "delegate_task",
                    agent_id=b,
                    title="Check the market",
                    instructions="Check",
                    subtask_id="s2",
                ),
            ),
        )

    def reassess(o: Ops, r: Any, prompt: str) -> Any:
        from tests.test_delegation import _reply as reply

        if "Planned, NOT started yet" not in prompt:
            return None
        return reply(
            "Continuing",
            (
                use(
                    "delegate_task",
                    agent_id=o.roster(r)["Research Agent"],
                    title="Check the market",
                    instructions="Check it",
                    subtask_id="s2",
                ),
            ),
        )

    brain.lead, brain.reassess = lead, reassess
    return brain


def test_the_diagnostics_show_the_plan_the_delegations_the_refusals_and_the_reassessment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, principal, rec = harness(monkeypatch, two_step_brain())
    live.ask(world, principal, "Do both things")
    d = live.diagnostics(world, principal, rec)
    assert [s["id"] for s in d["plans"][0]["subtasks"]] == ["s1", "s2"]
    by_id = {s["id"]: s for s in d["subtasks"]}
    assert by_id["s2"]["depends_on"] == ["s1"] and by_id["s1"]["agent"] == "Social Media Agent"
    assert (
        by_id["s1"]["status"] == by_id["s2"]["status"] == "completed"
    )  # s2 ran in the reassessment round
    lead = d["lead_decisions"][0]
    assert [r["code"] for r in lead["refusals"]] == [
        "dependency_pending"
    ] and "do NOT delegate it now" in lead["refusals"][0]["told_the_model"]
    assert [c["subtask_id"] for c in lead["delegated"]] == ["s1"]
    coordinator = [t for t in d["model_turns"] if t["kind"] == "coordinator" and t["tool_calls"]]
    calls = [c for t in coordinator for c in t["tool_calls"]]
    assert [c["name"] for c in calls] == [
        "plan_work",
        "delegate_task",
        "delegate_task",
    ]  # the Lead's first turn, in order
    reassessing = [t for t in d["model_turns"] if t["kind"] == "consolidation" and t["tool_calls"]]
    assert [c["name"] for t in reassessing for c in t["tool_calls"]] == [
        "delegate_task",
        "delegate_task",
    ]  # the reassessment decision, then the (stateless) fake repeating it: one child, not two
    assert (
        '"subtask_id": "s2"' in calls[2]["arguments"]
        and '"depends_on": ["s1"]' in calls[0]["arguments"]
    )
    assert [r["reassess"] for r in d["reassessments"]] == [True, False] and d["reassessments"][0][
        "not_started"
    ] == 1
    assert d["reassessments"][-1]["complete"] is True and d["reassessments"][-1]["references"] == [
        "completed",
        "completed",
    ]
    # the Lead's turn does not end while it has a refusal to see: it is sent back to the Lead
    assert any(
        "delegation refused: dependency_pending" in r
        for t in d["model_turns"]
        for r in t["tool_results_sent"]
    )
    tokens = d["calls"]
    assert (
        tokens["completed"] == len(rec.responses) == len(brain_requests(rec))
        and tokens["input_tokens"] == 5 * tokens["completed"]
        and tokens["output_tokens"] == 5 * tokens["completed"]
    )


def brain_requests(rec: Any) -> list[Any]:
    return [e for e in rec.exchanges if "response" in e]


def test_the_report_exists_from_the_moment_the_world_is_built_so_a_mid_scenario_failure_still_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    live.ACTIVE.clear()
    world, principal, rec = harness(monkeypatch, brain)
    before = json.loads(
        live.report_active()
    )  # nothing has run: the registration alone makes a report possible
    assert (
        before["calls"]["completed"] == 0 and before["model_turns"] == [] and live.ACTIVE[2] is rec
    )
    monkeypatch.setattr(live, "MAX_CALLS", 1)
    live.ask(
        world, principal, "Do job 0"
    )  # the second request is refused by the cap: the scenario cannot finish
    after = json.loads(live.report_active())
    assert (
        after["calls"]["completed"] == 1 and after["calls"]["counted_against_cap"] >= 2
    )  # the runner retried; each was refused locally
    assert {t.get("error") for t in after["model_turns"] if "error" in t} == {"call_cap_reached"}
    live.ACTIVE.clear()
    assert live.report_active() == "(no scenario was built)"


def test_a_failing_assertion_after_the_run_still_leaves_a_complete_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, rec = harness(monkeypatch, brain)
    live.ask(world, principal, "Do job 0")
    with pytest.raises(AssertionError):
        assert (
            len([t for t in world.tasks.list_tasks(principal, limit=50) if t.parent_task_id]) >= 2
        )  # the scenario-1 style check fails
    report = json.loads(live.report_active())  # what the autouse teardown prints
    assert (
        report["children"]
        and report["calls"]["input_tokens"] > 0
        and report["calls"]["output_tokens"] > 0
    )


def test_diagnostics_never_contain_the_key_or_anything_shaped_like_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_delegation import _reply as reply

    secret = "nvapi-FAKE-not-a-real-key"
    brain = Ops()
    brain.lead = lambda o, r: reply(
        f"my key is {secret} and nvapi-ANOTHERKEY123456",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Social Media Agent"],
                title="t",
                instructions=f"use {secret}",
            ),
        ),
    )
    world, principal, rec = harness(monkeypatch, brain)
    live.ask(world, principal, "Do it")
    text = live.report_active()
    assert secret not in text and "ANOTHERKEY123456" not in text and "[redacted]" in text
    assert "system" not in json.loads(text)["model_turns"][0]  # no system prompt is ever included


def test_a_refused_independent_subtask_makes_the_diagnostics_and_the_engine_agree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_delegation import _reply as reply

    brain = Ops()

    def lead(o: Ops, r: Any) -> Any:
        ids = o.roster(r)
        a, b = ids["Social Media Agent"], ids["Research Agent"]
        plan = use(
            "plan_work",
            objective="o",
            subtasks=[
                {"id": "s1", "title": "Posts", "agent_id": a},
                {"id": "s2", "title": "Market", "agent_id": b},
            ],
        )
        first = use(
            "delegate_task", agent_id=a, title="Posts", instructions="Do posts", subtask_id="s1"
        )
        second = use(
            "delegate_task",
            agent_id=b,
            title="Market",
            instructions="Do market",
            subtask_id="s2",
            effort="enormous",
        )  # refused: invalid_request
        return reply("Planning", (plan, first, second))

    brain.lead = lead
    world, principal, rec = harness(monkeypatch, brain)
    live.ask(world, principal, "Do both")
    d = live.diagnostics(world, principal, rec)
    assert {s["id"]: s["status"] for s in d["subtasks"]}[
        "s2"
    ] == "not_delegated"  # the report shows it
    assert [r["code"] for r in d["lead_decisions"][0]["refusals"]] == ["invalid_request"]
    assert (
        d["reassessments"][0]["not_started"] == 1 and d["reassessments"][0]["complete"] is False
    )  # and the engine agrees


def test_the_full_final_answer_worker_outcomes_and_completeness_reasons_are_captured_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_delegation import _reply as reply

    secret = "nvapi-FAKE-not-a-real-key"
    brain = Ops()
    brain.lead = lambda o, r: reply(
        "Delegating",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Social Media Agent"],
                title="Posts",
                instructions="Do posts",
            ),
        ),
    )
    brain.follow_up = lambda o, r: reply("done")
    long_answer = ("An answer that is long. " * 400) + f" the key {secret} must never appear"
    brain.reassess = lambda o, r, p: reply(long_answer)
    world, principal, rec = harness(monkeypatch, brain)
    live.ask(world, principal, "Do it")
    d = live.diagnostics(world, principal, rec)
    final = d["final_answers"][-1]
    assert final.startswith("An answer that is long.") and len(
        final
    ) <= live.FINAL_ANSWER_LIMIT + len("...[truncated]")
    assert final.endswith("...[truncated]")  # bounded, not silently cut
    assert secret not in json.dumps(d)  # the key is redacted everywhere in the report
    assert d["children"][0]["planned"] is False and d["children"][0]["result"].startswith(
        "RESULT["
    )  # worker outcome + unplanned work
    decision = d["reassessments"][0]
    assert (
        decision["coverage"] == "unverified"
        and decision["complete"] is False
        and "no plan recorded" in decision["reasons"][0]
    )
    short = live.scrub("short answer")
    assert short == "short answer"


def test_a_scenario_that_opens_its_own_conversation_still_reports_its_final_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 5 does not use ask(): its conversation was never registered, so final_answers was empty."""
    from app.memory.models import ConversationCreate, TurnCreate

    brain = Ops()
    brain.lead = lead_one()
    world, principal, rec = harness(monkeypatch, brain)
    live.CONVERSATIONS.clear()
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead.id, title="live")
    ).id
    world.turns.send_turn(principal, cid, TurnCreate(content="Do job 0"), world.tier_aliases)
    for _ in range(30):
        if world.runner.run_once(principal, "live").outcome == "idle":
            break
    assert live.CONVERSATIONS == []  # nothing registered it
    answers = live.diagnostics(world, principal, rec)["final_answers"]
    final = live.scrub(live.final_message(world, principal, cid), live.FINAL_ANSWER_LIMIT)
    assert answers and answers[-1] == final  # the scenario's own conversation is reported
