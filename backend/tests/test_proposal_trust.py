# ruff: noqa: E501
"""The proposal trust boundary: caller-supplied input never becomes an agent inference, and a proposal
is written only while the task claim is still held, decided in the same transaction as the insert.
In-memory doubles plus the SQL text and statement order of the PostgreSQL repository (offline)."""

import re
from pathlib import Path
from typing import Any

import pytest

from app.continuity.models import ProposalSpec
from app.core.security.contracts import TenantNotFoundError
from app.memory import postgres as mpg
from app.memory.models import MemoryCategory, MemoryCreate, MemoryStatus, SourceKind, Verification
from app.memory.repository import ClaimFence, InMemoryRepository, NewMemory, StaleClaimError
from app.skills.errors import ConflictError
from app.tasks.models import TaskStatus
from tests.test_agent_proposals import Harness, decision, learning
from tests.test_connectors import OWNER, OWNER_B
from tests.test_memory_postgres import NOW, SECRET, TENANT, FakeDatabase, principal
from tests.test_task_runner import HOOKS, Rig  # noqa: F401  (HOOKS is cleared by Harness)

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def h() -> Harness:
    return Harness()


# ---------------------------------------------------------------------------- authorship


def test_caller_supplied_proposals_are_stored_as_caller_claims_never_as_agent_inferences(
    h: Harness,
) -> None:
    for spec in (decision(), learning(key="seen_it")):
        h.task([h.search(), {"proposal": spec}])
        assert h.run().outcome == "completed"
    stored = h.memories()
    assert len(stored) == 2
    for memory in stored:
        assert memory.source_kind is SourceKind.CONVERSATION
        assert memory.verification is Verification.UNVERIFIED and (
            memory.source_ref or ""
        ).startswith("caller:task:")
        assert "(caller-supplied)" in memory.content


def test_the_step_output_and_the_later_context_say_the_proposal_is_caller_supplied(
    h: Harness,
) -> None:
    task = h.task([h.search(), {"proposal": decision()}])
    h.run()
    out = h.tasks.steps(OWNER, task.id)[1].output
    assert (
        out is not None
        and out["proposal"]["provenance"] == "caller_supplied"
        and out["proposal"]["verification"] == "unverified"
    )
    later = h.task([h.search()], title="Mailbox triage next")
    package = h.tasks.resolve(OWNER, later.id).knowledge
    assert package is not None and [i.trust for i in package.unverified] == ["unverified_claim"]
    assert (
        package.unverified[0].source_ref is not None
        and package.unverified[0].source_ref.startswith("caller:")
        and package.facts == []
    )


def test_a_proposal_can_neither_choose_its_source_kind_nor_say_it_is_an_agent_inference() -> None:
    for extra in (
        {"source_kind": "agent_inferred"},
        {"source_kind": "user_stated"},
        {"source_ref": "agent:x"},
        {"verification": "verified"},
        {"author": "agent"},
    ):
        with pytest.raises(ValueError):
            ProposalSpec.model_validate({**decision(), **extra})


def test_nothing_in_the_runner_or_the_api_can_write_an_agent_inference() -> None:
    allowed = {
        "continuity/service.py",
        "memory/models.py",
        "memory/sql.py",
    }  # the reserved path, the enum, its CHECK
    for path in APP.rglob("*.py"):
        name = path.relative_to(APP).as_posix()
        text = path.read_text("utf-8")
        if name not in allowed:
            for needle in ("record_decision(", "record_learning(", "AGENT_INFERRED"):
                assert needle not in text, (name, needle)
    service = (APP / "continuity" / "service.py").read_text("utf-8")
    assert service.count("SourceKind.AGENT_INFERRED") == 1 and "propose_caller_supplied" in (
        APP / "execution" / "runner.py"
    ).read_text("utf-8")


def test_the_reserved_agent_path_still_records_agent_inferences_with_agent_and_version_provenance(
    h: Harness,
) -> None:
    task = h.running()
    saved = h.state.record_decision(
        OWNER, task.id, key="reserved", decision="Use formal tone", rationale="Policy"
    )
    assert (
        saved.source_kind is SourceKind.AGENT_INFERRED
        and saved.verification is Verification.UNVERIFIED
    )
    assert (
        saved.source_ref == f"task:{task.id}@agent:{h.rig.agent}:v1"
    )  # no "caller:" prefix: a different, reserved producer


