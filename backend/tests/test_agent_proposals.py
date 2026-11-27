# ruff: noqa: E501
"""Decisions and learnings proposed by running tasks (offline): the runner's proposal steps, evidence
validation, claim fencing, retry de-duplication, delegation provenance, optional-failure handling
and how proposals reach later tasks. In-memory stores, no model and no provider call."""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agents.models import AgentVersionCreate
from app.agents.service import AgentService
from app.continuity.models import ProposalSpec
from app.continuity.repository import InMemoryRepository as InMemoryHandovers
from app.continuity.service import AgentStateService, HandoverService, ProposalRejectedError
from app.core.security.contracts import TenantNotFoundError
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.execution.runner import TaskRunner
from app.knowledge.repository import InMemoryRepository as InMemoryKnowledge
from app.knowledge.retrieval import LIMITS, ContextBuilder
from app.memory.models import MemoryCategory, MemoryCreate, SourceKind, Verification
from app.memory.repository import InMemoryRepository as InMemoryMemory
from app.memory.service import MemoryService
from app.skills.errors import ConflictError
from app.tasks.models import DelegateCreate, TaskCreate, TaskStatus
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A
from tests.test_connectors import OWNER, OWNER_B
from tests.test_task_runner import GET, HOOKS, SEARCH, Rig


def decision(
    key: str = "triage_order", evidence: list[str] | None = None, **over: Any
) -> dict[str, Any]:
    return {
        "kind": "decision",
        "key": key,
        "content": "Triage the mailbox oldest first",
        "rationale": "Customers wait longest",
        "evidence": evidence or ["step:#1"],
        **over,
    }


def learning(
    key: str = "slow_search", evidence: list[str] | None = None, **over: Any
) -> dict[str, Any]:
    return {
        "kind": "learning",
        "key": key,
        "content": "Unread searches return quickly",
        "evidence": evidence or ["step:#1"],
        **over,
    }


class Harness:
    def __init__(self, state_memory: type[MemoryService] | None = None) -> None:
        HOOKS.clear()
        self.rig = Rig()
        e = self.rig.env
        self.memory_repo = InMemoryMemory(e.clock.now, claim_check=self._holds)
        self.memory = (state_memory or MemoryService)(self.memory_repo, e.agents, e.clock.now)
        self.builder = ContextBuilder(
            self.memory_repo,
            InMemoryKnowledge(e.clock.now),
            e.task_repo,
            handovers=InMemoryHandovers(e.clock.now),
        )
        self.tasks = TaskService(
            e.task_repo,
            e.agents,
            e.skills,
            MemoryService(self.memory_repo, e.agents, e.clock.now),
            self.builder,
        )
        self.state = AgentStateService(
            self.memory, e.task_repo, self.memory_repo, e.repo, e.clock.now
        )
        self.runner = TaskRunner(
            self.tasks,
            self.rig.executor,
            self.rig.sandbox,
            HandoverService(InMemoryHandovers(e.clock.now), e.task_repo),
            self.state,
        )
        self.agents = AgentService(e.agents)

    def _holds(self, principal: Any, fence: Any) -> bool:
        """The claim check the PostgreSQL repository does inside the insert transaction."""
        task = self.rig.env.task_repo.get_task(principal, fence.task_id)
        return (
            task is not None
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker
            and task.attempts == fence.attempt
            and task.claim_expires_at is not None
            and task.claim_expires_at > self.rig.env.clock.now()
        )

    def task(
        self,
        steps: list[dict[str, Any]],
        title: str = "Triage the mailbox",
        agent: Any = None,
        **kw: Any,
    ) -> Any:
        body = TaskCreate(
            title=title,
            agent_id=agent or self.rig.agent,
            tool_scope=[SEARCH, GET],
            steps=[{"title": f"s{i}", "input": s} for i, s in enumerate(steps)],
            **kw,
        )
        return self.tasks.create(OWNER, body)

    def search(self) -> dict[str, Any]:
        return self.rig.call(SEARCH, {"query": "is:unread"})

    def memories(self) -> list[Any]:
        return list(self.memory_repo._memories.values())

    def run(self, worker: str = "w1") -> Any:
        return self.runner.run_once(OWNER, worker)

    def running(self, steps: int = 1, **kw: Any) -> Any:
        """A task claimed by w1 with its first ``steps`` steps completed, for service-level calls."""
        task = self.task([{"x": 1}] * max(steps, 1), **kw)
        claimed = self.tasks.claim(OWNER, "w1")
        assert claimed is not None and claimed.id == task.id
        for step in self.tasks.steps(OWNER, task.id)[:steps]:
            self.tasks.start_step(OWNER, task.id, step.id, attempt=1, worker="w1")
            self.tasks.complete_step(
                OWNER, task.id, step.id, attempt=1, worker="w1", output={"ok": True}
            )
        return task

    def propose(self, task: Any, spec: dict[str, Any], worker: str = "w1", attempt: int = 1) -> Any:
        return self.state.propose_caller_supplied(
            OWNER, task.id, attempt=attempt, worker=worker, spec=ProposalSpec.model_validate(spec)
        )


