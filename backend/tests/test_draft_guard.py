# ruff: noqa: E501, S101
"""The provider boundary for Agent Identity draft creation, offline: NO ``create_draft`` request is ever made
unless a ledger row for that exact operation is committed and ``creating`` at the moment of the call, and
the claim is SPENT (a committed ``creating`` -> ``uncertain`` compare-and-set) so one operation sends one
request. The provider is a scripted transport; nothing here can reach a mailbox or send."""

import threading
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.comms.drafts import DraftState, LedgerDraftGate
from app.connectors import agentidentity
from app.connectors.agentidentity import DRAFT_CLAIM_KEY, AgentIdentityProvider, DraftClaim
from app.connectors.executor import ToolExecutor
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.connectors.provider import ProviderError
from app.tasks.models import TaskCreate
from tests.test_agentidentity import AID, DRAFT, IDENTITY, KEY, MAIL
from tests.test_agentidentity_draft import CREATED, DRAFTS
from tests.test_connectors import OWNER, OWNER_B
from tests.test_draft_ledger import call, ledger_row, posts, ready, sent

ARGS = {"inbox_id": IDENTITY, "to": ["jane@example.com"], "subject": "s", "text": "t"}


@pytest.fixture
def m() -> AID:
    return AID()


def operation(m: AID) -> tuple[DraftClaim, Any]:
    """A committed ``creating`` ledger row and the claim that names it (what the executor builds)."""
    connection, agent, box, task, event, _ = ready(m)
    record, proceed = m.drafts.begin(
        OWNER, event_id=event.id, channel_id=box.id, task_id=task.id, agent_id=agent
    )
    assert proceed and record.state is DraftState.CREATING
    claim = DraftClaim(
        principal=OWNER, operation_id=record.id, task_id=task.id, event_id=event.id,
        channel_id=box.id, inbox_id=IDENTITY,
    )  # fmt: skip
    return claim, event


def create(m: AID, claim: Any = None) -> Any:
    args = dict(ARGS) if claim is None else {**ARGS, DRAFT_CLAIM_KEY: claim}
    return m.provider.execute(DRAFT, args, KEY)


# ---------------------------------------------------------------- no ledger entry: zero provider calls


def test_the_adapter_alone_never_creates_a_draft(m: AID) -> None:
    m.script(DRAFTS, CREATED, 201)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m)  # no claim at all
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, "a string a model could send")  # a look-alike value is not a claim
    assert not posts(m)


def test_a_claim_for_a_row_that_does_not_exist_makes_no_request(m: AID) -> None:
    claim, _ = operation(m)
    for forged in (replace(claim, operation_id=uuid4()), replace(claim, event_id=uuid4())):
        with pytest.raises(ProviderError, match="draft_not_authorized"):
            create(m, forged)
    assert not posts(m)


def test_a_provider_without_a_bound_gate_refuses_even_a_valid_claim(m: AID) -> None:
    claim, _ = operation(m)
    unbound = AgentIdentityProvider(m.provider._transport)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        unbound.execute(DRAFT, {**ARGS, DRAFT_CLAIM_KEY: claim}, KEY)
    assert not posts(m)


def test_a_gate_that_errors_is_a_refusal_not_a_pass(m: AID) -> None:
    claim, _ = operation(m)

    class Broken:
        def authorize(self, claim: DraftClaim) -> bool:
            raise RuntimeError("database down")

    agentidentity.bind_draft_gate(m.registry, Broken())
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, claim)
    assert not posts(m)


# ---------------------------------------------------------------- creating: exactly one call


def test_a_creating_row_permits_exactly_one_provider_request(m: AID) -> None:
    claim, event = operation(m)
    m.script(DRAFTS, CREATED, 201)
    out = create(m, claim)
    assert out["message_id"] == "draft_1" and len(posts(m)) == 1
    assert DRAFT_CLAIM_KEY not in posts(m)[0].content.decode()  # the claim never goes on the wire
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(
            m, claim
        )  # the claim was spent by the first call: the same operation cannot send again
    assert len(posts(m)) == 1 and not sent(m)
    assert ledger_row(m, event.id).state is DraftState.UNCERTAIN  # until the answer is recorded


# ---------------------------------------------------------------- created / uncertain / failed refuse


def test_a_created_row_refuses_another_provider_request(m: AID) -> None:
    claim, event = operation(m)
    m.drafts.finish(
        OWNER,
        event.id,
        claim.task_id,
        state=DraftState.CREATED,
        provider_draft_id="draft_7",
        thread_id="t",
    )
    m.script(DRAFTS, CREATED, 201)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, claim)
    assert not posts(m)


