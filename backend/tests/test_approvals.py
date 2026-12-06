# ruff: noqa: E501, F811
"""PIB-5 human approvals (offline): sensitive tools pause the task before they run; only a human owner
of the same tenant, other than the requester, decides, for the exact payload; single use, expiry,
revocation, retries and direct executor calls cannot get around it. In-memory stores, mocked Google."""

import threading
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.api.client.tasks import get_task_service
from app.connectors import gmail
from app.connectors.executor import approval_digest
from app.connectors.models import ExecutionStatus, InvokeRequest, ToolDefinition, ToolRisk
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantRole,
)
from app.skills.errors import ConflictError
from app.tasks.models import (
    ALLOWED,
    ApprovalDecision,
    ApprovalStatus,
    EventType,
    StepStatus,
    TaskCancel,
    TaskStatus,
    can_move,
)
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER, principal
from tests.test_task_runner import HOOKS, SEARCH, Rig

DRAFT = "gmail.create_draft"
DRAFT_ARGS = {"to": ["a@example.com"], "subject": "Hello", "body": "SENSITIVE-BODY"}
OWNER2_ID = UUID("00000000-0000-4000-8000-0000000007a1")
OWNER2 = principal(TENANT_A, TenantRole.OWNER, OWNER2_ID)


class Approvals:
    def __init__(self) -> None:
        self.rig = Rig()
        e = self.rig.env
        e.w.app.dependency_overrides[get_task_service] = lambda: self.rig.tasks
        e.w.users.add(OWNER2_ID)
        e.w.memberships.add(OWNER2_ID, TENANT_A, TenantRole.OWNER)
        e.w.tokens["owner2"] = e.w.verifier.issue(OWNER2_ID)
        self.skill = e.skill(self.rig.agent, [DRAFT])
        e.google.responses[f"{gmail.API}/drafts"] = Response(200, json={"id": "d1"})
        self.tasks = self.rig.tasks

    def drafts(self) -> int:
        return len([r for r in self.rig.env.google.requests if r.url.path.endswith("/drafts")])

    def task(
        self, args: dict[str, Any] | None = None, scope: list[str] | None = None, **kw: Any
    ) -> Any:
        step = self.rig.call(DRAFT, args or DRAFT_ARGS, skill=self.skill)
        return self.rig.task([step], scope=scope or [DRAFT], **kw)

    def run(self, who: Any = MEMBER, worker: str = "w1") -> Any:
        return self.rig.runner.run_once(who, worker)

    def pending(self, task_id: UUID) -> Any:
        [approval] = self.tasks.list_approvals(
            OWNER, task_id=task_id, status=ApprovalStatus.PENDING
        )
        return approval

    def approve(self, approval: Any, who: Any = OWNER, digest: str | None = None) -> Any:
        return self.tasks.approve(
            who, approval.id, ApprovalDecision(payload_digest=digest or approval.payload_digest)
        )

    def reject(self, approval: Any, who: Any = OWNER, reason: str | None = None) -> Any:
        return self.tasks.reject(
            who,
            approval.id,
            ApprovalDecision(payload_digest=approval.payload_digest, reason=reason),
        )

    def events(self, task_id: UUID) -> list[str]:
        return [e.type.value for e in self.tasks.events(OWNER, task_id)]

    def send(
        self, method: str, path: str, user: str | None, body: object = None, tenant: UUID = TENANT_A
    ) -> Response:
        return self.rig.env.send(method, tenant, path, user, body)


@pytest.fixture
def ap() -> Approvals:
    HOOKS.clear()
    return Approvals()


# ---------------------------------------------------------------------------- classification


def test_every_tool_is_classified_and_the_gmail_draft_is_sensitive() -> None:
    risks = {t.id: t.risk for t in gmail.TOOLS}
    assert risks == {
        "gmail.list_messages": ToolRisk.READ,
        "gmail.search_messages": ToolRisk.READ,
        "gmail.get_message": ToolRisk.READ,
        "gmail.create_draft": ToolRisk.SENSITIVE,  # writes into an external system (PIB-5)
        "gmail.send_message": ToolRisk.SENSITIVE,  # external outbound mail: approval gate
    }
    fields = {k: v for k, v in gmail.TOOLS[0].model_dump().items() if k != "risk"}
    with pytest.raises(
        ValueError
    ):  # there is no default: an unclassified tool cannot be registered
        ToolDefinition(**fields)