@pytest.fixture
def h() -> Harness:
    return Harness()


# ---------------------------------------------------------------------------- entering the system


def test_a_proposal_step_stores_an_unverified_decision_tied_to_the_task_and_pinned_version(
    h: Harness,
) -> None:
    task = h.task([h.search(), {"proposal": decision()}])
    report = h.run()
    assert report.outcome == "completed" and report.steps_run == 2
    [memory] = h.memories()
    first = h.tasks.steps(OWNER, task.id)[0]
    assert (memory.verification, memory.source_kind, memory.status.value) == (
        Verification.UNVERIFIED,
        SourceKind.CONVERSATION,
        "active",
    )
    assert (
        memory.fact_key == "decision.triage_order"
        and memory.source_ref == f"caller:task:{task.id}@agent:{h.rig.agent}:v1"
    )
    assert (
        "Triage the mailbox oldest first" in memory.content
        and "Customers wait longest" in memory.content
        and f"step:{first.id}" in memory.content
    )
    assert memory.created_at is not None
    out = h.tasks.steps(OWNER, task.id)[1].output
    assert out == {
        "proposal": {
            "status": "stored",
            "verification": "unverified",
            "provenance": "caller_supplied",
            "memory_id": str(memory.id),
        }
    }


def test_a_learning_with_valid_evidence_is_stored_and_a_decision_needs_a_rationale(
    h: Harness,
) -> None:
    h.task([h.search(), {"proposal": learning()}])
    assert h.run().outcome == "completed"
    [memory] = h.memories()
    assert (
        memory.fact_key == "learning.slow_search"
        and memory.content.startswith("Learning (caller-supplied): Unread searches")
        and memory.verification is Verification.UNVERIFIED
    )
    with pytest.raises(ValidationError):
        ProposalSpec.model_validate(decision(rationale=None))
    with pytest.raises(ValidationError):
        ProposalSpec.model_validate(learning(rationale="because"))


def test_a_proposal_cannot_claim_to_be_verified_or_carry_secrets_or_unbounded_content() -> None:
    for bad in (
        decision(verification="verified"),
        decision(verified=True),
        decision(status="verified"),
        {**decision(), "evidence": []},
        decision(evidence=["step:#1"] * 6),
        decision(content="x" * 1001),
        decision(content="use Bearer abcdefghijklmnopqrstuvwxyz0123456789"),
        decision(key="Bad Key"),
        {"kind": "fact", "key": "k", "content": "c", "evidence": ["step:#1"]},
    ):
        with pytest.raises(ValidationError):
            ProposalSpec.model_validate(bad)
    assert "verification" not in ProposalSpec.model_fields


def test_a_step_is_a_tool_call_or_a_proposal_and_may_cite_only_earlier_steps(h: Harness) -> None:
    for steps in (
        [{"tool_call": {}, "proposal": decision()}],  # both
        [{"proposal": decision(evidence=["step:#1"])}],  # cites itself
        [
            h.search(),
            {"proposal": decision(evidence=["step:#3"])},
            h.search(),
        ],  # cites a later step
        [{"proposal": {"kind": "decision"}}],  # malformed
    ):
        with pytest.raises(ValidationError):
            TaskCreate(
                title="t", agent_id=h.rig.agent, steps=[{"title": "s", "input": s} for s in steps]
            )


# ---------------------------------------------------------------------------- evidence


