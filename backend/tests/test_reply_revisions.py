# ruff: noqa: E501, S101, F811
"""S4-T13 pre-live gap closure, offline: revising / renewing a draft proposal, uncertain-send resolution evidence.
Real planner, task service, approval gate, executor, reply repository and runner over in-memory stores and a scripted
provider transport. Nothing here reaches a mailbox, a model or a real email."""

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from app.comms.replies import UNCERTAIN, ReplyStatus
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantRole
from app.skills.errors import ConflictError
from app.tasks.models import ApprovalStatus, EventType
from tests.test_agentidentity import AID
from tests.test_agentidentity_draft import run
from tests.test_connectors import MEMBER, OWNER, OWNER_B, principal
from tests.test_draft_approval import Flow, f, m  # noqa: F401 - fixtures


def revise(f: Flow, p: Any, who: Any = OWNER, **edit: str) -> Any:
    return f.replies.revise(who, f.svc, p.id, **edit)


def expired(f: Flow) -> Any:
    """A proposal whose approval was given and then lapsed; the original stays untouched."""
    p = f.proposed()
    run(f.m)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    f.m.clock.advance(seconds=25 * 3600)
    run(f.m)
    assert f.replies.review(OWNER, p.id).state == "EXPIRED"
    return p


def test_an_expired_approval_is_renewed_as_a_new_immutable_proposal_and_needs_a_new_decision(
    f: Flow,
) -> None:
    p = expired(f)
    new = revise(f, p)
    assert new.id != p.id and new.payload_digest != p.payload_digest
    assert (new.subject, new.body, new.recipient) == (p.subject, p.body, p.recipient)
    assert new.approval_id != p.approval_id and new.status is ReplyStatus.PENDING
    old = f.m.reply_repo.get(f.svc.principal, p.id)
    assert old is not None
    assert (old.body, old.payload_digest, old.approval_id) == (
        p.body,
        p.payload_digest,
        p.approval_id,
    )
    assert (
        f.m.tasks.get_approval(OWNER, p.approval_id).status is ApprovalStatus.EXPIRED
    )  # never revived
    assert f.replies.review(OWNER, p.id).state == "SUPERSEDED"
    assert f.replies.review(OWNER, p.id).superseded_by == new.id
    assert f.replies.review(OWNER, new.id).previous_id == p.id
    with pytest.raises(ConflictError):
        f.replies.approve(OWNER, p.id, p.payload_digest)  # the old one authorizes nothing
    run(f.m)
    assert f.sends() == []  # renewing is not approving
    f.replies.approve(OWNER, new.id, new.payload_digest)
    run(f.m)
    assert len(f.sends()) == 1 and f.replies.sync(f.svc) >= 1


def test_revising_twice_with_the_same_content_is_one_revision(f: Flow) -> None:
    p = expired(f)
    assert revise(f, p).id == revise(f, p).id
    assert len(f.m.reply_repo.list_replies(f.svc.principal, None, 10)) == 2


