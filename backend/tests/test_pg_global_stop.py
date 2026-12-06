# ruff: noqa: E501, F401, F811, SLF001, S608
"""S5-T11 slice 3 on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.set_execution_stop``
(all execution) and what it causes in every workspace. Raw SQL as the real application role for the function; the real
repositories and runner for the rest."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.admin.postgres import NIL_TENANT
from app.db.principal_context import ContextKey
from app.db.tenant_context import AgentStopChange, GlobalStopChange, TenantContextSigner
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.execution.runner import TaskRunner
from app.tasks.repository import AGENT_STOPPED, EXECUTION_STOPPED, LEASE_EXPIRED, TENANT_SUSPENDED
from tests.pg_support import Cluster, principal_of, rows, scalar
from tests.test_pg_agent_stop import Staff as AgentStaff
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401 - fixtures
from tests.test_pg_tenant_stop import PROPOSAL
from tests.test_pg_tenant_stop import Staff as TenantStaff

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.set_execution_stop(%s, %s)"
DENIED, INVALID, DUPLICATE = "42501", "22023", "23505"


@dataclass(frozen=True)
class Change(GlobalStopChange):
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

    def stop(self, stopped: bool, reason: str, *, claim: Any = None, user: UUID | None = None, signer: TenantContextSigner | None = None, context_tenant: UUID | None = None) -> str:  # fmt: skip
        """``ok`` or the SQLSTATE of the refusal."""
        engine = self.cluster.app_engine(pool_size=1)
        try:
            with engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.cluster.signer()).sign(user or self.user, context_tenant or NIL_TENANT, int(txid), global_stop=claim if claim is not None else Change(stopped, reason))  # fmt: skip
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(CALL, (stopped, reason))
            return "ok"
        except DBAPIError as error:
            return sqlstate(error)
        finally:
            engine.dispose()


@pytest.fixture(autouse=True)
def resumed_afterwards(stack: Stack):  # type: ignore[no-untyped-def]
    """The flag is platform-wide: never leave it set for another test."""
    yield
    with stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.platform_controls SET execution_stopped = false")


def flag(cluster: Cluster) -> bool:
    return bool(scalar(cluster, "SELECT execution_stopped FROM nexoro.platform_controls", []))


def audits(cluster: Cluster, user: UUID) -> list[tuple[Any, ...]]:
    return rows(cluster, "SELECT admin_user_id, detail FROM nexoro.audit_logs WHERE function = 'set_execution_stop' AND admin_user_id = %s ORDER BY at", [user])  # fmt: skip


def status(cluster: Cluster, task: UUID) -> tuple[Any, ...]:
    return rows(cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [task])[0]


def test_staff_stop_and_resume_with_a_reason_and_one_audit_row_each_visible_to_every_workspace(
    stack: Stack,
) -> None:
    a, b, staff = stack.member(), stack.member(), Staff(stack.cluster)
    assert not stack.tasks_repo.execution_stopped(principal_of(a))
    assert staff.stop(True, "provider incident 9") == "ok"
    assert flag(stack.cluster)
    assert stack.tasks_repo.execution_stopped(
        principal_of(a)
    ) and stack.tasks_repo.execution_stopped(principal_of(b))
    assert staff.stop(False, "all clear") == "ok" and not flag(stack.cluster)
    assert [(r[0], r[1]["from"], r[1]["to"], r[1]["reason"]) for r in audits(stack.cluster, staff.user)] == [
        (staff.user, False, True, "provider incident 9"),
        (staff.user, True, False, "all clear"),
    ]  # fmt: skip
    assert rows(stack.cluster, "SELECT changed_by, reason FROM nexoro.platform_controls", [])[
        0
    ] == (staff.user, "all clear")


def test_only_an_active_platform_admin_and_nothing_changes_when_refused(stack: Stack) -> None:
    owner = stack.member()
    for who in (Staff(stack.cluster, admin=False), Staff(stack.cluster, active=False)):
        assert who.stop(True, "x") == DENIED
    assert Staff(stack.cluster).stop(True, "x", user=uuid4()) == DENIED
    assert (
        Staff(stack.cluster).stop(True, "x", user=owner.user) == DENIED
    )  # a workspace owner is not staff
    assert (
        Staff(stack.cluster).stop(True, "x", context_tenant=owner.tenant) == DENIED
    )  # a global change names no workspace
    assert not flag(stack.cluster)


def test_a_reason_is_required_and_the_claim_must_name_exactly_what_is_asked(stack: Stack) -> None:
    staff = Staff(stack.cluster)
    for reason in ("", "   ", "x" * 501):
        assert staff.stop(True, reason) == INVALID, reason
    for claim in (
        Change(True, "why", changes={"reason": "other"}),
        Change(False, "why"),  # the other direction
        Change(True, "why", changes={"v": 2}),
        Change(True, "why", changes={"purpose": "platform_set_tenant_status"}),
        Change(True, "why", changes={"nonce": None}),
        Change(True, "why", changes={"stopped": "true"}),
        AgentStopChange(uuid4(), uuid4(), True, "why"),  # another purpose entirely
    ):
        assert staff.stop(True, "why", claim=claim) == DENIED, claim
    assert not flag(stack.cluster) and audits(stack.cluster, staff.user) == []


def test_a_forged_context_and_a_reused_authorisation_are_refused(stack: Stack) -> None:
    staff = Staff(stack.cluster)
    forged = TenantContextSigner(ContextKey("kid-that-does-not-exist", b"x" * 32))
    wrong_secret = TenantContextSigner(ContextKey(stack.cluster.signer()._key.kid, b"y" * 32))
    assert (
        staff.stop(True, "x", signer=forged) == DENIED
        and staff.stop(True, "x", signer=wrong_secret) == DENIED
    )
    nonce = uuid4()
    assert staff.stop(True, "first", claim=Change(True, "first", nonce)) == "ok"
    assert staff.stop(False, "second", claim=Change(False, "second", nonce)) == DUPLICATE
    assert flag(stack.cluster) and len(audits(stack.cluster, staff.user)) == 1


def test_the_application_role_cannot_read_or_change_the_controls_itself(stack: Stack) -> None:
    for sql in (
        "SELECT * FROM nexoro.platform_controls",
        "UPDATE nexoro.platform_controls SET execution_stopped = true",
        "INSERT INTO nexoro.platform_controls (id) VALUES (false)",
        "DELETE FROM nexoro.platform_controls",
    ):
        engine = stack.cluster.app_engine(pool_size=1)
        try:
            with pytest.raises(DBAPIError) as refused, engine.begin() as c:
                c.exec_driver_sql(sql)
            assert sqlstate(refused.value) == DENIED, sql
        finally:
            engine.dispose()
    assert not flag(stack.cluster)


def test_every_workspace_is_refused_claims_and_renewals_and_the_resume_restores_them(
    stack: Stack,
) -> None:
    a, b, staff = stack.member(), stack.member(), Staff(stack.cluster)
    ta, tb = (
        stack.task(a, stack.agent(a), steps=(PROPOSAL,)),
        stack.task(b, stack.agent(b), steps=(PROPOSAL,)),
    )
    held = stack.task(a, stack.agent(a), steps=(PROPOSAL,))
    claimed = stack.claim(a, "w1")
    assert claimed is not None
    assert staff.stop(True, "stop all") == "ok"
    assert (
        stack.claim(a, "w2") is None and stack.claim(b, "w2") is None
    )  # refused cleanly in every workspace
    assert (
        stack.tasks_repo.claim_next(principal_of(a), "w2", 60) is None
    )  # the repository refuses on its own, too
    assert stack.tasks_repo.claim_next(principal_of(b), "w2", 60) is None
    assert not stack.tasks.renew_lease(
        principal_of(a), claimed.id, attempt=1, worker="w1", lease_seconds=60
    )
    assert {status(stack.cluster, t.id)[0] for t in (ta, tb, held)} - {"queued", "running"} == set()
    assert staff.stop(False, "go") == "ok"
    assert stack.claim(b, "w2") is not None  # b works again
    assert stack.tasks.renew_lease(
        principal_of(a), claimed.id, attempt=1, worker="w1", lease_seconds=60
    )  # a's live claim was never lost


def test_a_lapsed_lease_while_stopped_ends_for_good_with_the_stop_code_and_not_a_retry(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    task = stack.task(who, stack.agent(who), steps=(PROPOSAL,))
    assert stack.claim(who, "w1", 6) is not None
    assert staff.stop(True, "stop all") == "ok"
    with stack.cluster.admin() as conn:  # the lease runs out while the stop is on
        conn.execute("UPDATE nexoro.tasks SET claim_expires_at = now() WHERE id = %s", [task.id])  # fmt: skip
    assert stack.tasks.settle_expired(me) == 1
    assert (
        status(stack.cluster, task.id) == ("failed", EXECUTION_STOPPED)
        and EXECUTION_STOPPED != LEASE_EXPIRED
    )
    event = rows(stack.cluster, "SELECT type, data FROM nexoro.task_events WHERE task_id = %s ORDER BY seq DESC LIMIT 1", [task.id])[0]  # fmt: skip
    assert event[0] == "task.failed" and event[1]["error_code"] == EXECUTION_STOPPED
    assert staff.stop(False, "go") == "ok"
    assert (
        stack.claim(who, "w2") is None and status(stack.cluster, task.id)[0] == "failed"
    )  # never restarted by itself


def test_a_normal_lapse_without_the_stop_is_still_a_retry(stack: Stack) -> None:
    who = stack.member()
    task = stack.task(who, stack.agent(who), steps=(PROPOSAL,))
    assert stack.claim(who, "w1", 6) is not None
    with stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tasks SET claim_expires_at = now() - interval '1 minute' WHERE id = %s", [task.id])  # fmt: skip
    assert stack.tasks.settle_expired(principal_of(who)) == 1
    assert status(stack.cluster, task.id) == ("retrying", LEASE_EXPIRED)


def test_the_real_runner_stops_at_the_next_step_boundary_with_the_global_outcome(
    stack: Stack,
) -> None:
    a, b, staff = stack.member(), stack.member(), Staff(stack.cluster)
    task = stack.task(a, stack.agent(a), steps=(PROPOSAL, PROPOSAL, PROPOSAL))
    runner = TaskRunner(stack.tasks, stack.executor, stack.sandbox, usage=stack.usage)
    real, calls = runner._run_step, []

    def stop_after_first(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            assert staff.stop(True, "stop mid-task") == "ok"

    runner._run_step = stop_after_first  # type: ignore[method-assign]
    report = runner.run_once(principal_of(a), "w1")
    assert (report.outcome, report.error_code) == ("stopped", EXECUTION_STOPPED) and len(calls) == 1
    assert status(stack.cluster, task.id) == ("failed", EXECUTION_STOPPED)
    runner._run_step = real  # type: ignore[method-assign]
    assert (
        runner.run_once(principal_of(a), "w1").outcome == "idle"
        and runner.run_once(principal_of(b), "w1").outcome == "idle"
    )
    assert staff.stop(False, "go") == "ok"
    other = stack.task(a, stack.agent(a), steps=(PROPOSAL,))
    assert (
        runner.run_once(principal_of(a), "w1").outcome == "completed"
        and status(stack.cluster, other.id)[0] == "completed"
    )
    assert status(stack.cluster, task.id) == (
        "failed",
        EXECUTION_STOPPED,
    )  # the stopped task is not retried


def test_the_stop_order_all_then_tenant_then_agent_holds_on_the_real_database(stack: Stack) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me, agent = principal_of(who), stack.agent(who)
    assert stack.tasks.stop_reason(me, agent) is None
    assert AgentStaff(stack.cluster).stop(who.tenant, agent, True, "agent") == "ok"
    assert stack.tasks.stop_reason(me, agent) == AGENT_STOPPED
    assert TenantStaff(stack.cluster).set(who.tenant, "suspended", "tenant") == "ok"
    assert stack.tasks.stop_reason(me, agent) == TENANT_SUSPENDED
    assert staff.stop(True, "all") == "ok"
    assert stack.tasks.stop_reason(me, agent) == EXECUTION_STOPPED


def test_a_lease_that_ran_out_during_the_stop_stays_final_after_the_resume_and_other_lapses_stay_ordinary(
    stack: Stack,
) -> None:
    who, staff = stack.member(), Staff(stack.cluster)
    me = principal_of(who)
    agent = stack.agent(who)
    stack.task(who, agent, steps=(PROPOSAL,))
    before = stack.task(who, agent, steps=(PROPOSAL,))
    first, second = stack.claim(who, "w1", 60), stack.claim(who, "w2", 60)
    assert first is not None and second is not None
    lapsed_before = first if first.id == before.id else second
    lapsed_during = second if lapsed_before is first else first
    with stack.cluster.admin() as conn:  # one lapse BEFORE the stop...
        conn.execute("UPDATE nexoro.tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = %s", [lapsed_before.id])  # fmt: skip
    assert staff.stop(True, "stop all") == "ok"
    with stack.cluster.admin() as conn:  # ...and one DURING it (after the stop began)
        conn.execute("UPDATE nexoro.tasks SET claim_expires_at = now() WHERE id = %s", [lapsed_during.id])  # fmt: skip
    assert staff.stop(False, "go") == "ok"  # lifted before anything settled either lapse
    assert stack.tasks.settle_expired(me) == 2
    assert status(stack.cluster, lapsed_during.id) == (
        "failed",
        EXECUTION_STOPPED,
    )  # final: never lease_expired / retrying
    assert status(stack.cluster, lapsed_before.id) == (
        "retrying",
        LEASE_EXPIRED,
    )  # an ordinary lapse is still retried