@pytest.mark.parametrize(
    "ref",
    [
        f"step:{uuid4()}",
        f"execution:{uuid4()}",
        f"task:{uuid4()}",
        "knowledge:abc:1",
        "memory:abc",
        "step:not-a-uuid",
    ],
)
def test_fabricated_or_unsupported_evidence_is_rejected_and_the_task_still_completes(
    h: Harness, ref: str
) -> None:
    task = h.task([h.search(), {"proposal": decision(evidence=[ref])}])
    assert h.run().outcome == "completed"
    out = h.tasks.steps(OWNER, task.id)[1].output
    assert out == {
        "proposal": {
            "status": "rejected",
            "verification": "unverified",
            "provenance": "caller_supplied",
            "code": "invalid_evidence",
        }
    }
    assert h.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED and h.memories() == []


def test_evidence_must_be_a_persisted_record_of_this_task_in_this_tenant(h: Harness) -> None:
    mine = h.running(steps=1)
    other = h.task([{"x": 1}, {"x": 2}], title="Two steps")  # same tenant, queued: not my task
    others = h.tasks.steps(OWNER, other.id)
    with pytest.raises(ProposalRejectedError) as refused:
        h.propose(mine, decision(evidence=[f"step:{others[0].id}"]))
    assert refused.value.code == "invalid_evidence"
    foreign = h.rig.env.agent(OWNER_B)  # tenant B has its own agent, task and step
    theirs = TaskService(h.rig.env.task_repo, h.rig.env.agents, h.rig.env.skills, h.memory).create(
        OWNER_B, TaskCreate(title="b", agent_id=foreign, steps=[{"title": "s"}])
    )
    their_step = h.rig.env.task_repo.list_steps(OWNER_B, theirs.id)[0]
    for ref in (f"step:{their_step.id}", f"task:{theirs.id}"):
        with pytest.raises(ProposalRejectedError):
            h.propose(mine, decision(evidence=[ref]))
    assert h.memories() == []
    stored = h.propose(
        mine, decision(evidence=["step:#1", f"task:{mine.id}", "step:#1"])
    )  # the task itself is fine; repeats collapse
    assert stored.memory.content.count("step:") == 1 and f"task:{mine.id}" in stored.memory.content


def test_a_step_that_has_not_completed_is_not_evidence(h: Harness) -> None:
    task = h.task([{"x": 1}, {"x": 2}], title="Half done")
    claimed = h.tasks.claim(OWNER, "w1")
    assert claimed is not None and claimed.id == task.id
    one, two = h.tasks.steps(OWNER, task.id)
    h.tasks.start_step(OWNER, task.id, one.id, attempt=1, worker="w1")
    h.tasks.complete_step(OWNER, task.id, one.id, attempt=1, worker="w1", output={})
    with pytest.raises(ProposalRejectedError):
        h.propose(task, decision(evidence=[f"step:{two.id}"]))
    assert h.memories() == []


def test_a_tool_execution_recorded_for_the_task_is_valid_evidence_and_another_tasks_is_not(
    h: Harness,
) -> None:
    seen: list[Any] = []

    def hook() -> None:
        runs = h.rig.env.repo._executions
        if len(runs) == 1 and not seen:  # during the second tool call: the first one is on record
            task_id = runs[0].task_id
            assert task_id is not None
            try:
                seen.append(
                    h.state.propose_caller_supplied(
                        OWNER,
                        task_id,
                        attempt=1,
                        worker="w1",
                        spec=ProposalSpec.model_validate(
                            learning(evidence=[f"execution:{runs[0].id}"])
                        ),
                    )
                )
            except Exception as error:  # noqa: BLE001
                seen.append(error)

    HOOKS.append(hook)
    task = h.task([h.search(), h.rig.call(GET, {"message_id": "m1"})])
    assert h.run().outcome == "completed"
    assert (
        seen
        and seen[0].created
        and seen[0].memory.content.endswith(f"execution:{h.rig.env.repo._executions[0].id}")
    )
    second = h.running()
    with pytest.raises(ProposalRejectedError):  # that execution belongs to the first task
        h.propose(second, learning(evidence=[f"execution:{h.rig.env.repo._executions[0].id}"]))
    assert task.id != second.id


# ---------------------------------------------------------------------------- retries and fencing