def test_an_edit_gets_its_own_snapshot_and_a_previous_approval_cannot_authorize_it(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    f.replies.approve(OWNER, p.id, p.payload_digest)  # approved, not yet sent
    new = revise(f, p, body="A different, reviewed body.")
    assert new.body == "A different, reviewed body." and new.payload_digest != p.payload_digest
    assert f.m.tasks.get_approval(OWNER, p.approval_id).status is ApprovalStatus.REVOKED
    with pytest.raises(ConflictError):
        f.replies.approve(
            OWNER, new.id, p.payload_digest
        )  # the old hash does not cover the new content
    run(f.m)
    assert f.sends() == []  # the old authorization is gone and the new one is not given yet
    f.replies.approve(OWNER, new.id, new.payload_digest)
    run(f.m)
    [sent] = f.sends()
    assert b"A different, reviewed body." in sent.content and p.body.encode() not in sent.content


def test_editing_a_pending_proposal_rejects_the_old_pending_approval(f: Flow) -> None:
    p = f.proposed()
    new = revise(f, p, subject="Re: Another subject")
    assert new.subject == "Re: Another subject"
    assert f.m.tasks.get_approval(OWNER, p.approval_id).status is ApprovalStatus.REJECTED
    run(f.m)
    f.replies.sync(f.svc)
    stored = f.m.reply_repo.get(f.svc.principal, p.id)
    assert f.sends() == [] and stored is not None and stored.status is not ReplyStatus.SENT


def test_what_cannot_be_revised(f: Flow) -> None:
    p = f.proposed()
    with pytest.raises(ConflictError):
        revise(f, p)  # nothing changed and nothing lapsed
    for who in (MEMBER,):
        with pytest.raises(PermissionDeniedError):
            revise(f, p, who, body="x")
    with pytest.raises(TenantNotFoundError):
        revise(f, p, OWNER_B, body="x")  # another tenant cannot see it
    with pytest.raises(ConflictError):
        revise(f, p, body="  ")  # nothing to send
    with pytest.raises(ConflictError):
        revise(f, p, subject="two\nlines")
    assert (
        f.m.tasks.get_approval(OWNER, p.approval_id).status is ApprovalStatus.PENDING
    )  # refused edits changed nothing
    f.replies.reject(OWNER, p.id, "no")
    with pytest.raises(ConflictError):
        revise(f, p, body="again")  # a rejection is final
    s = Flow(AID())
    sp = s.proposed()
    run(s.m)
    s.replies.approve(OWNER, sp.id, sp.payload_digest)
    run(s.m)
    s.replies.sync(s.svc)
    assert s.proposal().status is ReplyStatus.SENT
    with pytest.raises(ConflictError):
        revise(s, sp, body="after the send")  # a sent email is never revised


def test_a_blocked_proposal_cannot_be_revised(m: AID) -> None:
    b = Flow(m, can_send=False)
    b.replies.collect(b.svc)
    with pytest.raises(ConflictError):
        revise(b, b.proposal(), body="x")


def test_concurrent_different_revisions_produce_exactly_one(f: Flow) -> None:
    p = expired(f)
    results: list[Any] = []

    def go(body: str) -> None:
        try:
            results.append(revise(f, p, body=body))
        except ConflictError as e:
            results.append(e)

    threads = [threading.Thread(target=go, args=(f"Body {i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    made = [r for r in results if not isinstance(r, ConflictError)]
    assert len(made) >= 1 and len({r.id for r in made}) == 1
    assert len({r.body for r in made}) == 1  # everyone who succeeded got the same snapshot
    assert len(f.m.reply_repo.list_replies(f.svc.principal, None, 10)) == 2


def test_revising_races_with_approving_without_ever_sending_old_content(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    outcome: dict[str, Any] = {}

    def approve() -> None:
        try:
            outcome["approve"] = f.replies.approve(OWNER, p.id, p.payload_digest)
        except ConflictError as e:
            outcome["approve"] = e

    def edit() -> None:
        try:
            outcome["revise"] = revise(f, p, body="Edited while someone approved.")
        except ConflictError as e:
            outcome["revise"] = e

    ts = [threading.Thread(target=approve), threading.Thread(target=edit)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    run(f.m)
    run(f.m)
    if not isinstance(outcome["revise"], ConflictError):
        assert f.sends() == []  # the old approval can never send once a revision exists
    assert len(f.sends()) <= 1


def test_the_draft_ledger_and_provider_drafts_are_untouched_by_revising(f: Flow) -> None:
    p = expired(f)
    before = len(f.m.requests("/drafts", "POST"))
    revise(f, p, body="Second wording")
    f.replies.collect(f.svc)
    run(f.m)
    assert len(f.m.requests("/drafts", "POST")) == before == 1
    assert f.sends() == []


def test_an_uncertain_send_is_resolved_by_an_owner_with_durable_evidence_and_never_resent(
    f: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = f.proposed()
    run(f.m)
    f.replies.approve(OWNER, p.id, p.payload_digest)
    real = f.m.repo.insert_execution

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("worker died")

    monkeypatch.setattr(f.m.repo, "insert_execution", boom)
    try:
        run(f.m)
    except RuntimeError:
        pass
    monkeypatch.setattr(f.m.repo, "insert_execution", real)
    f.m.clock.advance(seconds=3600)
    for _ in range(3):
        run(f.m)
        f.replies.sync(f.svc)
    assert len(f.sends()) == 1
    review = f.replies.review(OWNER, p.id)
    assert review.state == "SEND_UNCERTAIN" and review.reconcile_hint  # how to check, never a claim
    assert "delivered" not in (review.reconcile_hint or "").lower().replace("not delivered", "")
    with pytest.raises(PermissionDeniedError):
        f.replies.resolve(MEMBER, p.id, delivered=True)
    done = f.replies.resolve(
        OWNER, p.id, delivered=False, note="Sent folder checked: nothing there"
    )
    assert done.status is ReplyStatus.FAILED and done.error_code != UNCERTAIN
    assert done.reviewer_id == p.reviewer_id or done.reviewer_id is not None  # the approver is kept
    assert "resolved by" in (done.decision_reason or "") and "Sent folder checked" in (
        done.decision_reason or ""
    )
    assert str(OWNER.user_id) in (done.decision_reason or "")
    with pytest.raises(ConflictError):
        f.replies.resolve(OWNER, p.id, delivered=True)  # resolved once; history is not rewritten
    assert len(f.sends()) == 1


def test_the_audit_trail_names_who_approved_which_content_and_when(f: Flow) -> None:
    p = f.proposed()
    run(f.m)
    approved = f.replies.approve(OWNER, p.id, p.payload_digest)
    run(f.m)
    approval = f.m.tasks.get_approval(OWNER, p.approval_id)
    assert approval.decided_by == OWNER.user_id and approval.payload_digest == p.payload_digest
    assert (
        approval.decided_at is not None
        and approval.expires_at - approval.created_at == timedelta(hours=24)
    )
    assert approved.reviewer_id == OWNER.user_id and approved.decided_at is not None
    kinds = [e.type.value for e in f.m.tasks.events(OWNER, p.send_task_id, limit=200)]
    assert (
        "approval.requested" in kinds
        and "approval.approved" in kinds
        and "approval.consumed" in kinds
    )


def test_http_revise_and_resolve_follow_the_roles_and_need_a_platform_identity(f: Flow) -> None:
    from tests.rbac_support import TENANT_A, TENANT_B
    from tests.test_channels_identity import Http

    p = expired(f)
    http = Http(f.m)
    http.w.app.state.reply_repository = f.m.reply_repo
    path = f"/replies/{p.id}/revise"
    assert http.send("POST", path, "member_a", {}).status_code == 403  # an owner decides
    assert http.send("POST", path, None, {}).status_code == 401
    assert http.send("POST", path, "owner_a", {"nope": 1}).status_code == 422
    assert http.send("POST", path, "owner_a", {}).status_code == 503  # no platform identity wired
    http.w.app.state.webhook_identities = lambda tenant: f.svc if tenant == TENANT_A else None
    assert http.send("POST", path, "owner_a", {"body": ""}).status_code == 422
    assert http.send("POST", path, "owner_a", {}, tenant=TENANT_B).status_code in (403, 404)
    made = http.send("POST", path, "owner_a", {})
    assert made.status_code == 200 and made.json()["id"] != str(p.id)
    again = http.send("POST", path, "owner_a", {})
    assert again.status_code == 200 and again.json()["id"] == made.json()["id"]
    review = http.send("GET", f"/replies/{p.id}/review", "member_a").json()
    assert review["state"] == "SUPERSEDED" and review["superseded_by"] == made.json()["id"]
    assert (
        http.send("POST", f"/replies/{p.id}/resolve", "owner_a", {"delivered": True}).status_code
        == 409
    )


def test_a_losing_concurrent_revision_leaves_no_orphan_approval_on_the_shared_send_task(
    f: Flow,
) -> None:
    p = expired(f)
    results: list[Any] = []

    def go(body: str) -> None:
        try:
            results.append(revise(f, p, body=body))
        except ConflictError as e:
            results.append(e)

    threads = [threading.Thread(target=go, args=(f"Body {i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    [winner] = {r.id: r for r in results if not isinstance(r, ConflictError)}.values()
    approvals = f.m.task_repo.list_approvals(
        OWNER, status=None, task_id=winner.send_task_id, limit=50
    )
    assert [a.payload_digest for a in approvals] == [
        winner.payload_digest
    ]  # one request, for what was proposed
    assert approvals[0].id == winner.approval_id
    assert approvals[0].payload["text"] == winner.body


def test_other_content_cannot_reach_an_existing_send_task_so_no_orphan_approval_can_exist(
    f: Flow,
) -> None:
    """The loser of a race meets the winner's send task: its idempotency key is bound to the winner's exact
    request, so creating the task fails BEFORE any approval is asked (and the same content asks only once)."""
    p = expired(f)
    winner = revise(f, p, body="Winner body")
    assert p.send_task_id is not None

    def propose(body: str) -> Any:
        return f.replies._propose(
            f.svc, p.send_task_id, p.agent_id, {"event_id": str(p.event_id)}, body,
            subject=p.subject, expect_to=[p.recipient],
        )  # fmt: skip

    with pytest.raises(ConflictError):
        propose("Loser body")
    again = propose("Winner body")  # the same content asked again is the same proposal
    assert again is not None and again.id == winner.id
    approvals = f.m.task_repo.list_approvals(
        OWNER, status=None, task_id=winner.send_task_id, limit=50
    )
    assert [a.payload_digest for a in approvals] == [winner.payload_digest]
    f.replies.approve(OWNER, winner.id, winner.payload_digest)
    run(f.m)
    [sent] = f.sends()
    assert b"Winner body" in sent.content and b"Loser body" not in sent.content


def identities(f: Flow, p: Any) -> tuple[Any, Any, Any, list[Any]]:
    """(requester, editor, approver, the approval events' actors) of one version, as recorded."""
    approval = f.m.tasks.get_approval(OWNER, p.approval_id)
    events = [
        e
        for e in f.m.tasks.events(OWNER, p.send_task_id)
        if e.type in (EventType.APPROVAL_REQUESTED, EventType.APPROVAL_APPROVED)
    ]
    editor = events[0].data.get("edited_by")
    return approval.requested_by, editor, approval.decided_by, [e.actor_id for e in events]


@pytest.mark.parametrize("approver_id", [OWNER.user_id, UUID(int=0x7A1)])
def test_the_editor_is_recorded_apart_from_the_requester_and_the_approver(
    f: Flow, approver_id: UUID
) -> None:
    approver = principal(OWNER.tenant.tenant_id, TenantRole.OWNER, approver_id)
    platform = f.svc.principal.user_id
    first = f.proposed()
    assert identities(f, first)[:3] == (platform, None, None)  # nobody edited the agent's text
    new = revise(f, first, body="Corrected by a person.")  # OWNER edits
    f.replies.approve(approver, new.id, new.payload_digest)  # the editor may be the approver
    assert identities(f, new) == (
        platform,
        str(OWNER.user_id),
        approver_id,
        [platform, approver_id],
    )
    assert identities(f, first)[1] is None  # the earlier version's history is not rewritten


def test_a_renewal_names_no_editor_and_other_tenants_see_no_history(f: Flow) -> None:
    old = expired(f)
    assert identities(f, revise(f, old))[1] is None
    edited = revise(f, f.replies.review(OWNER, revise(f, old).id).proposal, body="Edited later.")
    assert identities(f, edited)[1] == str(OWNER.user_id)
    with pytest.raises(TenantNotFoundError):
        f.m.tasks.events(OWNER_B, edited.send_task_id)
    for who, error in ((OWNER_B, TenantNotFoundError), (MEMBER, PermissionDeniedError)):
        with pytest.raises(error):
            revise(f, edited, who, body="Not theirs.")


def test_repeating_an_approval_needs_the_same_digest(f: Flow) -> None:
    first = f.proposed()
    new = revise(f, first, body="Corrected by a person.")
    done = f.replies.approve(OWNER, new.id, new.payload_digest)
    assert f.replies.approve(OWNER, new.id, new.payload_digest) == done  # the same decision again
    for stale in (first.payload_digest, "0" * 64):
        with pytest.raises(ConflictError):
            f.replies.approve(OWNER, new.id, stale)
    assert f.replies.review(OWNER, new.id).proposal == done