# ---------------------------------------------------------------------------- the claim race


def test_losing_the_claim_between_the_check_and_the_write_stores_nothing(h: Harness) -> None:
    task = h.running(max_attempts=3)
    original = h.memory_repo.active_by_key

    def lose_the_claim(*args: Any, **kwargs: Any) -> Any:
        h.memory_repo.active_by_key = original  # type: ignore[method-assign]  # once
        h.rig.env.clock.advance(
            seconds=3600
        )  # the lease lapses AFTER the service's own check passed
        assert h.tasks.claim(OWNER, "thief") is not None  # and another worker takes the task
        return original(*args, **kwargs)

    h.memory_repo.active_by_key = lose_the_claim  # type: ignore[method-assign]
    with pytest.raises(StaleClaimError):
        h.propose(task, decision())
    assert h.memories() == []


def test_a_lapsed_lease_without_any_takeover_also_stops_the_write(h: Harness) -> None:
    task = h.running()
    original = h.memory_repo.active_by_key

    def lapse(*args: Any, **kwargs: Any) -> Any:
        h.memory_repo.active_by_key = original  # type: ignore[method-assign]
        h.rig.env.clock.advance(seconds=3600)
        return original(*args, **kwargs)

    h.memory_repo.active_by_key = lapse  # type: ignore[method-assign]
    with pytest.raises(StaleClaimError):
        h.propose(task, decision())
    assert h.memories() == []


def test_a_stale_attempt_cannot_touch_what_the_new_attempt_did(h: Harness) -> None:
    task = h.running(max_attempts=3)
    h.tasks.fail(
        OWNER, task.id, attempt=1, worker="w1", error_code="provider_unavailable", error_message="m"
    )
    h.rig.env.clock.advance(seconds=31)
    assert h.tasks.claim(OWNER, "w2") is not None  # attempt 2
    fresh = h.propose(task, decision(key="new_attempt"), worker="w2", attempt=2)
    with pytest.raises(ConflictError):
        h.propose(
            task, decision(key="old_attempt"), worker="w1", attempt=1
        )  # the stale worker, after takeover
    with pytest.raises(ConflictError):
        h.propose(
            task, decision(key="mixed"), worker="w1", attempt=2
        )  # nor with the new attempt number
    assert [m.id for m in h.memories()] == [fresh.memory.id]
    repeat = h.propose(task, decision(key="new_attempt"), worker="w2", attempt=2)
    assert (
        not repeat.created and repeat.memory.id == fresh.memory.id
    )  # retry de-duplication still works


def test_a_fenced_write_without_a_claim_checker_fails_closed_and_is_never_verified() -> None:
    repo = InMemoryRepository()  # no checker installed
    new = NewMemory(
        category=MemoryCategory.BUSINESS,
        subject_ref=None,
        fact_key="k",
        content="c",
        source_kind="conversation",
        source_ref=None,
        verification=Verification.UNVERIFIED,
        confidence=None,
        expires_at=None,
    )
    assert (
        repo.insert_memory_fenced(
            OWNER, new, ClaimFence(task_id=OWNER.user_id, worker="w", attempt=1)
        )
        is None
    )
    assert repo._memories == {}


def test_a_fenced_service_write_is_always_an_unverified_claim(h: Harness) -> None:
    task = h.running()
    fence = ClaimFence(task_id=task.id, worker="w1", attempt=1)
    verified = MemoryCreate(
        category=MemoryCategory.BUSINESS,
        fact_key="k",
        content="Open 9 to 5",
        source_kind=SourceKind.USER_STATED,
    )
    with pytest.raises(ValueError, match="unverified"):
        h.memory.create_memory(OWNER, verified, fence)
    claim = MemoryCreate(
        category=MemoryCategory.BUSINESS,
        fact_key="k",
        content="Open 9 to 5",
        source_kind=SourceKind.CONVERSATION,
    )
    stored = h.memory.create_memory(OWNER, claim, fence)
    assert stored.verification is Verification.UNVERIFIED
    with pytest.raises(StaleClaimError):
        h.memory.create_memory(
            OWNER,
            claim.model_copy(update={"fact_key": "k2"}),
            ClaimFence(task_id=task.id, worker="intruder", attempt=1),
        )