def test_the_same_proposal_made_again_by_a_retry_is_recognised_not_duplicated(h: Harness) -> None:
    task = h.running(max_attempts=3)
    first = h.propose(task, decision())
    again = h.propose(
        task, decision()
    )  # the same attempt repeats (a crash before the step finished)
    assert first.created and not again.created and again.memory.id == first.memory.id
    h.tasks.fail(
        OWNER, task.id, attempt=1, worker="w1", error_code="provider_unavailable", error_message="m"
    )
    h.rig.env.clock.advance(seconds=31)
    assert h.tasks.claim(OWNER, "w2") is not None  # attempt 2
    third = h.propose(task, decision(), worker="w2", attempt=2)
    assert not third.created and third.memory.id == first.memory.id and len(h.memories()) == 1
    changed = h.propose(task, decision(), worker="w2", attempt=2).memory.id
    assert changed == first.memory.id
    distinct = h.propose(task, decision(key="other_key"), worker="w2", attempt=2)
    assert distinct.created and len(h.memories()) == 2


def test_a_retried_run_skips_a_finished_proposal_step_so_nothing_is_written_twice(
    h: Harness,
) -> None:
    from httpx import Response

    from app.connectors import gmail

    url = f"{gmail.API}/messages/m1"
    good = h.rig.env.google.responses[url]
    task = h.task(
        [h.search(), {"proposal": decision()}, h.rig.call(GET, {"message_id": "m1"})],
        max_attempts=2,
    )
    h.rig.env.google.responses[url] = Response(503, text="down")
    first = h.run()
    assert (first.outcome, first.error_code) == ("retrying", "provider_unavailable") and len(
        h.memories()
    ) == 1
    h.rig.env.google.responses[url] = good
    h.rig.env.clock.advance(seconds=60)
    assert h.run().outcome == "completed"
    assert len(h.memories()) == 1  # the finished proposal step was not run again
    assert [s.status.value for s in h.tasks.steps(OWNER, task.id)] == ["completed"] * 3


def test_a_stale_foreign_or_finished_claim_cannot_write_proposals(h: Harness) -> None:
    task = h.running(max_attempts=3)
    for kwargs in ({"worker": "intruder"}, {"attempt": 2}):
        with pytest.raises(ConflictError):
            h.propose(task, decision(), **kwargs)
    h.rig.env.clock.advance(seconds=3600)  # the lease lapses; another worker takes over
    assert h.tasks.claim(OWNER, "w2") is not None
    with pytest.raises(ConflictError):
        h.propose(task, decision())  # w1 lost its claim
    assert h.memories() == []
    assert (
        h.propose(task, decision(), worker="w2", attempt=2).memory.id is not None
    )  # the new holder may
    h.tasks.complete(OWNER, task.id, attempt=2, worker="w2", output={})
    with pytest.raises(ConflictError):
        h.propose(task, decision(key="late"), worker="w2", attempt=2)  # a finished task takes none
    with pytest.raises(TenantNotFoundError):
        h.state.propose_caller_supplied(
            OWNER_B, task.id, attempt=2, worker="w2", spec=ProposalSpec.model_validate(decision())
        )  # another tenant: not even visible


def test_a_runner_that_loses_its_claim_during_a_proposal_step_writes_nothing() -> None:
    h = Harness()
    task = h.task([h.search(), {"proposal": decision()}])

    def steal() -> None:
        h.rig.env.clock.advance(seconds=3600)
        h.tasks.claim(OWNER, "thief")

    HOOKS.append(steal)  # runs inside the first tool call
    assert h.run().outcome == "lost_claim"
    assert h.memories() == [] and h.tasks.get(OWNER, task.id).status is not TaskStatus.COMPLETED


# ---------------------------------------------------------------------------- optional failures


def test_a_failing_memory_store_never_fails_the_task_or_changes_its_state() -> None:
    class Down(MemoryService):
        def create_memory(self, principal: Any, data: Any, fence: Any = None) -> Any:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    h = Harness(Down)
    task = h.task([h.search(), {"proposal": decision()}, h.search()])
    report = h.run()
    assert report.outcome == "completed" and report.steps_run == 3
    assert h.tasks.steps(OWNER, task.id)[1].output == {
        "proposal": {
            "status": "not_stored",
            "verification": "unverified",
            "provenance": "caller_supplied",
            "code": "unavailable",
        }
    }
    assert h.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED


