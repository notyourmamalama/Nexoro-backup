# ruff: noqa: E501, F401, F811, SLF001
"""S5-T11 slice 1 on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.set_tenant_status``
and the stop it causes. Raw SQL as the real application role for the function; the real repositories for the stop."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner, TenantCreation, TenantStatusChange
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.execution.runner import TaskRunner
from app.tasks.repository import LEASE_EXPIRED, TENANT_SUSPENDED
from tests.pg_support import Cluster, Member, principal_of, rows, scalar
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401 - fixtures

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.set_tenant_status(%s, %s, %s)"
DENIED, INVALID, DUPLICATE = "42501", "22023", "23505"
PROPOSAL = {
    "proposal": {
        "kind": "learning",
        "key": "k",
        "content": "c",
        "evidence": ["task:00000000-0000-4000-8000-000000000001"],
    }
}


@dataclass(frozen=True)
class Change(TenantStatusChange):
    """A signed claim with fields changed or removed (None) after the fact."""

    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def sqlstate(error: DBAPIError) -> str:
    return str(getattr(error.orig, "sqlstate", None))


class Staff:
    def __init__(self, cluster: Cluster, *, admin: bool = True, active: bool = True) -> None:
        self.cluster, self.user = cluster, uuid4()
        with cluster.admin() as conn:
            conn.execute("INSERT INTO nexoro.users (id, is_active, is_platform_admin) VALUES (%s, %s, %s)", [self.user, active, admin])  # fmt: skip

    def set(self, tenant: UUID, status: str, reason: str, *, claim: TenantStatusChange | None = None, user: UUID | None = None, signer: TenantContextSigner | None = None, context_tenant: UUID | None = None) -> str:  # fmt: skip
        """``ok`` or the SQLSTATE of the refusal."""
        engine = self.cluster.app_engine(pool_size=1)
        try:
            with engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.cluster.signer()).sign(user or self.user, context_tenant or tenant, int(txid), status_change=claim if claim is not None else Change(tenant, status, reason))  # fmt: skip
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(CALL, (tenant, status, reason))
            return "ok"
        except DBAPIError as error:
            return sqlstate(error)
        finally:
            engine.dispose()


def status_of(cluster: Cluster, tenant: UUID) -> str:
    return str(scalar(cluster, "SELECT status FROM nexoro.tenants WHERE id = %s", [tenant]))


def audits(cluster: Cluster, tenant: UUID) -> list[tuple[Any, ...]]:
    return rows(cluster, "SELECT admin_user_id, function, detail FROM nexoro.audit_logs WHERE function = 'set_tenant_status' AND detail->>'tenant_id' = %s::text ORDER BY at", [tenant])  # fmt: skip


def test_staff_suspend_and_resume_with_a_reason_and_one_audit_row_each(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    t = who.tenant
    assert not stack.tasks_repo.tenant_suspended(me)
    assert staff.set(t, "suspended", "abuse report 42") == "ok"
    assert status_of(stack.cluster, t) == "suspended" and stack.tasks_repo.tenant_suspended(me)
    assert staff.set(t, "active", "cleared after review") == "ok"
    assert status_of(stack.cluster, t) == "active" and not stack.tasks_repo.tenant_suspended(me)
    log = audits(stack.cluster, t)
    assert [(a[0], a[2]["from"], a[2]["to"], a[2]["reason"]) for a in log] == [
        (staff.user, "active", "suspended", "abuse report 42"),
        (staff.user, "suspended", "active", "cleared after review"),
    ]


def test_only_an_active_platform_admin_may_and_nothing_changes_when_refused(stack: Stack) -> None:
    t = stack.member().tenant
    for who in (Staff(stack.cluster, admin=False), Staff(stack.cluster, active=False)):
        assert who.set(t, "suspended", "x") == DENIED
    assert Staff(stack.cluster).set(t, "suspended", "x", user=uuid4()) == DENIED  # no such user
    owner = stack.member(t)  # a workspace owner is not staff either
    assert Staff(stack.cluster).set(t, "suspended", "x", user=owner.user) == DENIED
    assert status_of(stack.cluster, t) == "active" and audits(stack.cluster, t) == []


def test_a_reason_is_required_and_the_signed_authorisation_must_name_exactly_what_is_asked(
    stack: Stack,
) -> None:
    staff, t = Staff(stack.cluster), stack.member().tenant
    for reason in ("", "   ", "x" * 501):
        assert staff.set(t, "suspended", reason) == INVALID, reason
    assert staff.set(t, "deleted", "x") == INVALID
    assert staff.set(uuid4(), "suspended", "x") == INVALID  # unknown workspace
    good = Change(t, "suspended", "why")
    assert (
        staff.set(
            t, "suspended", "why", claim=Change(t, "suspended", "why", changes={"reason": "other"})
        )
        == DENIED
    )  # the audit cannot say another thing
    assert (
        staff.set(t, "suspended", "why", claim=Change(t, "active", "why")) == DENIED
    )  # another status
    assert (
        staff.set(t, "suspended", "why", claim=Change(uuid4(), "suspended", "why")) == DENIED
    )  # another tenant
    assert (
        staff.set(t, "suspended", "why", claim=TenantCreation(t, uuid4(), "active", None)) == DENIED
    )  # another purpose  # type: ignore[arg-type]
    for changes in (
        {"v": 2},
        {"purpose": "platform_create_tenant"},
        {"nonce": None},
        {"reason": None},
    ):
        assert (
            staff.set(t, "suspended", "why", claim=Change(t, "suspended", "why", changes=changes))
            == DENIED
        ), changes
    assert (
        staff.set(t, "suspended", "why", context_tenant=uuid4()) == DENIED
    )  # the context names another workspace
    assert status_of(stack.cluster, t) == "active" and audits(stack.cluster, t) == []
    assert staff.set(t, "suspended", "why", claim=good) == "ok"


def test_a_forged_context_and_a_reused_authorisation_are_refused(stack: Stack) -> None:
    staff, t = Staff(stack.cluster), stack.member().tenant
    forged = TenantContextSigner(ContextKey("kid-that-does-not-exist", b"x" * 32))
    wrong_secret = TenantContextSigner(ContextKey(stack.cluster.signer()._key.kid, b"y" * 32))
    assert staff.set(t, "suspended", "x", signer=forged) == DENIED
    assert staff.set(t, "suspended", "x", signer=wrong_secret) == DENIED
    nonce = uuid4()
    assert staff.set(t, "suspended", "first", claim=Change(t, "suspended", "first", nonce)) == "ok"
    assert (
        staff.set(t, "active", "second", claim=Change(t, "active", "second", nonce)) == DUPLICATE
    )  # one authorisation, once
    assert status_of(stack.cluster, t) == "suspended" and len(audits(stack.cluster, t)) == 1


def test_the_application_role_cannot_change_a_status_on_its_own(stack: Stack) -> None:
    t = stack.member().tenant
    engine = stack.cluster.app_engine(pool_size=1)
    try:
        for sql in (
            "UPDATE nexoro.tenants SET status = 'suspended'",
            "SELECT status FROM nexoro.tenants",
        ):
            with pytest.raises(DBAPIError) as refused, engine.begin() as c:
                c.exec_driver_sql(sql)
            assert sqlstate(refused.value) == DENIED, sql
    finally:
        engine.dispose()
    assert status_of(stack.cluster, t) == "active"


def test_a_suspended_tenant_is_refused_a_new_claim_and_a_resume_allows_it(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    task = stack.task(who, stack.agent(who), steps=(PROPOSAL,))
    assert staff.set(who.tenant, "suspended", "stop") == "ok"
    assert stack.claim(who, "w1") is None  # refused cleanly, not an error
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "queued"
    )
    other = stack.member()  # another tenant is not affected
    assert (
        stack.task(other, stack.agent(other), steps=(PROPOSAL,))
        and stack.claim(other, "w1") is not None
    )
    assert staff.set(who.tenant, "active", "go") == "ok"
    claimed = stack.claim(who, "w1")
    assert claimed is not None and claimed.id == task.id


def test_a_suspend_ends_the_running_task_as_tenant_suspended_in_the_same_transaction(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    agent = stack.agent(who)
    running = stack.task(who, agent, steps=(PROPOSAL, PROPOSAL))
    claimed = stack.claim(who, "w1")
    assert claimed is not None and claimed.id == running.id
    queued = stack.task(who, agent, steps=(PROPOSAL,))
    assert stack.tasks.renew_lease(me, running.id, attempt=1, worker="w1", lease_seconds=60)
    assert staff.set(who.tenant, "suspended", "stop") == "ok"
    state = rows(stack.cluster, "SELECT status, error_code, attempts, claimed_by, claim_expires_at, completed_at IS NOT NULL FROM nexoro.tasks WHERE id = %s", [running.id])[0]  # fmt: skip
    assert state == ("failed", TENANT_SUSPENDED, 1, None, None, True) and state[1] != LEASE_EXPIRED
    assert [r[0] for r in rows(stack.cluster, "SELECT status FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order", [running.id])] == ["cancelled", "cancelled"]  # fmt: skip
    event = rows(stack.cluster, "SELECT type, actor_id, data FROM nexoro.task_events WHERE task_id = %s ORDER BY seq DESC LIMIT 1", [running.id])[0]  # fmt: skip
    assert (event[0], event[1], event[2]) == ("task.failed", staff.user, {"attempt": "1", "error_code": TENANT_SUSPENDED})  # fmt: skip
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [queued.id])
        == "queued"
    )  # only running work ends
    assert audits(stack.cluster, who.tenant)[0][2]["tasks_stopped"] == 1
    assert not stack.tasks.renew_lease(
        me, running.id, attempt=1, worker="w1", lease_seconds=60
    )  # no lease for a stopped tenant
    with pytest.raises(
        Exception, match="service unavailable"
    ):  # the database already refuses this tenant's own context
        stack.tasks_repo.get_task(me, running.id)
    assert staff.set(who.tenant, "active", "go") == "ok"
    after = stack.claim(who, "w2")
    assert (
        after is not None and after.id == queued.id
    )  # failed is final: only the queued task is picked up
    assert (
        stack.tasks_repo.get_task(me, running.id).status.value == "failed"
    )  # and a resume does not relabel it as an expiry
    assert not stack.tasks.settle_expired(me)


def test_a_resumed_tenant_whose_worker_died_mid_suspend_does_not_relabel_the_stop(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    task = stack.task(who, stack.agent(who), steps=(PROPOSAL,))
    assert stack.claim(who, "w1", 6) is not None
    assert staff.set(who.tenant, "suspended", "stop") == "ok"
    with stack.cluster.admin() as conn:  # the claim's time passes while nobody is running
        conn.execute("UPDATE nexoro.tasks SET claim_expires_at = now() - interval '1 minute' WHERE id = %s AND claim_expires_at IS NOT NULL", [task.id])  # fmt: skip
    assert staff.set(who.tenant, "active", "go") == "ok"
    assert stack.tasks.settle_expired(me) == 0
    assert rows(stack.cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [task.id])[0] == ("failed", TENANT_SUSPENDED)  # fmt: skip


def test_the_real_runner_stops_at_the_next_step_boundary_after_a_suspend(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    task = stack.task(who, stack.agent(who), steps=(PROPOSAL, PROPOSAL, PROPOSAL))
    runner = TaskRunner(stack.tasks, stack.executor, stack.sandbox, usage=stack.usage)
    real, calls = runner._run_step, []

    def suspend_after_first(*a: Any, **k: Any) -> None:
        real(*a, **k)
        calls.append(1)
        if len(calls) == 1:
            assert staff.set(who.tenant, "suspended", "stop mid-task") == "ok"

    runner._run_step = suspend_after_first  # type: ignore[method-assign]
    report = runner.run_once(me, "w1")
    assert (report.outcome, report.error_code) == ("stopped", TENANT_SUSPENDED)
    assert len(calls) == 1  # step 2 never started
    assert rows(stack.cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [task.id])[0] == ("failed", TENANT_SUSPENDED)  # fmt: skip
    assert runner.run_once(me, "w1").outcome == "idle"  # and no new claim while suspended
