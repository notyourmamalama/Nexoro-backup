# ruff: noqa: E501, F401, F811, SLF001, S608
"""S5-T11 slice 2 on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.set_agent_stop``
and the stop it causes for ONE agent. Raw SQL as the real application role for the function; real repositories for the rest."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.principal_context import ContextKey
from app.db.tenant_context import AgentStopChange, TenantContextSigner, TenantStatusChange
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.execution.runner import TaskRunner
from app.tasks.repository import AGENT_STOPPED, LEASE_EXPIRED, TENANT_SUSPENDED
from tests.pg_support import Cluster, principal_of, rows, scalar
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401 - fixtures
from tests.test_pg_tenant_stop import PROPOSAL
from tests.test_pg_tenant_stop import Staff as TenantStaff

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.set_agent_stop(%s, %s, %s, %s)"
DENIED, INVALID, DUPLICATE = "42501", "22023", "23505"


@dataclass(frozen=True)
class Change(AgentStopChange):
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

    def stop(self, tenant: UUID, agent: UUID, stopped: bool, reason: str, *, claim: Any = None, user: UUID | None = None, signer: TenantContextSigner | None = None, context_tenant: UUID | None = None) -> str:  # fmt: skip
        """``ok`` or the SQLSTATE of the refusal."""
        engine = self.cluster.app_engine(pool_size=1)
        try:
            with engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.cluster.signer()).sign(user or self.user, context_tenant or tenant, int(txid), agent_stop=claim if claim is not None else Change(tenant, agent, stopped, reason))  # fmt: skip
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(CALL, (tenant, agent, stopped, reason))
            return "ok"
        except DBAPIError as error:
            return sqlstate(error)
        finally:
            engine.dispose()


def flag(cluster: Cluster, agent: UUID) -> bool:
    return bool(scalar(cluster, "SELECT staff_stopped FROM nexoro.agents WHERE id = %s", [agent]))


def audits(cluster: Cluster, agent: UUID) -> list[tuple[Any, ...]]:
    return rows(cluster, "SELECT admin_user_id, function, detail FROM nexoro.audit_logs WHERE function = 'set_agent_stop' AND detail->>'agent_id' = %s::text ORDER BY at", [agent])  # fmt: skip


def status(cluster: Cluster, task: UUID) -> tuple[Any, ...]:
    return rows(cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [task])[0]


def test_staff_stop_and_resume_with_a_reason_and_one_audit_row_each(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    a = stack.agent(who)
    me = principal_of(who)
    assert not stack.tasks_repo.agent_stopped(me, a)
    assert staff.stop(who.tenant, a, True, "bad output 7") == "ok"
    assert flag(stack.cluster, a) and stack.tasks_repo.agent_stopped(me, a)
    assert staff.stop(who.tenant, a, False, "fixed") == "ok"
    assert not flag(stack.cluster, a) and not stack.tasks_repo.agent_stopped(me, a)
    assert [(r[0], r[2]["tenant_id"], r[2]["from"], r[2]["to"], r[2]["reason"]) for r in audits(stack.cluster, a)] == [
        (staff.user, str(who.tenant), False, True, "bad output 7"),
        (staff.user, str(who.tenant), True, False, "fixed"),
    ]  # fmt: skip
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tenants WHERE id = %s", [who.tenant])
        == "active"
    )


def test_only_an_active_platform_admin_and_nothing_changes_when_refused(stack: Stack) -> None:
    who = stack.member()
    a = stack.agent(who)
    for staff in (Staff(stack.cluster, admin=False), Staff(stack.cluster, active=False)):
        assert staff.stop(who.tenant, a, True, "x") == DENIED
    assert Staff(stack.cluster).stop(who.tenant, a, True, "x", user=uuid4()) == DENIED
    assert (
        Staff(stack.cluster).stop(who.tenant, a, True, "x", user=who.user) == DENIED
    )  # the workspace's own owner
    assert not flag(stack.cluster, a) and audits(stack.cluster, a) == []


def test_a_reason_is_required_and_the_claim_must_name_exactly_what_is_asked(stack: Stack) -> None:
    who = stack.member()
    a, other = stack.agent(who), stack.agent(who)
    staff, t = Staff(stack.cluster), who.tenant
    for reason in ("", "   ", "x" * 501):
        assert staff.stop(t, a, True, reason) == INVALID, reason
    assert staff.stop(t, uuid4(), True, "x") == INVALID  # unknown agent
    foreign = stack.member()  # an agent of ANOTHER workspace is not found through this one
    assert staff.stop(t, stack.agent(foreign), True, "x") == INVALID
    for claim in (
        Change(t, a, True, "why", changes={"reason": "other"}),
        Change(t, a, False, "why"),  # another direction
        Change(t, other, True, "why"),  # another agent
        Change(uuid4(), a, True, "why"),  # another tenant
        TenantStatusChange(t, "suspended", "why"),  # another purpose
        Change(t, a, True, "why", changes={"v": 2}),
        Change(t, a, True, "why", changes={"purpose": "platform_set_tenant_status"}),
        Change(t, a, True, "why", changes={"nonce": None}),
        Change(t, a, True, "why", changes={"stopped": "true"}),  # not a boolean
    ):
        assert staff.stop(t, a, True, "why", claim=claim) == DENIED, claim
    assert staff.stop(t, a, True, "why", context_tenant=uuid4()) == DENIED
    assert (
        not flag(stack.cluster, a)
        and not flag(stack.cluster, other)
        and audits(stack.cluster, a) == []
    )


def test_a_forged_context_and_a_reused_authorisation_are_refused(stack: Stack) -> None:
    who = stack.member()
    a, staff, t = stack.agent(who), Staff(stack.cluster), who.tenant
    forged = TenantContextSigner(ContextKey("kid-that-does-not-exist", b"x" * 32))
    wrong_secret = TenantContextSigner(ContextKey(stack.cluster.signer()._key.kid, b"y" * 32))
    assert staff.stop(t, a, True, "x", signer=forged) == DENIED
    assert staff.stop(t, a, True, "x", signer=wrong_secret) == DENIED
    nonce = uuid4()
    assert staff.stop(t, a, True, "first", claim=Change(t, a, True, "first", nonce)) == "ok"
    assert (
        staff.stop(t, a, False, "second", claim=Change(t, a, False, "second", nonce)) == DUPLICATE
    )
    assert flag(stack.cluster, a) and len(audits(stack.cluster, a)) == 1


def test_the_application_role_cannot_stop_or_unstop_an_agent_on_its_own(stack: Stack) -> None:
    who = stack.member()
    a = stack.agent(who)
    assert Staff(stack.cluster).stop(who.tenant, a, True, "x") == "ok"
    for sql in (
        f"UPDATE nexoro.agents SET staff_stopped = false WHERE id = '{a}'",
        "UPDATE nexoro.agents SET staff_stopped = false",
    ):
        with pytest.raises(Exception) as refused:
            stack.sql(who, sql)
        assert "42501" in repr(refused.value) or "DbError" in type(refused.value).__name__, sql
    assert flag(stack.cluster, a)  # the client cannot lift a staff stop


def test_a_stopped_agent_is_refused_claims_while_another_agent_in_the_tenant_continues(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    a, b = stack.agent(who), stack.agent(who)
    ta = stack.task(who, a, steps=(PROPOSAL,))
    tb = stack.task(who, b, steps=(PROPOSAL,))
    assert staff.stop(who.tenant, a, True, "stop A") == "ok"
    claimed = stack.claim(who, "w1")
    assert claimed is not None and claimed.id == tb.id  # B runs
    assert stack.claim(who, "w1") is None  # A's task is never handed out
    assert status(stack.cluster, ta.id) == ("queued", None)
    assert staff.stop(who.tenant, a, False, "go") == "ok"
    resumed = stack.claim(who, "w1")
    assert (
        resumed is not None and resumed.id == ta.id
    )  # the same task, untouched, runs after the resume


def test_a_stop_ends_only_that_agents_running_tasks_as_agent_stopped(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    a, b = stack.agent(who), stack.agent(who)
    ra = stack.task(who, a, steps=(PROPOSAL, PROPOSAL))
    rb = stack.task(who, b, steps=(PROPOSAL,))
    first, second = stack.claim(who, "w1"), stack.claim(who, "w2")
    assert first is not None and second is not None
    qa = stack.task(who, a, steps=(PROPOSAL,))
    assert staff.stop(who.tenant, a, True, "stop A") == "ok"
    assert status(stack.cluster, ra.id) == ("failed", AGENT_STOPPED) and AGENT_STOPPED not in (
        LEASE_EXPIRED,
        TENANT_SUSPENDED,
    )
    assert status(stack.cluster, rb.id)[0] == "running"  # B untouched
    assert status(stack.cluster, qa.id)[0] == "queued"  # waits for the resume
    assert [r[0] for r in rows(stack.cluster, "SELECT status FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order", [ra.id])] == ["cancelled", "cancelled"]  # fmt: skip
    event = rows(stack.cluster, "SELECT type, actor_id, data FROM nexoro.task_events WHERE task_id = %s ORDER BY seq DESC LIMIT 1", [ra.id])[0]  # fmt: skip
    assert tuple(event) == (
        "task.failed",
        staff.user,
        {"attempt": "1", "error_code": AGENT_STOPPED},
    )
    assert audits(stack.cluster, a)[0][2]["tasks_stopped"] == 1
    gone, kept = (first, second) if first.id == ra.id else (second, first)
    assert not stack.tasks.renew_lease(
        me, ra.id, attempt=1, worker=gone.claimed_by or "", lease_seconds=60
    )
    assert stack.tasks.renew_lease(
        me, rb.id, attempt=1, worker=kept.claimed_by or "", lease_seconds=60
    )
    assert (
        stack.tasks_repo.get_task(me, ra.id).status.value == "failed"
    )  # the tenant itself still works


def test_the_tenant_stop_keeps_precedence_and_a_tenant_resume_does_not_clear_an_agent_stop(
    stack: Stack,
) -> None:
    who, staff, tenant_staff = stack.member(), Staff(stack.cluster), TenantStaff(stack.cluster)
    a, b = stack.agent(who), stack.agent(who)
    ta, tb = stack.task(who, a, steps=(PROPOSAL,)), stack.task(who, b, steps=(PROPOSAL,))
    assert staff.stop(who.tenant, a, True, "stop A") == "ok"
    assert tenant_staff.set(who.tenant, "suspended", "freeze") == "ok"
    assert stack.claim(who, "w1") is None  # tenant: nothing for anyone
    assert (
        staff.stop(who.tenant, a, False, "A cleared while the tenant is frozen") == "ok"
    )  # staff may still resume A
    assert stack.claim(who, "w1") is None  # but the tenant stop still wins
    assert staff.stop(who.tenant, a, True, "stop A again") == "ok"
    assert tenant_staff.set(who.tenant, "active", "thaw") == "ok"
    claimed = stack.claim(who, "w1")
    assert (
        claimed is not None and claimed.id == tb.id and stack.claim(who, "w1") is None
    )  # A is still stopped
    assert status(stack.cluster, ta.id) == ("queued", None)


def test_the_real_runner_stops_at_the_next_step_boundary_with_the_agent_outcome(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    a, b = stack.agent(who), stack.agent(who)
    task = stack.task(who, a, steps=(PROPOSAL, PROPOSAL, PROPOSAL))
    other = stack.task(who, b, steps=(PROPOSAL,))
    runner = TaskRunner(stack.tasks, stack.executor, stack.sandbox, usage=stack.usage)
    real, calls = runner._run_step, []

    def stop_after_first(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            assert staff.stop(who.tenant, a, True, "stop mid-task") == "ok"

    runner._run_step = stop_after_first  # type: ignore[method-assign]
    # make A the one claimed first: B's task is not yet eligible
    with stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tasks SET status = 'pending' WHERE id = %s", [other.id])
    report = runner.run_once(me, "w1")
    assert (report.outcome, report.error_code) == ("stopped", AGENT_STOPPED) and len(calls) == 1
    assert status(stack.cluster, task.id) == ("failed", AGENT_STOPPED)
    with stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tasks SET status = 'queued' WHERE id = %s", [other.id])
    runner._run_step = real  # type: ignore[method-assign]
    assert runner.run_once(me, "w1").outcome == "completed"  # B continues in the same tenant
    assert status(stack.cluster, other.id)[0] == "completed"