def test_a_runner_without_the_state_service_and_a_malformed_stored_proposal_are_handled_in_the_step_output(
    h: Harness,
) -> None:
    plain = TaskRunner(h.tasks, h.rig.executor, h.rig.sandbox)
    task = h.task([h.search(), {"proposal": decision()}])
    assert plain.run_once(OWNER, "w1").outcome == "completed"
    assert h.tasks.steps(OWNER, task.id)[1].output["proposal"]["status"] == "not_stored"  # type: ignore[index]
    legacy = h.task([h.search()], title="legacy")
    store = h.rig.env.task_repo._steps[(TENANT_A, legacy.id)]
    store.append(
        store[0].model_copy(
            update={"id": uuid4(), "step_order": 2, "input": {"proposal": {"kind": "decision"}}}
        )
    )  # stored data that the model would refuse today
    assert h.run().outcome == "completed"
    assert h.tasks.steps(OWNER, legacy.id)[1].output == {
        "proposal": {
            "status": "rejected",
            "verification": "unverified",
            "provenance": "caller_supplied",
            "code": "invalid_proposal",
        }
    }
    assert h.memories() == []


# ---------------------------------------------------------------------------- later tasks, trust, conflicts


def test_a_later_task_retrieves_the_proposal_as_an_unverified_claim_with_provenance(
    h: Harness,
) -> None:
    first = h.task([h.search(), {"proposal": decision()}])
    h.run()
    [memory] = h.memories()
    later = h.task([h.search()], title="Mailbox triage follow-up")
    package = h.tasks.resolve(OWNER, later.id).knowledge
    assert package is not None and package.facts == []
    [item] = package.unverified
    assert (
        item.trust == "unverified_claim"
        and item.ref == f"memory:{memory.id}"
        and item.source_ref == f"caller:task:{first.id}@agent:{h.rig.agent}:v1"
    )
    assert (
        item.timestamp == memory.updated_at
        and "oldest first" in item.text
        and "no_verified_facts" in package.uncertainty
    )


def test_a_proposal_never_overwrites_a_verified_fact_and_the_conflict_is_reported(
    h: Harness,
) -> None:
    fact = h.memory.create_memory(
        OWNER,
        MemoryCreate(
            category=MemoryCategory.BUSINESS,
            fact_key="decision.triage_order",
            content="Triage newest first",
            source_kind=SourceKind.USER_STATED,
        ),
    )
    h.task([h.search(), {"proposal": decision()}], title="Mailbox triage")
    h.run()
    stored = h.memory_repo.get_memory(OWNER, fact.id)
    assert (
        stored is not None
        and stored.content == "Triage newest first"
        and stored.verification is Verification.VERIFIED
    )
    claim = next(m for m in h.memories() if m.id != fact.id)
    assert claim.verification is Verification.UNVERIFIED and claim.conflicts_with == fact.id
    later = h.task([h.search()], title="Mailbox triage again")
    package = h.tasks.resolve(OWNER, later.id).knowledge
    assert (
        package is not None
        and [f.text for f in package.facts] == ["Triage newest first"]
        and package.conflicts
        and "conflicting_claims" in package.uncertainty
    )


def test_proposals_obey_the_existing_retrieval_budget_and_report_what_was_omitted(
    h: Harness,
) -> None:
    task = h.running(steps=1, max_attempts=3)
    for i in range(LIMITS["unverified"] + 3):
        h.propose(task, decision(key=f"rule_{i}", content=f"Mailbox rule number {i}"))
    later = h.task([h.search()], title="Mailbox rules")
    package = h.tasks.resolve(OWNER, later.id).knowledge
    assert package is not None and len(package.unverified) <= LIMITS["unverified"]
    assert (
        package.budget.omitted_items >= 3
        and package.budget.truncated
        and "context_truncated" in package.uncertainty
    )


# ---------------------------------------------------------------------------- delegation