def test_an_uncertain_row_refuses_another_provider_request(m: AID) -> None:
    claim, event = operation(m)
    m.drafts.finish(
        OWNER, event.id, claim.task_id, state=DraftState.UNCERTAIN, error_code="timeout"
    )
    m.script(DRAFTS, CREATED, 201)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, claim)
    assert not posts(m)


def test_a_failed_row_refuses_until_a_new_attempt_has_taken_it_over(m: AID) -> None:
    claim, event = operation(m)
    m.drafts.finish(
        OWNER, event.id, claim.task_id, state=DraftState.FAILED, error_code="bad_request"
    )
    m.script(DRAFTS, CREATED, 201)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, claim)  # failed is not creating: the old claim is dead
    again, proceed = m.drafts.begin(  # a fresh attempt takes the row over: ``creating`` again
        OWNER,
        event_id=event.id,
        channel_id=claim.channel_id,
        task_id=claim.task_id,
        agent_id=uuid4(),
    )
    assert proceed and again.id == claim.operation_id and again.state is DraftState.CREATING
    assert create(m, claim)["message_id"] == "draft_1" and len(posts(m)) == 1


# ---------------------------------------------------------------- the claim must match exactly


@pytest.mark.parametrize(
    "tamper",
    [
        lambda c: replace(c, operation_id=uuid4()),
        lambda c: replace(c, event_id=uuid4()),
        lambda c: replace(c, channel_id=uuid4()),
        lambda c: replace(c, task_id=uuid4()),
        lambda c: replace(c, inbox_id="idn_somebody_else"),
        lambda c: replace(c, principal=OWNER_B),
    ],
    ids=["operation", "event", "channel", "task", "mailbox", "tenant"],
)
def test_a_claim_that_does_not_match_the_ledger_row_is_refused(m: AID, tamper: Any) -> None:
    claim, event = operation(m)
    m.script(DRAFTS, CREATED, 201)
    with pytest.raises(ProviderError, match="draft_not_authorized"):
        create(m, tamper(claim))
    assert not posts(m)
    assert ledger_row(m, event.id).state is DraftState.CREATING  # and nothing was spent


def test_an_event_of_another_channel_cannot_borrow_a_row(m: AID) -> None:
    claim, event = operation(m)
    other_channel = m.chan_repo.list_channels(OWNER)[0].id
    gate = LedgerDraftGate(m.chan_repo, m.drafts)
    assert gate.authorize(replace(claim, channel_id=uuid4())) is False
    assert (
        gate.authorize(replace(claim, channel_id=other_channel)) is True
    )  # the real one: spent here
    assert ledger_row(m, event.id).state is DraftState.UNCERTAIN


# ---------------------------------------------------------------- manual tasks and direct executor calls


def test_a_manual_task_without_an_inbound_email_cannot_draft(m: AID) -> None:
    connection, agent, box, task, event, skill = ready(m)
    manual = m.tasks.create(
        OWNER, TaskCreate(title="manual", agent_id=agent, tool_scope=[agentidentity.DRAFT])
    )
    m.script(DRAFTS, CREATED, 201)
    out = call(m, connection, agent, skill, manual)
    assert out.execution.status is ExecutionStatus.DENIED
    assert out.execution.error_code == "draft_requires_inbound_event"
    assert not posts(m) and m.drafts.get(OWNER, event.id) is None


def test_a_direct_executor_call_without_any_task_cannot_draft(m: AID) -> None:
    connection, agent, _, _, _, skill = ready(m)
    m.script(DRAFTS, CREATED, 201)
    out = m.executor.invoke(
        OWNER,
        InvokeRequest(
            tool_id=DRAFT, connection_id=connection.id, agent_id=agent, skill_id=skill,
            input={"to": ["a@b.co"], "subject": "s", "text": "t"},
        ),
    )  # fmt: skip
    assert out.execution.status is ExecutionStatus.DENIED and not posts(m)


def test_an_executor_wired_without_the_journal_cannot_draft_at_all(m: AID) -> None:
    connection, agent, _, task, event, skill = ready(m)
    bare = ToolExecutor(
        m.repo, m.registry, m.connections, m.agents, m.skills, m.task_repo,
        resource_guards={agentidentity.CONNECTOR_ID: m.channels.guard},
    )  # fmt: skip
    m.script(DRAFTS, CREATED, 201)
    out = bare.invoke(
        OWNER,
        InvokeRequest(
            tool_id=DRAFT, connection_id=connection.id, agent_id=agent, skill_id=skill,
            task_id=task.id, input={"to": ["a@b.co"], "subject": "s", "text": "t"},
        ),
    )  # fmt: skip
    assert out.execution.error_code == "journal_unavailable" and not posts(m)