def test_the_postgres_repository_locks_the_claim_row_and_inserts_in_one_transaction() -> None:
    from app.db.principal_context import ContextKey
    from app.db.tenant_context import TenantContextSigner

    db = FakeDatabase()
    repo = mpg.PostgresRepository(db, TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW))  # type: ignore[arg-type]
    new = NewMemory(
        category=MemoryCategory.BUSINESS,
        subject_ref=None,
        fact_key="decision.k",
        content="c",
        source_kind="conversation",
        source_ref="caller:task:x",
        verification=Verification.UNVERIFIED,
        confidence=None,
        expires_at=None,
    )
    fence = ClaimFence(task_id=OWNER.user_id, worker="w1", attempt=2)
    assert (
        repo.insert_memory_fenced(principal(), new, fence) is None
    )  # no claim row: nothing is inserted
    assert [s for s, _ in db.statements()] == [mpg._FENCE_TASK]
    assert db.statements()[0][1] == (TENANT, fence.task_id, "w1", 2)
    db.calls.clear()
    db.script[mpg._FENCE_TASK] = [(1,)]
    db.script[mpg._INSERT_MEMORY] = [_memory_row()]
    stored = repo.insert_memory_fenced(principal(), new, fence)
    assert stored is not None
    assert [s for s, _ in db.statements()] == [mpg._FENCE_TASK, mpg._INSERT_MEMORY]
    assert (
        db.begun == 2 and db.committed == 2
    )  # one transaction per call; the second held both statements
    sql = mpg._FENCE_TASK
    for part in (
        "FOR SHARE",
        "status = 'running'",
        "claimed_by = %s",
        "attempts = %s",
        "claim_expires_at > pg_catalog.now()",
        "tenant_id = %s",
    ):
        assert part in sql, part
    assert re.search(r"nexoro\.tasks", sql) and "UPDATE" not in sql


def _memory_row() -> tuple[Any, ...]:
    from tests.test_memory_postgres import memory_row

    return memory_row()


def test_only_one_transaction_wraps_the_fence_and_the_insert() -> None:
    source = (APP / "memory" / "postgres.py").read_text("utf-8")
    body = source.split("def insert_memory_fenced")[1].split("def active_by_key")[0]
    assert (
        body.count("self._run(") == 1 and "_FENCE_TASK" in body and "_INSERT_MEMORY" in body
    )  # both inside the one work()


# ---------------------------------------------------------------------------- unchanged rules


def test_human_verification_still_settles_a_caller_supplied_claim(h: Harness) -> None:
    h.task([h.search(), {"proposal": decision()}], title="Mailbox triage")
    h.run()
    [claim] = h.memories()
    verified = h.memory.create_memory(
        OWNER,
        MemoryCreate(
            category=MemoryCategory.BUSINESS,
            fact_key="decision.triage_order",
            content="Triage oldest first (approved by the owner)",
            source_kind=SourceKind.USER_STATED,
        ),
    )
    assert verified.verification is Verification.VERIFIED
    old = h.memory_repo.get_memory(OWNER, claim.id)
    assert (
        old is not None and old.status is MemoryStatus.ARCHIVED
    )  # the unverified claim is settled by the person's fact


def test_a_caller_supplied_claim_never_overwrites_a_verified_fact_and_tenants_stay_apart(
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
    kept = h.memory_repo.get_memory(OWNER, fact.id)
    assert (
        kept is not None
        and kept.content == "Triage newest first"
        and kept.status is MemoryStatus.ACTIVE
    )
    [claim] = [m for m in h.memories() if m.id != fact.id]
    assert claim.conflicts_with == fact.id and claim.verification is Verification.UNVERIFIED
    theirs = h.builder.build(OWNER_B, "Mailbox triage")
    assert theirs.facts == [] and theirs.unverified == []
    task = h.running()
    with pytest.raises(TenantNotFoundError):
        h.state.propose_caller_supplied(
            OWNER_B, task.id, attempt=1, worker="w1", spec=ProposalSpec.model_validate(decision())
        )
    assert h.tasks.get(OWNER, task.id).status is TaskStatus.RUNNING