def test_a_delegated_childs_proposals_keep_the_childs_identity_and_the_parent_cannot_rewrite_it(
    h: Harness,
) -> None:
    a = h.rig.agent
    b = h.rig.env.agent()
    h.agents.create_version(OWNER, b, AgentVersionCreate(instructions="specialist", publish=True))
    parent = h.task([{"x": 1}], title="Prepare the quote")
    claimed = h.tasks.claim(OWNER, "w-parent")
    assert claimed is not None and claimed.id == parent.id
    child = h.tasks.delegate(
        OWNER,
        parent.id,
        DelegateCreate(title="Price it", agent_id=b, steps=[{"title": "s", "input": {"x": 1}}]),
    )
    got = h.tasks.claim(OWNER, "w-child")
    assert got is not None and got.id == child.id and got.agent_version == 2
    cstep = h.tasks.steps(OWNER, child.id)[0]
    h.tasks.start_step(OWNER, child.id, cstep.id, attempt=1, worker="w-child")
    h.tasks.complete_step(
        OWNER, child.id, cstep.id, attempt=1, worker="w-child", output={"price": 120}
    )
    with pytest.raises(ConflictError):  # the parent's worker does not hold the child's claim
        h.state.propose_caller_supplied(
            OWNER,
            child.id,
            attempt=1,
            worker="w-parent",
            spec=ProposalSpec.model_validate(learning()),
        )
    made = h.state.propose_caller_supplied(
        OWNER,
        child.id,
        attempt=1,
        worker="w-child",
        spec=ProposalSpec.model_validate(learning(evidence=["step:#1"])),
    )
    assert (
        made.memory.source_ref == f"caller:task:{child.id}@agent:{b}:v2"
    )  # the child's own agent and version
    pstep = h.tasks.steps(OWNER, parent.id)[0]
    h.tasks.start_step(OWNER, parent.id, pstep.id, attempt=1, worker="w-parent")
    h.tasks.complete_step(OWNER, parent.id, pstep.id, attempt=1, worker="w-parent", output={})
    with pytest.raises(
        ProposalRejectedError
    ):  # the parent cannot cite the child's step as its own evidence
        h.state.propose_caller_supplied(
            OWNER,
            parent.id,
            attempt=1,
            worker="w-parent",
            spec=ProposalSpec.model_validate(decision(evidence=[f"step:{cstep.id}"])),
        )
    own = h.state.propose_caller_supplied(
        OWNER,
        parent.id,
        attempt=1,
        worker="w-parent",
        spec=ProposalSpec.model_validate(decision(key="quote_flow", evidence=["step:#1"])),
    )
    assert (
        own.memory.source_ref == f"caller:task:{parent.id}@agent:{a}:v1"
        and own.memory.source_ref != made.memory.source_ref
    )
    h.tasks.complete(OWNER, child.id, attempt=1, worker="w-child", output={"price": 120})
    cited = h.state.propose_caller_supplied(
        OWNER,
        parent.id,
        attempt=1,
        worker="w-parent",
        spec=ProposalSpec.model_validate(decision(key="quote_flow", evidence=[f"task:{child.id}"])),
    )
    assert (
        f"task:{child.id}" in cited.memory.content
    )  # a COMPLETED child of this task is authorized evidence
    assert h.rig.env.task_repo.get_task(OWNER, child.id).agent_version == 2  # type: ignore[union-attr]


def test_no_api_route_exists_for_agents_to_submit_or_verify_proposals() -> None:
    from app.main import create_app

    paths = {getattr(r, "path", "") for r in create_app().routes}
    assert not any("proposal" in p for p in paths)  # proposals enter only through the claimed run


def test_an_expired_lease_alone_ends_the_right_to_propose(h: Harness) -> None:
    task = h.running()
    h.rig.env.clock.advance(seconds=3600)  # nobody took over, but the claim has lapsed
    with pytest.raises(ConflictError):
        h.propose(task, decision())
    assert h.memories() == []


def test_only_a_completed_child_of_this_task_counts_as_task_evidence(h: Harness) -> None:
    unrelated = h.task([], title="Unrelated finished work")
    assert h.tasks.claim(OWNER, "w0") is not None
    h.tasks.complete(OWNER, unrelated.id, attempt=1, worker="w0", output={})
    mine = h.running()
    with pytest.raises(ProposalRejectedError):  # completed, same tenant, but not this task's child
        h.propose(mine, decision(evidence=[f"task:{unrelated.id}"]))
    assert h.memories() == []