def test_the_task_lifecycle_has_a_pause_state_with_only_the_intended_exits() -> None:
    waiting = TaskStatus.AWAITING_APPROVAL
    assert can_move(TaskStatus.RUNNING, waiting)
    assert ALLOWED[waiting] == frozenset(
        {TaskStatus.QUEUED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    )
    assert not can_move(waiting, TaskStatus.RUNNING)  # a worker claims it only after approval
    assert not can_move(waiting, TaskStatus.COMPLETED)


# ---------------------------------------------------------------------------- pause, approve, resume


def test_a_sensitive_step_pauses_the_task_and_persists_an_exact_bound_request(
    ap: Approvals,
) -> None:
    task = ap.task()
    report = ap.run()
    assert (report.outcome, report.steps_run) == ("awaiting_approval", 0)
    assert ap.drafts() == 0  # nothing ran, and no credential was opened for it
    paused = ap.tasks.get(OWNER, task.id)
    assert paused.status is TaskStatus.AWAITING_APPROVAL and paused.claimed_by is None
    assert [s.status for s in ap.tasks.steps(OWNER, task.id)] == [StepStatus.PENDING]
    approval = ap.pending(task.id)
    step = ap.tasks.steps(OWNER, task.id)[0]
    assert (approval.tenant_id, approval.task_id, approval.step_id) == (TENANT_A, task.id, step.id)
    assert (approval.agent_id, approval.tool_id, approval.tool_version) == (ap.rig.agent, DRAFT, 1)
    assert approval.connection_id == ap.rig.connection.id and approval.payload == DRAFT_ARGS
    assert approval.requested_by == MEMBER.user_id and approval.decided_by is None
    expected = approval_digest(
        gmail.TOOLS[3], ap.rig.agent, ap.rig.connection.id, task.id, DRAFT_ARGS
    )
    assert approval.payload_digest == expected and approval.expires_at > ap.rig.env.clock.now()
    assert [e.error_code for e in ap.rig.env.repo._executions] == ["approval_required"]
    assert ap.rig.env.repo._executions[0].status is ExecutionStatus.DENIED
    assert ap.events(task.id)[-3:] == [
        "step.started",
        "approval.requested",
        "task.awaiting_approval",
    ]
    assert ap.run().outcome == "idle"  # a paused task is not claimable


def test_a_read_tool_needs_no_approval(ap: Approvals) -> None:
    task = ap.rig.task([ap.rig.call(SEARCH, {"query": "q"})], scope=[SEARCH])
    assert ap.run().outcome == "completed" and ap.tasks.list_approvals(OWNER) == []
    assert ap.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED


def test_approval_resumes_and_the_action_runs_exactly_once(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    decided = ap.approve(approval, OWNER2)
    assert (decided.status, decided.decided_by) == (ApprovalStatus.APPROVED, OWNER2_ID)
    queued = ap.tasks.get(OWNER, task.id)
    assert (
        queued.status is TaskStatus.QUEUED and queued.max_attempts == 4
    )  # a pause is no failed attempt
    assert ap.drafts() == 0  # approving does not execute anything by itself
    report = ap.run(worker="w2")
    assert (report.outcome, report.attempt) == ("completed", 2)
    assert ap.drafts() == 1
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.CONSUMED
    assert [e.status.value for e in ap.rig.env.repo._executions] == ["denied", "succeeded"]
    assert ap.events(task.id) == [
        "task.created", "task.assigned", "task.queued", "task.started", "step.started",
        "approval.requested", "task.awaiting_approval", "approval.approved", "task.queued",
        "task.started", "step.started", "approval.consumed", "step.completed", "task.completed",
    ]  # fmt: skip


def test_a_rejection_prevents_execution_and_fails_the_task(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    rejected = ap.reject(approval, OWNER2, reason="not to this person")
    assert (rejected.status, rejected.decision_reason) == (
        ApprovalStatus.REJECTED,
        "not to this person",
    )
    failed = ap.tasks.get(OWNER, task.id)
    assert (failed.status, failed.error_code) == (TaskStatus.FAILED, "approval_rejected")
    assert [s.status for s in ap.tasks.steps(OWNER, task.id)] == [StepStatus.CANCELLED]
    assert ap.run().outcome == "idle" and ap.drafts() == 0
    assert ap.events(task.id)[-2:] == ["approval.rejected", "task.failed"]


def test_a_decision_that_lands_before_the_pause_is_not_lost(ap: Approvals) -> None:
    task = ap.task()
    decided: list[Any] = []

    def approve_in_the_gap() -> None:  # between "approval requested" and "task paused"
        HOOKS.clear()
        [approval] = ap.tasks.list_approvals(OWNER, task_id=task.id)
        decided.append(ap.approve(approval, OWNER2))

    # the executor asks for approval, then (before the runner pauses) a human approves
    original = ap.tasks.await_approval

    def await_after_decision(*a: Any, **k: Any) -> str:
        approve_in_the_gap()
        return original(*a, **k)

    ap.tasks.await_approval = await_after_decision  # type: ignore[method-assign]
    report = ap.run()
    assert report.outcome == "completed" and ap.drafts() == 1 and decided
    assert ap.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED


# ---------------------------------------------------------------------------- who may decide


def test_only_a_human_owner_of_the_same_tenant_other_than_the_requester_may_decide(
    ap: Approvals,
) -> None:
    task = ap.task()
    ap.run(OWNER)  # an owner's own call: they are the requester
    approval = ap.pending(task.id)
    digest = ApprovalDecision(payload_digest=approval.payload_digest)
    for who in (VIEWER, MEMBER):  # a member, like the dispatcher's service identity, never decides
        with pytest.raises(PermissionDeniedError):
            ap.tasks.approve(who, approval.id, digest)
    with pytest.raises(PermissionDeniedError):  # nobody approves their own restricted action
        ap.tasks.approve(OWNER, approval.id, digest)
    with pytest.raises(TenantNotFoundError):  # another tenant's owner cannot even see it
        ap.tasks.approve(OWNER_B, approval.id, digest)
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.PENDING
    assert ap.approve(approval, OWNER2).status is ApprovalStatus.APPROVED


def test_the_http_decision_routes_enforce_the_same_rules(ap: Approvals) -> None:
    task = ap.task()
    ap.run(MEMBER)
    approval = ap.pending(task.id)
    base = f"/approvals/{approval.id}"
    body = {"payload_digest": approval.payload_digest}
    assert ap.send("POST", f"{base}/approve", None, body).status_code == 401
    assert ap.send("POST", f"{base}/approve", "viewer_a", body).status_code == 403
    assert (
        ap.send("POST", f"{base}/approve", "member_a", body).status_code == 403
    )  # the requester, and a member
    assert ap.send("POST", f"{base}/approve", "outsider", body).status_code == 404
    assert (
        ap.send("POST", f"{base}/approve", "viewer_a", body, TENANT_B).status_code == 404
    )  # owner of B only
    for bad in (
        {},
        {"payload_digest": "x"},
        {**body, "tenant_id": str(TENANT_B)},
        {**body, "approved": True},
    ):
        assert ap.send("POST", f"{base}/approve", "owner_a", bad).status_code == 422
    stale = ap.send("POST", f"{base}/approve", "owner_a", {"payload_digest": "0" * 64})
    assert stale.status_code == 409 and stale.json() == {"detail": "Conflict"}
    ok = ap.send("POST", f"{base}/approve", "owner_a", {**body, "reason": "checked the draft"})
    assert (
        ok.status_code == 200 and ok.json()["status"] == "approved" and "tenant_id" not in ok.json()
    )
    assert (
        ap.send("POST", f"{base}/approve", "owner_a", body).status_code == 409
    )  # a duplicate decision


def test_viewers_cannot_read_approvals_and_other_tenants_see_none(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    assert ap.send("GET", "/approvals", "viewer_a").status_code == 403
    listed = ap.send("GET", f"/approvals?status=pending&task_id={task.id}", "member_a").json()
    assert [a["id"] for a in listed] == [str(approval.id)] and listed[0][
        "payload"
    ] == DRAFT_ARGS  # what the human is shown
    assert (
        ap.send("GET", f"/approvals/{approval.id}", "owner_a").json()["payload_digest"]
        == approval.payload_digest
    )
    assert ap.send("GET", "/approvals", "viewer_a", None, TENANT_B).json() == []
    assert (
        ap.send("GET", f"/approvals/{approval.id}", "viewer_a", None, TENANT_B).status_code == 404
    )
    assert ap.send("GET", "/approvals/not-a-uuid", "owner_a").status_code == 404


# ---------------------------------------------------------------------------- the payload is the approval


def test_a_decision_must_name_the_digest_of_the_payload_that_was_shown(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    with pytest.raises(ConflictError):
        ap.approve(approval, OWNER2, digest="f" * 64)
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.PENDING


def test_an_approval_does_not_cover_a_changed_payload_another_task_or_another_agent_of_the_call(
    ap: Approvals,
) -> None:
    first = ap.task()
    ap.run()
    ap.approve(ap.pending(first.id), OWNER2)
    other = ap.task(
        {**DRAFT_ARGS, "to": ["someone-else@example.com"]}
    )  # same everything but the payload
    twin = ap.task()  # the very same payload, a different task (a delegated or re-created copy)
    for n in range(3):  # claim order among equal-age tasks is not the point
        ap.run(worker=f"w-{n}")
    assert ap.tasks.get(OWNER, first.id).status is TaskStatus.COMPLETED
    for task in (other, twin):
        assert (
            ap.tasks.get(OWNER, task.id).status is TaskStatus.AWAITING_APPROVAL
        )  # each needs its own
    assert ap.drafts() == 1
    assert len(ap.tasks.list_approvals(OWNER, status=ApprovalStatus.PENDING)) == 2


# ---------------------------------------------------------------------------- expired, duplicate, revoked, stale


def test_an_expired_approval_cannot_be_decided_and_the_waiting_task_fails(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    ap.rig.env.clock.advance(seconds=86_401)
    with pytest.raises(ConflictError):
        ap.approve(approval, OWNER2)
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.EXPIRED
    gone = ap.tasks.get(OWNER, task.id)
    assert (gone.status, gone.error_code) == (TaskStatus.FAILED, "approval_expired")
    assert ap.events(task.id)[-2:] == ["approval.expired", "task.failed"] and ap.drafts() == 0


def test_an_approval_that_waits_too_long_before_use_expires_and_a_fresh_one_is_needed(
    ap: Approvals,
) -> None:
    task = ap.task()
    ap.run()
    first = ap.pending(task.id)
    ap.approve(first, OWNER2)
    ap.rig.env.clock.advance(seconds=86_401)  # approved, but nobody ran the task in time
    report = ap.run(worker="w2")
    assert report.outcome == "awaiting_approval" and ap.drafts() == 0
    assert ap.tasks.get_approval(OWNER, first.id).status is ApprovalStatus.EXPIRED
    second = ap.pending(task.id)
    assert second.id != first.id
    ap.approve(second, OWNER2)
    assert ap.run(worker="w3").outcome == "completed" and ap.drafts() == 1


def test_decisions_are_final_duplicates_and_late_or_contradicting_ones_change_nothing(
    ap: Approvals,
) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    ap.reject(approval, OWNER2)
    for later in (
        lambda: ap.approve(approval, OWNER2),
        lambda: ap.reject(approval, OWNER2),
        lambda: ap.tasks.revoke_approval(OWNER2, approval.id),
    ):
        with pytest.raises(ConflictError):
            later()
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.REJECTED
    assert ap.tasks.get(OWNER, task.id).error_code == "approval_rejected"


def test_a_revoked_approval_cannot_run_and_the_next_attempt_asks_again(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    ap.approve(approval, OWNER2)
    revoked = ap.tasks.revoke_approval(OWNER, approval.id)  # consent withdrawn before use
    assert revoked.status is ApprovalStatus.REVOKED
    report = ap.run(worker="w2")
    assert report.outcome == "awaiting_approval" and ap.drafts() == 0
    fresh = ap.pending(task.id)
    assert fresh.id != approval.id and "approval.revoked" in ap.events(task.id)
    with pytest.raises(ConflictError):  # only an approved, unused approval can be revoked
        ap.tasks.revoke_approval(OWNER, fresh.id)
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            ap.tasks.revoke_approval(who, approval.id)


def test_cancelling_the_task_revokes_its_open_approvals(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    ap.tasks.cancel(OWNER, task.id, TaskCancel())
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.REVOKED
    with pytest.raises(ConflictError):
        ap.approve(approval, OWNER2)  # a stale decision on a cancelled task
    assert ap.events(task.id)[-2:] == ["task.cancelled", "approval.revoked"] and ap.drafts() == 0


# ---------------------------------------------------------------------------- no bypass


def test_a_retry_after_an_approved_call_failed_needs_a_new_decision(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    ap.approve(ap.pending(task.id), OWNER2)
    ap.rig.env.google.responses[f"{gmail.API}/drafts"] = Response(503, text="down")
    assert ap.run(worker="w2").outcome == "retrying"  # the approval was spent by that attempt
    ap.rig.env.google.responses[f"{gmail.API}/drafts"] = Response(200, json={"id": "d1"})
    ap.rig.env.clock.advance(seconds=300)
    assert ap.run(worker="w3").outcome == "awaiting_approval"  # a retry is not a loophole
    assert ap.drafts() == 1  # only the one approved attempt ever reached the provider
    again = ap.pending(task.id)
    assert ap.tasks.get_approval(OWNER, again.id).status is ApprovalStatus.PENDING


def test_a_rejected_payload_cannot_be_asked_for_again_on_the_same_task(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    ap.reject(ap.pending(task.id), OWNER2)
    asked = ap.rig.env.repo  # the executor refuses a payload a human already rejected
    result = ap.rig.env.executor.invoke(
        MEMBER,
        InvokeRequest(
            tool_id=DRAFT,
            connection_id=ap.rig.connection.id,
            agent_id=ap.rig.agent,
            skill_id=ap.skill,
            task_id=task.id,
            input=DRAFT_ARGS,
        ),
    )
    assert asked and result.execution.status is ExecutionStatus.DENIED
    assert (
        result.execution.error_code in {"task_mismatch", "approval_rejected"} and ap.drafts() == 0
    )


def test_the_executor_alone_cannot_be_used_to_skip_the_approval(ap: Approvals) -> None:
    task = ap.task()
    env = ap.rig.env

    def direct(args: dict[str, Any], task_id: UUID | None = task.id) -> Any:
        return env.executor.invoke(
            MEMBER,
            InvokeRequest(
                tool_id=DRAFT,
                connection_id=ap.rig.connection.id,
                agent_id=ap.rig.agent,
                skill_id=ap.skill,
                task_id=task_id,
                input=args,
            ),
        )

    first = direct(DRAFT_ARGS)
    assert (first.execution.status, first.execution.error_code) == (
        ExecutionStatus.DENIED,
        "approval_required",
    )
    assert first.approval_id is not None and ap.drafts() == 0
    assert (
        direct(DRAFT_ARGS).approval_id == first.approval_id
    )  # asking again does not multiply requests
    assert (
        direct(DRAFT_ARGS, None).execution.error_code == "task_scope_missing"
    )  # no task: no scope, no run
    ap.approve(ap.tasks.get_approval(OWNER, first.approval_id), OWNER2)
    changed = direct({**DRAFT_ARGS, "body": "something else"})  # a swapped payload
    assert changed.execution.error_code == "approval_required" and ap.drafts() == 0
    ok = direct(DRAFT_ARGS)
    assert ok.execution.status is ExecutionStatus.SUCCEEDED and ap.drafts() == 1
    replay = direct(DRAFT_ARGS)  # the approval was single use
    assert replay.execution.error_code == "approval_required" and ap.drafts() == 1


def test_a_missing_task_repository_fails_closed_for_sensitive_tools(ap: Approvals) -> None:
    from app.connectors.executor import ToolExecutor

    env = ap.rig.env
    blind = ToolExecutor(env.repo, env.registry, env.service, env.agents, env.skills, None)
    task = ap.task()
    with pytest.raises(TenantNotFoundError):  # a task it cannot look up is a task it cannot run for
        blind.invoke(
            MEMBER,
            InvokeRequest(
                tool_id=DRAFT,
                connection_id=ap.rig.connection.id,
                agent_id=ap.rig.agent,
                skill_id=ap.skill,
                task_id=task.id,
                input=DRAFT_ARGS,
            ),
        )
    assert ap.drafts() == 0


def test_two_executors_racing_for_one_approval_run_the_action_once(ap: Approvals) -> None:
    task = ap.task()
    env = ap.rig.env
    first = env.executor.invoke(
        MEMBER,
        InvokeRequest(
            tool_id=DRAFT,
            connection_id=ap.rig.connection.id,
            agent_id=ap.rig.agent,
            skill_id=ap.skill,
            task_id=task.id,
            input=DRAFT_ARGS,
        ),
    )
    ap.approve(ap.tasks.get_approval(OWNER, first.approval_id), OWNER2)  # type: ignore[arg-type]
    results: list[Any] = []
    barrier = threading.Barrier(8)

    def go() -> None:
        barrier.wait()
        results.append(
            env.executor.invoke(
                MEMBER,
                InvokeRequest(
                    tool_id=DRAFT,
                    connection_id=ap.rig.connection.id,
                    agent_id=ap.rig.agent,
                    skill_id=ap.skill,
                    task_id=task.id,
                    input=DRAFT_ARGS,
                ),
            )
        )

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.execution.status for r in results].count(ExecutionStatus.SUCCEEDED) == 1
    assert ap.drafts() == 1


def test_two_humans_deciding_at_once_one_decision_wins(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def decide(approve: bool) -> None:
        barrier.wait()
        try:
            (ap.approve if approve else ap.reject)(approval, OWNER2)
            outcomes.append("won")
        except ConflictError:
            outcomes.append("lost")

    threads = [threading.Thread(target=decide, args=(flag,)) for flag in (True, False)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["lost", "won"]
    final = ap.tasks.get_approval(OWNER, approval.id)
    assert final.status in {ApprovalStatus.APPROVED, ApprovalStatus.REJECTED}


# ---------------------------------------------------------------------------- limits and the event history


def test_resuming_never_exceeds_the_attempt_cap(ap: Approvals) -> None:
    task = ap.task(max_attempts=10)
    ap.run()
    stored = ap.rig.env.task_repo._tasks[(TENANT_A, task.id)]
    ap.rig.env.task_repo._tasks[(TENANT_A, task.id)] = stored.model_copy(update={"attempts": 10})
    ap.approve(ap.pending(task.id), OWNER2)
    failed = ap.tasks.get(OWNER, task.id)
    assert (failed.status, failed.error_code) == (
        TaskStatus.FAILED,
        "attempts_exhausted",
    ) and ap.drafts() == 0


def test_approval_events_name_ids_and_digests_never_the_payload(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    ap.approve(approval, OWNER2)
    ap.run(worker="w2")
    events = ap.tasks.events(OWNER, task.id)
    approval_events = [e for e in events if e.type.value.startswith("approval.")]
    assert [e.type for e in approval_events] == [
        EventType.APPROVAL_REQUESTED,
        EventType.APPROVAL_APPROVED,
        EventType.APPROVAL_CONSUMED,
    ]
    assert all(
        e.data["approval_id"] == str(approval.id)
        and e.data["payload_digest"] == approval.payload_digest
        for e in approval_events
    )
    assert (
        approval_events[1].actor_id == OWNER2_ID and approval_events[0].actor_id == MEMBER.user_id
    )
    assert "SENSITIVE-BODY" not in " ".join(str(e.data) for e in events)


def test_approvals_are_tenant_isolated_at_the_repository(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    repo = ap.rig.env.task_repo
    assert repo.get_approval(OWNER_B, approval.id) is None
    assert repo.list_approvals(OWNER_B, status=None, task_id=None, limit=10) == []
    assert repo.consume_approval(OWNER_B, task.id, approval.payload_digest) is None
    assert repo.decide_approval(OWNER_B, approval.id, approve=True, reason=None) is None
    assert repo.revoke_approval(OWNER_B, approval.id) is None
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.PENDING
    assert uuid4() != approval.id


def test_rejection_follows_the_same_rules_and_records_who_decided(ap: Approvals) -> None:
    task = ap.task()
    ap.run()
    approval = ap.pending(task.id)
    body = {"payload_digest": approval.payload_digest}
    path = f"/approvals/{approval.id}/reject"
    assert ap.send("POST", path, "viewer_a", body).status_code == 403
    assert ap.send("POST", path, "member_a", body).status_code == 403
    with pytest.raises(TenantNotFoundError):
        ap.tasks.reject(OWNER_B, approval.id, ApprovalDecision(**body))
    assert ap.send("POST", path, "viewer_a", body, TENANT_B).status_code == 404
    assert ap.tasks.get_approval(OWNER, approval.id).status is ApprovalStatus.PENDING
    rejected = ap.tasks.reject(OWNER2, approval.id, ApprovalDecision(**body, reason="not this"))
    assert (rejected.status, rejected.decided_by) == (ApprovalStatus.REJECTED, OWNER2_ID)
    [event] = [e for e in ap.tasks.events(OWNER, task.id) if e.type is EventType.APPROVAL_REJECTED]
    assert event.actor_id == OWNER2_ID and event.data["approval_id"] == str(approval.id)
    with pytest.raises(ConflictError):  # a decided request cannot be decided again
        ap.approve(approval, OWNER2)


# ------------------------------------------------------- a send that may have gone out is never offered again

SEND = "gmail.send_message"
MAIL = {"to": ["a@example.test"], "subject": "s", "text": "t"}


def _sending(ap: Approvals, status: int) -> tuple[Any, Any]:
    env = ap.rig.env
    ap.rig.connection = env.connect(scopes=[gmail.SEND], label="Sender")
    env.service.grant(OWNER, ap.rig.connection.id, ap.rig.agent)
    del env.google.responses[f"{gmail.API}/messages"]  # the fake matches by prefix
    skill = env.skill(ap.rig.agent, [SEND])
    ap.rig.env.google.responses[f"{gmail.API}/messages/send"] = Response(
        status, json={"id": "s1", "threadId": "t1"}
    )
    task = ap.rig.task([ap.rig.call(SEND, MAIL, skill=skill)], scope=[SEND])

    def invoke(**changed: str) -> Any:
        return ap.rig.env.executor.invoke(
            MEMBER,
            InvokeRequest(
                tool_id=SEND,
                connection_id=ap.rig.connection.id,
                agent_id=ap.rig.agent,
                skill_id=skill,
                task_id=task.id,
                input={**MAIL, **changed},
            ),
        )

    return task, invoke


def _sends(ap: Approvals) -> int:
    return len([r for r in ap.rig.env.google.requests if r.url.path.endswith("/messages/send")])


def _run_approved(ap: Approvals, task: Any) -> Any:
    ap.run()
    ap.approve(ap.pending(task.id), OWNER2)
    return ap.run(worker="w2")


def test_an_unclear_send_is_not_offered_for_approval_again(ap: Approvals) -> None:
    task, invoke = _sending(ap, 503)  # the provider may or may not have taken it
    assert _run_approved(ap, task).outcome == "retrying"
    ap.rig.env.clock.advance(seconds=300)
    assert ap.run(worker="w3").outcome == "failed"
    assert ap.tasks.get(OWNER, task.id).error_code == "outcome_unknown"
    assert ap.tasks.list_approvals(OWNER, task_id=task.id, status=ApprovalStatus.PENDING) == []
    assert _sends(ap) == 1


def test_a_send_the_provider_refused_may_be_approved_again(ap: Approvals) -> None:
    task, _ = _sending(ap, 429)  # rate limited: provably not sent
    assert _run_approved(ap, task).outcome == "retrying"
    ap.rig.env.clock.advance(seconds=300)
    assert ap.run(worker="w3").outcome == "awaiting_approval" and _sends(ap) == 1


def test_a_worker_that_died_after_using_the_approval_is_not_offered_it_again(ap: Approvals) -> None:
    task, invoke = _sending(ap, 200)
    ap.run()
    approval = ap.pending(task.id)
    ap.approve(approval, OWNER2)
    ap.rig.env.task_repo.consume_approval(MEMBER, task.id, approval.payload_digest)
    assert invoke().execution.error_code == "outcome_unknown"
    assert invoke(text="reworded").execution.error_code == "outcome_unknown" and _sends(ap) == 0


def test_an_email_already_sent_by_this_task_is_not_offered_again(ap: Approvals) -> None:
    task, invoke = _sending(ap, 200)
    # as a worker that died after the send, before the step was saved: the task is still open
    ap.approve(ap.tasks.get_approval(OWNER, invoke().approval_id), OWNER2)
    assert invoke().execution.status is ExecutionStatus.SUCCEEDED
    assert invoke().execution.error_code == "already_sent" and _sends(ap) == 1
    assert (
        invoke(text="another").execution.error_code == "approval_required"
    )  # a different email may
