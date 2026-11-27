# ruff: noqa: E501
"""Persistent agent state (offline): the three context layers, continuity across tasks, retries,
delegation and model changes, handover checkpoints and their safety. In-memory stores; the SQL is
reviewed in ``test_continuity_sql.py``."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.agents.models import AgentUpdate, AgentVersionCreate
from app.agents.service import AgentService
from app.continuity.models import HandoverState, StepRef
from app.continuity.repository import InMemoryRepository as InMemoryHandovers
from app.continuity.service import AgentStateService, HandoverService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.execution.runner import TaskRunner
from app.knowledge.repository import InMemoryRepository as InMemoryKnowledge
from app.knowledge.retrieval import ContextBuilder
from app.memory.models import MemoryCategory, MemoryCreate, SourceKind, Verification
from app.skills.errors import ConflictError
from app.tasks.models import TaskCancel, TaskCreate, TaskStatus
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_task_runner import HOOKS, SEARCH, TWO_STEPS, Rig
from tests.test_tasks import OWNER, OWNER_B, VIEWER, Env, delegate, running_parent


class Lab:
    def __init__(self, max_chars: int | None = None) -> None:
        self.env = Env()
        e = self.env
        e.w.app.state.agent_repository = e.agents
        e.w.app.state.task_repository = e.repo
        self.knowledge = InMemoryKnowledge(e.clock.now)
        self.notes = InMemoryHandovers(e.clock.now)
        kwargs: dict[str, Any] = {"max_chars": max_chars} if max_chars else {}
        self.builder = ContextBuilder(
            e.memory_repo, self.knowledge, e.repo, handovers=self.notes, **kwargs
        )
        self.svc = TaskService(e.repo, e.agents, e.skills, e.memory, self.builder)
        e.svc = self.svc
        self.handovers = HandoverService(self.notes, e.repo)
        self.state = AgentStateService(e.memory, e.repo)
        self.agents = AgentService(e.agents)
        e.w.app.state.handover_repository = self.notes

    def fact(self, key: str, text: str, who: Any = OWNER) -> Any:
        return self.env.memory.create_memory(
            who,
            MemoryCreate(
                category=MemoryCategory.BUSINESS,
                fact_key=key,
                content=text,
                source_kind=SourceKind.USER_STATED,
            ),
        )

    def task(self, title: str = "Handle refund request", **kw: Any) -> Any:
        return self.svc.create(OWNER, TaskCreate(title=title, **kw))

    def context(self, task_id: Any, who: Any = OWNER) -> Any:
        return self.svc.resolve(who, task_id)


@pytest.fixture
def lab() -> Lab:
    return Lab()


# ---------------------------------------------------------------------------- A: static identity


def test_identity_comes_from_the_pinned_published_version_and_not_the_agents_draft(
    lab: Lab,
) -> None:
    agent = lab.env.agent()
    first = lab.task(agent_id=agent)
    lab.agents.create_version(
        OWNER, agent, AgentVersionCreate(instructions="new rules", publish=True)
    )
    lab.agents.update(
        OWNER,
        agent,
        AgentUpdate(instructions="edited draft"),
    )
    second = lab.task(agent_id=agent)
    old, new = lab.context(first.id), lab.context(second.id)
    assert old.knowledge.identity.version == 1 and old.knowledge.identity.instructions == "work"
    assert (
        new.knowledge.identity.version == 2 and new.knowledge.identity.instructions == "new rules"
    )
    identity = old.knowledge.identity
    assert identity.source_ref == f"agent:{agent}:v1" and identity.trust == "published_identity"
    assert identity.instructions == old.agent.instructions  # one source: the pinned version
    assert (
        lab.context(lab.task().id).knowledge.identity is None
    )  # a task without an agent has no identity


def test_running_a_task_changes_no_published_version(lab: Lab) -> None:
    agent = lab.env.agent()
    task = lab.task(agent_id=agent, steps=[{"title": "a"}])
    lab.env.svc.claim(OWNER, "w1")
    lab.state.record_decision(
        OWNER, task.id, key="tone", decision="Use formal tone", rationale="Customer asked"
    )
    lab.handovers.record(OWNER, task.id, HandoverState(objective="x"))
    assert [v.instructions for v in lab.agents.list_versions(OWNER, agent)] == [
        "work"
    ]  # state is elsewhere


# ---------------------------------------------------------------------------- B: persistent state


def test_decisions_persist_across_tasks_as_unverified_claims_with_provenance(lab: Lab) -> None:
    agent = lab.env.agent()
    one = lab.task("Plan the refund workflow", agent_id=agent)
    saved = lab.state.record_decision(
        OWNER,
        one.id,
        key="refund_workflow",
        decision="Escalate refunds above 100 euro",
        rationale="Owner approval is needed",
        evidence=("message:abc",),
    )
    assert (
        saved.verification is Verification.UNVERIFIED
        and saved.source_kind is SourceKind.AGENT_INFERRED
    )
    assert (
        saved.fact_key == "decision.refund_workflow"
        and saved.source_ref == f"task:{one.id}@agent:{agent}:v1"
    )
    two = lab.task("Process a refund above the limit", agent_id=agent)  # a separate task, later
    package = lab.context(two.id).knowledge
    assert [i.ref for i in package.unverified] == [f"memory:{saved.id}"] and package.facts == []
    item = package.unverified[0]
    assert (
        item.trust == "unverified_claim"
        and item.source_ref == saved.source_ref
        and "Escalate refunds" in item.text
        and "Owner approval" in item.text
    )
    assert "no_verified_facts" in package.uncertainty  # the agent's own conclusion is not knowledge


def test_an_agent_inference_can_never_become_verified_by_itself(lab: Lab) -> None:
    task = lab.task(agent_id=lab.env.agent())
    with pytest.raises(ValidationError):
        MemoryCreate(
            category=MemoryCategory.BUSINESS,
            fact_key="x",
            content="y",
            source_kind=SourceKind.AGENT_INFERRED,
            verification=Verification.VERIFIED,
        )
    learned = lab.state.record_learning(
        OWNER,
        task.id,
        key="greeting",
        learning="Customers reply faster to short greetings",
        evidence=("task:" + str(task.id),),
    )
    assert (
        learned.verification is Verification.UNVERIFIED and learned.fact_key == "learning.greeting"
    )
    with pytest.raises(ValueError, match="evidence"):
        lab.state.record_learning(OWNER, task.id, key="g2", learning="unsupported", evidence=())
    no_agent = lab.task()
    with pytest.raises(ConflictError):
        lab.state.record_decision(
            OWNER, no_agent.id, key="k", decision="d", rationale="r"
        )  # nothing pinned: nothing persists
    with pytest.raises(TenantNotFoundError):
        lab.state.record_decision(OWNER_B, task.id, key="k", decision="d", rationale="r")


def test_a_decision_that_contradicts_a_verified_fact_is_a_flagged_conflict_not_an_overwrite(
    lab: Lab,
) -> None:
    fact = lab.fact("decision.refund_limit", "Refund limit is 50 euro")
    task = lab.task("Refund limit review", agent_id=lab.env.agent())
    lab.state.record_decision(
        OWNER,
        task.id,
        key="refund_limit",
        decision="Raise the refund limit to 500 euro",
        rationale="Seems reasonable",
    )
    package = lab.context(task.id).knowledge
    assert [f.text for f in package.facts] == ["Refund limit is 50 euro"] and package.facts[
        0
    ].trust == "verified_fact"
    assert (
        package.conflicts
        and package.conflicts[0].verified_ref == f"memory:{fact.id}"
        and "conflicting_claims" in package.uncertainty
    )


def test_relevant_context_is_retrieved_not_everything_that_is_stored(lab: Lab) -> None:
    for i in range(40):
        lab.fact(f"noise_{i}", f"Unrelated gardening note number {i}")
    lab.fact("refund_policy", "Refunds are possible within 30 days")
    lab.fact("shipping", "Shipping takes three days")
    task = lab.task("Answer a refunds question", agent_id=lab.env.agent())
    package = lab.context(task.id).knowledge
    assert [f.text for f in package.facts] == ["Refunds are possible within 30 days"]
    shown = package.facts + package.unverified + package.work + package.history + package.documents
    assert len(shown) < 5 and package.budget.used_chars == sum(len(i.text) for i in shown)


def test_trust_labels_timestamps_and_references_survive_assembly(lab: Lab) -> None:
    lab.fact("refund_policy", "Refunds are possible within 30 days")
    agent = lab.env.agent()
    task = lab.task("Refunds question", agent_id=agent, steps=[{"title": "look up"}])
    lab.env.svc.claim(OWNER, "w1")
    step = lab.env.svc.steps(OWNER, task.id)[0]
    lab.env.svc.start_step(OWNER, task.id, step.id, attempt=1, worker="w1")
    lab.env.svc.complete_step(
        OWNER,
        task.id,
        step.id,
        attempt=1,
        worker="w1",
        output={"result": {"snippet": "customer text"}},
    )
    package = lab.context(task.id).knowledge
    kinds = {i.kind: i for i in package.facts + package.work}
    assert kinds["memory"].trust == "verified_fact" and kinds["step"].trust == "tool_result"
    assert kinds["step"].ref == f"step:{step.id}" and kinds["step"].source_ref == f"task:{task.id}"
    assert all(i.timestamp is not None for i in package.facts + package.work)
    assert package.document_policy == "data_only"


def test_secrets_are_refused_in_stored_state_and_redacted_in_shown_results(lab: Lab) -> None:
    agent = lab.env.agent()
    task = lab.task("Check mail", agent_id=agent, steps=[{"title": "call"}])
    secret = "Bearer abcdefghijklmnopqrstuvwxyz0123456789"
    with pytest.raises(ValueError, match="secret"):
        lab.state.record_decision(OWNER, task.id, key="k", decision=f"use {secret}", rationale="r")
    with pytest.raises(ValidationError):
        HandoverState(objective="password: hunter2hunter2")
    lab.env.svc.claim(OWNER, "w1")
    step = lab.env.svc.steps(OWNER, task.id)[0]
    lab.env.svc.start_step(OWNER, task.id, step.id, attempt=1, worker="w1")
    lab.env.svc.complete_step(
        OWNER, task.id, step.id, attempt=1, worker="w1", output={"header": secret}
    )
    shown = " ".join(i.text for i in lab.context(task.id).knowledge.work)
    assert "abcdefghijkl" not in shown and "[redacted]" in shown


# ---------------------------------------------------------------------------- budgets


def test_budgets_bound_the_package_and_report_what_was_left_out() -> None:
    lab = Lab(max_chars=500)
    agent = lab.env.agent()
    task = lab.task(
        "Summarise results", agent_id=agent, steps=[{"title": f"s{i}"} for i in range(6)]
    )
    lab.env.svc.claim(OWNER, "w1")
    for step in lab.env.svc.steps(OWNER, task.id):
        lab.env.svc.start_step(OWNER, task.id, step.id, attempt=1, worker="w1")
        lab.env.svc.complete_step(
            OWNER, task.id, step.id, attempt=1, worker="w1", output={"data": "x" * 400}
        )
    package = lab.context(task.id).knowledge
    assert (
        package.budget.truncated
        and package.budget.omitted_items > 0
        and "context_truncated" in package.uncertainty
    )
    assert package.budget.used_chars <= 500 and len(package.work) < 6
    assert all(len(i.text) <= 500 for i in package.work)
    assert package.identity is not None  # identity is configuration: never dropped by the budget


# ---------------------------------------------------------------------------- continuity: retries and handover


def test_a_retry_keeps_the_pinned_version_and_resumes_from_the_recorded_state(lab: Lab) -> None:
    agent = lab.env.agent()
    task = lab.task(
        "Two part job",
        agent_id=agent,
        max_attempts=3,
        steps=[{"title": "first"}, {"title": "second"}],
    )
    claimed = lab.env.svc.claim(OWNER, "w1")
    assert claimed is not None
    one, two = lab.env.svc.steps(OWNER, task.id)
    lab.env.svc.start_step(OWNER, task.id, one.id, attempt=1, worker="w1")
    lab.env.svc.complete_step(OWNER, task.id, one.id, attempt=1, worker="w1", output={"ok": 1})
    note = lab.handovers.checkpoint(OWNER, task.id, "provider_unavailable")
    lab.env.svc.fail(
        OWNER, task.id, attempt=1, worker="w1", error_code="provider_unavailable", error_message="m"
    )
    lab.agents.create_version(OWNER, agent, AgentVersionCreate(instructions="v2", publish=True))
    lab.env.clock.advance(seconds=31)
    again = lab.env.svc.claim(OWNER, "w2")
    assert again is not None and again.attempts == 2 and again.agent_version == 1
    context = lab.context(task.id)
    assert context.knowledge.identity.version == 1  # the original pin, whatever is published now
    state = note.state
    assert [c.step_id for c in state.completed] == [one.id] and state.remaining == ["second"]
    assert state.next_action == "Resume at step 2: second" and state.uncertainties == [
        "The last attempt ended with provider_unavailable"
    ]
    handover = next(i for i in context.knowledge.work if i.kind == "handover")
    assert (
        handover.trust == "working_record"
        and "Resume at step 2" in handover.text
        and handover.source_ref == f"task:{task.id}@agent:{agent}:v1"
    )
    assert any(
        i.kind == "step" and i.ref == f"step:{one.id}" for i in context.knowledge.work
    )  # the authoritative result is shown too
    assert two.id not in {c.step_id for c in state.completed}


def test_a_failed_attempt_leaves_a_derived_checkpoint_through_the_runner() -> None:
    HOOKS.clear()
    rig = Rig()
    notes = InMemoryHandovers(rig.env.clock.now)
    handovers = HandoverService(notes, rig.env.task_repo)
    runner = TaskRunner(rig.tasks, rig.executor, rig.sandbox, handovers)
    task = rig.task(
        TWO_STEPS(rig), scope=[SEARCH]
    )  # the second step needs a tool outside the scope
    from tests.test_connectors import OWNER as RIG_OWNER

    report = runner.run_once(RIG_OWNER, "w1")
    assert report.outcome == "failed" and report.task_id == task.id
    saved = notes.latest(RIG_OWNER, task.id)
    assert (
        saved is not None
        and saved.source == "derived"
        and saved.attempt == 1
        and saved.agent_version == 1
    )
    assert len(saved.state.completed) == 1 and saved.state.remaining == ["s1"]
    assert saved.state.uncertainties == [f"The last attempt ended with {report.error_code}"]
    assert (
        rig.tasks.get(RIG_OWNER, task.id).status is TaskStatus.FAILED
    )  # the checkpoint changed nothing about the ending
    plain = TaskRunner(
        rig.tasks, rig.executor, rig.sandbox
    )  # without the service nothing is written and nothing breaks
    rig.task(TWO_STEPS(rig), scope=[SEARCH])
    assert (
        plain.run_once(RIG_OWNER, "w2").outcome == "failed"
        and len(notes.list(RIG_OWNER, task.id, 10)) == 1
    )


def test_a_recorded_handover_keeps_progress_decisions_and_open_questions(lab: Lab) -> None:
    task = lab.task(
        "Migrate the price list",
        agent_id=lab.env.agent(),
        steps=[{"title": "export"}, {"title": "import"}],
    )
    step = lab.env.svc.steps(OWNER, task.id)[0]
    state = HandoverState(
        objective="Move prices to the new system",
        completed=[StepRef(step_id=step.id, title="export")],
        decisions=[
            {
                "decision": "Round to cents",
                "rationale": "Accounting rule",
                "evidence": ["knowledge:abc:1"],
            }
        ],
        findings=[{"statement": "12 prices lack a currency", "evidence": ["step:" + str(step.id)]}],
        remaining=["import", "verify totals"],
        next_action="Ask the owner about the 12 prices",
        uncertainties=["Whether tax is included"],
    )
    saved = lab.handovers.record(OWNER, task.id, state)
    assert saved.source == "recorded" and saved.agent_version == 1 and saved.state == state
    assert (
        lab.handovers.record(OWNER, task.id, state).seq == saved.seq
    )  # an identical repeat adds nothing
    text = next(i for i in lab.context(task.id).knowledge.work if i.kind == "handover").text
    for expected in (
        "Round to cents",
        "12 prices lack a currency",
        "verify totals",
        "Ask the owner",
        "Whether tax is included",
    ):
        assert expected in text
    lab.env.svc.cancel(
        OWNER,
        task.id,
        TaskCancel(reason="stop"),
    )
    with pytest.raises(ConflictError):  # a finished task takes no new working notes
        lab.handovers.record(OWNER, task.id, HandoverState(objective="late"))
    assert lab.handovers.latest(OWNER, task.id).seq == saved.seq


def test_a_handover_is_a_working_record_never_verified_and_never_a_memory(lab: Lab) -> None:
    task = lab.task(agent_id=lab.env.agent())
    saved = lab.handovers.record(
        OWNER, task.id, HandoverState(objective="o", findings=[{"statement": "Prices are wrong"}])
    )
    assert not hasattr(saved, "verification") and not hasattr(saved.state, "verified")
    assert lab.env.memory_repo._memories == {}  # nothing became knowledge
    package = lab.context(task.id).knowledge
    assert package.facts == [] and all(
        i.trust == "working_record" for i in package.work if i.kind == "handover"
    )


# ---------------------------------------------------------------------------- delegation


def test_a_delegated_childs_result_is_consumed_as_unverified_work_under_its_own_identity(
    lab: Lab,
) -> None:
    a, b = lab.env.agent(), lab.env.agent()
    lab.agents.create_version(
        OWNER, b, AgentVersionCreate(instructions="specialist rules", publish=True)
    )
    parent = running_parent(lab.env, a)
    child = delegate(lab.env, parent, b)
    lab.agents.create_version(
        OWNER, b, AgentVersionCreate(instructions="later rules", publish=True)
    )
    claimed = lab.env.svc.claim(OWNER, "w2")
    assert claimed is not None and claimed.id == child.id
    lab.env.svc.complete(OWNER, child.id, attempt=1, worker="w2", output={"price": 120})
    package = lab.context(parent.id).knowledge
    assert (
        package.identity.agent_id == a and package.identity.version == 1
    )  # the parent's identity is untouched
    [result] = [i for i in package.work if i.kind == "child_task"]
    assert result.trust == "agent_result" and "120" in result.text
    assert (
        result.source_ref == f"task:{child.id}@agent:{b}:v2" and result.ref == f"task:{child.id}"
    )  # the child's own pinned version
    assert "agent_results_unverified" in package.uncertainty
    assert lab.context(child.id).knowledge.identity.instructions == "specialist rules"
    assert lab.env.memory_repo._memories == {}  # consuming a result stores no fact


def test_only_this_tasks_own_children_and_only_finished_results_are_consumed(lab: Lab) -> None:
    a, b = lab.env.agent(), lab.env.agent()
    parent = running_parent(lab.env, a)
    pending = delegate(lab.env, parent, b)
    other = lab.task(agent_id=lab.env.agent())  # an unrelated task of the same tenant
    assert [
        i for i in lab.context(parent.id).knowledge.work if i.kind == "child_task"
    ] == []  # not finished yet
    assert pending.parent_task_id == parent.id
    assert [i for i in lab.context(other.id).knowledge.work if i.kind == "child_task"] == []


# ---------------------------------------------------------------------------- tenants and model independence


def test_context_state_and_handovers_never_cross_tenants(lab: Lab) -> None:
    agent = lab.env.agent()
    task = lab.task("Refund question", agent_id=agent)
    lab.state.record_decision(
        OWNER, task.id, key="refund", decision="Refund fully", rationale="Policy"
    )
    lab.handovers.record(OWNER, task.id, HandoverState(objective="o"))
    theirs = lab.builder.build(OWNER_B, "Refund question", task_id=task.id)
    assert (
        theirs.facts == []
        and theirs.unverified == []
        and theirs.work == []
        and theirs.documents == []
    )
    for call in (
        lambda: lab.handovers.latest(OWNER_B, task.id),
        lambda: lab.handovers.record(OWNER_B, task.id, HandoverState(objective="x")),
        lambda: lab.handovers.checkpoint(OWNER_B, task.id),
        lambda: lab.handovers.history(OWNER_B, task.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert lab.notes.list(OWNER_B, task.id, 10) == [] and lab.notes.latest(OWNER_B, task.id) is None
    with pytest.raises(PermissionDeniedError):
        lab.handovers.latest(VIEWER, task.id)


def keys(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            found |= {k} | keys(v)
    elif isinstance(value, list):
        for v in value:
            found |= keys(v)
    return found


def test_the_context_and_handover_carry_no_model_or_provider_so_any_model_can_continue(
    lab: Lab,
) -> None:
    agent = lab.env.agent()
    task = lab.task("Refund question", agent_id=agent, steps=[{"title": "a"}])
    lab.handovers.record(OWNER, task.id, HandoverState(objective="o"))
    first = lab.context(task.id).knowledge
    dumped = json.loads(first.model_dump_json())
    assert not {
        k for k in keys(dumped) if any(w in k for w in ("model", "provider", "llm", "token"))
    }
    assert not {
        k for k in HandoverState.model_fields if any(w in k for w in ("model", "provider", "llm"))
    }
    second = lab.context(task.id).knowledge  # a different worker or model asking again
    assert (
        first.model_dump_json() == second.model_dump_json()
    )  # a function of the records, not of who reads it


# ---------------------------------------------------------------------------- API


def test_the_api_records_and_reads_handovers_with_the_usual_conventions(lab: Lab) -> None:
    send = lab.env.send
    agent = lab.env.agent()
    task = lab.task(agent_id=agent)
    base = f"/tasks/{task.id}/handover"
    assert send("GET", TENANT_A, base, "owner_a").status_code == 404  # nothing recorded yet
    made = send(
        "POST",
        TENANT_A,
        base,
        "member_a",
        {"objective": "Do the thing", "remaining": ["a"], "next_action": "start"},
    )
    assert (
        made.status_code == 201
        and made.json()["trust"] == "working_record"
        and made.json()["verified"] is False
    )
    assert (
        made.json()["agent_version"] == 1
        and "tenant_id" not in made.json()
        and "created_by" not in made.json()
    )
    assert send("GET", TENANT_A, base, "owner_a").json()["state"]["next_action"] == "start"
    assert send("POST", TENANT_A, base, "viewer_a", {"objective": "x"}).status_code == 403
    assert send("GET", TENANT_A, base, "viewer_a").status_code == 403
    assert send("GET", TENANT_A, base, None).status_code == 401
    assert (
        send("GET", TENANT_B, base, "viewer_a").status_code == 404
        and send("POST", TENANT_B, base, "viewer_a", {"objective": "x"}).status_code == 404
    )
    for bad in (
        {"objective": ""},
        {"objective": "x", "verified": True},
        {"objective": "x", "model": "gpt"},
        {"objective": "x", "decisions": [{"decision": "d"}]},
        {"objective": "api_key: abcdefghijklmnop123"},
    ):
        assert send("POST", TENANT_A, base, "owner_a", bad).status_code == 422, bad
    lab.env.w.app.state.handover_repository = None
    assert send("GET", TENANT_A, base, "owner_a").status_code == 503