def test_the_model_cannot_supply_or_replace_the_claim_through_its_arguments(m: AID) -> None:
    connection, agent, _, task, event, skill = ready(m)
    m.script(DRAFTS, CREATED, 201)
    forged = {"to": ["jane@example.com"], "subject": "s", "text": "t", DRAFT_CLAIM_KEY: "x"}
    out = m.executor.invoke(
        OWNER,
        InvokeRequest(
            tool_id=DRAFT, connection_id=connection.id, agent_id=agent, skill_id=skill,
            task_id=task.id, input=forged,
        ),
    )  # fmt: skip
    assert out.execution.status is ExecutionStatus.FAILED  # the schema refuses the unknown field
    assert out.execution.error_code == "invalid_input" and not posts(m) and not sent(m)


# ---------------------------------------------------------------- concurrency


def test_concurrent_claims_on_one_operation_have_exactly_one_winner(m: AID) -> None:
    claim, _ = operation(m)
    gate = LedgerDraftGate(m.chan_repo, m.drafts)
    results: list[bool] = []
    barrier = threading.Barrier(8)

    def go() -> None:
        barrier.wait()
        results.append(gate.authorize(claim))

    workers = [threading.Thread(target=go) for _ in range(8)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert sorted(results) == [False] * 7 + [True]


def test_concurrent_executions_of_one_email_send_one_provider_request(m: AID) -> None:
    connection, agent, _, task, event, skill = ready(m)
    m.script(DRAFTS, CREATED, 201)
    outcomes: list[ExecutionStatus] = []
    barrier = threading.Barrier(6)

    def go() -> None:
        barrier.wait()
        outcomes.append(call(m, connection, agent, skill, task).execution.status)

    workers = [threading.Thread(target=go) for _ in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert len(posts(m)) == 1 and not sent(m)
    assert ledger_row(m, event.id).state is DraftState.CREATED
    assert outcomes.count(ExecutionStatus.SUCCEEDED) >= 1


# ---------------------------------------------------------------- the answer must be stored before success


@pytest.mark.parametrize("mode", ["raises", "returns_none"])
def test_a_draft_whose_id_cannot_be_stored_is_never_reported_as_succeeded(
    m: AID, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    connection, agent, _, task, event, skill = ready(m)
    real = m.drafts.finish

    def finish(*a: Any, **kw: Any) -> Any:
        if kw.get("state") is DraftState.CREATED:
            if mode == "raises":
                raise RuntimeError("database down")
            return None
        return real(*a, **kw)

    monkeypatch.setattr(m.drafts, "finish", finish)
    m.script(DRAFTS, CREATED, 201)
    out = call(m, connection, agent, skill, task)
    assert out.execution.status is ExecutionStatus.FAILED
    assert out.execution.error_code == "draft_record_failed" and out.output is None
    row = ledger_row(m, event.id)
    assert row.state is DraftState.UNCERTAIN and row.provider_draft_id is None
    monkeypatch.undo()  # the database is back: still nobody asks the provider again
    again = call(m, connection, agent, skill, task)
    assert again.execution.error_code == "draft_outcome_uncertain" and len(posts(m)) == 1
    assert not sent(m)


def test_a_crash_immediately_after_dispatch_is_uncertain_and_never_retried(m: AID) -> None:
    connection, agent, _, task, event, skill = ready(m)
    row = m.drafts.begin(
        OWNER, event_id=event.id, channel_id=m.chan_repo.list_channels(OWNER)[0].id,
        task_id=task.id, agent_id=agent,
    )[0]  # fmt: skip
    claim = DraftClaim(
        principal=OWNER, operation_id=row.id, task_id=task.id, event_id=event.id,
        channel_id=row.channel_id, inbox_id=IDENTITY,
    )  # fmt: skip
    assert LedgerDraftGate(m.chan_repo, m.drafts).authorize(
        claim
    )  # dispatched; then the process dies
    assert ledger_row(m, event.id).state is DraftState.UNCERTAIN
    m.script(DRAFTS, CREATED, 201)
    after = call(m, connection, agent, skill, task)  # the restarted worker / retried task
    assert after.execution.error_code == "draft_outcome_uncertain" and not posts(m)


def test_operation_ids_are_real_uuids_from_the_ledger(m: AID) -> None:
    claim, event = operation(m)
    assert isinstance(claim.operation_id, UUID) and claim.operation_id == ledger_row(m, event.id).id
    assert MAIL  # (the mailbox prefix is only used to script the scripted provider)
