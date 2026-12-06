# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad12_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): staff read a client's agents, queue,
errors, task traces and usage as METADATA ONLY, each read audited. The client's own words (titles, inputs, outputs,
error messages, event data) never reach staff, by column grants and by the function's output."""

from uuid import UUID, uuid4

import pytest

from app.admin.postgres import PostgresAdminTenantRepository
from app.db.tenant_context import MonitorRead
from app.skills.errors import InvalidReferenceError
from tests.pg_support import principal_of
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401
from tests.test_pg_staff_integrations import DENIED, INVALID, Forged, raw

pytestmark = pytest.mark.pgreal

SECRETS = ("PRIVATE-TITLE", "PRIVATE-DESC", "PRIVATE-INPUT", "PRIVATE-OUTPUT", "PRIVATE-ERROR", "PRIVATE-STEP", "PRIVATE-EVENT", "PRIVATE-NAME")  # fmt: skip
OVERVIEW = "SELECT nexoro_admin.monitor_tenant(%s, %s)"
ONE = "SELECT nexoro_admin.monitor_task(%s, %s)"


class World:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.owner = stack.member()
        self.tenant = self.owner.tenant
        self.staff = Creator(stack.cluster)
        self.repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
        self.agent = stack.agent(self.owner)
        self.failed = stack.task(self.owner, self.agent, steps=({}, {}), max_attempts=2)
        self.done = stack.task(self.owner, self.agent)
        self.waiting = stack.task(self.owner, self.agent)
        with stack.cluster.admin() as c:
            c.execute("UPDATE nexoro.agents SET name = 'PRIVATE-NAME', instructions = 'PRIVATE-INSTRUCTIONS' WHERE id = %s", [self.agent])  # fmt: skip
            c.execute("UPDATE nexoro.tasks SET title = 'PRIVATE-TITLE', description = 'PRIVATE-DESC', input = '{\"k\": \"PRIVATE-INPUT\"}' WHERE tenant_id = %s", [self.tenant])  # fmt: skip
            c.execute("UPDATE nexoro.tasks SET status = 'failed', error_code = 'provider_unavailable', error_message = 'PRIVATE-ERROR', attempts = 2, completed_at = now() WHERE id = %s", [self.failed.id])  # fmt: skip
            c.execute("UPDATE nexoro.tasks SET status = 'completed', output = '{\"k\": \"PRIVATE-OUTPUT\"}', completed_at = now() WHERE id = %s", [self.done.id])  # fmt: skip
            c.execute("UPDATE nexoro.task_steps SET title = 'PRIVATE-STEP', input = '{\"k\": \"PRIVATE-INPUT\"}' WHERE task_id = %s", [self.failed.id])  # fmt: skip
            c.execute("UPDATE nexoro.task_steps SET status = 'completed', completed_at = now() WHERE task_id = %s AND step_order = 1", [self.failed.id])  # fmt: skip
            c.execute("UPDATE nexoro.task_steps SET status = 'failed', error_code = 'tool_denied', error_message = 'PRIVATE-ERROR', completed_at = now() WHERE task_id = %s AND step_order = 2", [self.failed.id])  # fmt: skip
            c.execute("INSERT INTO nexoro.task_events (tenant_id, task_id, type, data) VALUES (%s, %s, 'task.failed', '{\"k\": \"PRIVATE-EVENT\"}')", [self.tenant, self.failed.id])  # fmt: skip
            c.execute("INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, task_id, agent_id, created_by) VALUES (gen_random_uuid(), %s, 'model_input_tokens', 120, 'token', 'actual', 'task_runner', %s, %s, %s, %s)", [self.tenant, f"k-{uuid4()}", self.failed.id, self.agent, self.owner.user])  # fmt: skip
            c.execute("INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, task_id, agent_id, created_by) VALUES (gen_random_uuid(), %s, 'model_input_tokens', 30, 'token', 'actual', 'task_runner', %s, %s, %s, %s)", [self.tenant, f"k-{uuid4()}", self.done.id, self.agent, self.owner.user])  # fmt: skip


@pytest.fixture
def world(stack: Stack) -> World:
    return World(stack)


def test_the_overview_shows_agents_queue_errors_recent_tasks_and_usage_without_the_clients_words(world: World) -> None:  # fmt: skip
    seen = world.repo.monitor_tenant(world.staff.user, world.tenant, 50)
    assert [a["id"] for a in seen["agents"]] == [str(world.agent)] and seen["agents"][0]["staff_stopped"] is False  # fmt: skip
    assert seen["queue"] == {"failed": 1, "completed": 1, "queued": 1}
    assert seen["errors"] == {"provider_unavailable": 1}
    assert {t["id"] for t in seen["recent"]} == {str(world.failed.id), str(world.done.id), str(world.waiting.id)}  # fmt: skip
    failed = next(t for t in seen["recent"] if t["id"] == str(world.failed.id))
    assert (failed["status"], failed["error_code"], failed["attempts"], failed["max_attempts"]) == ("failed", "provider_unavailable", 2, 2)  # fmt: skip
    assert seen["usage"] == [{"agent_id": str(world.agent), "category": "model_input_tokens", "unit": "token", "quantity": 150}]  # fmt: skip
    assert not any(s in str(seen) for s in SECRETS)
    assert count(world.stack.cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'monitor_tenant' AND admin_user_id = %s AND detail->>'tenant_id' = %s::text", world.staff.user, world.tenant) == 1  # fmt: skip


def test_the_window_limits_the_recent_tasks_newest_first(world: World) -> None:
    one = world.repo.monitor_tenant(world.staff.user, world.tenant, 1)["recent"]
    assert len(one) == 1
    assert one[0]["id"] == str(world.waiting.id)  # the newest task


def test_a_task_trace_shows_steps_and_event_types_in_order_without_the_clients_words(world: World) -> None:  # fmt: skip
    seen = world.repo.monitor_task(world.staff.user, world.tenant, world.failed.id)
    assert (
        seen["task"]["status"] == "failed" and seen["task"]["error_code"] == "provider_unavailable"
    )
    assert [(s["step_order"], s["status"], s["error_code"]) for s in seen["steps"]] == [(1, "completed", None), (2, "failed", "tool_denied")]  # fmt: skip
    kinds = [e["type"] for e in seen["events"]]
    assert "task.failed" in kinds and kinds[0] == "task.created"
    assert [e["seq"] for e in seen["events"]] == sorted(e["seq"] for e in seen["events"])
    assert not any(s in str(seen) for s in SECRETS)
    assert count(world.stack.cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'monitor_task' AND detail->>'task_id' = %s::text", world.failed.id) == 1  # fmt: skip


def test_the_staff_role_holds_no_right_to_the_clients_words(world: World) -> None:
    c = world.stack.cluster
    for table, column in (("tasks", "title"), ("tasks", "description"), ("tasks", "input"), ("tasks", "output"), ("tasks", "error_message"), ("task_steps", "title"), ("task_steps", "input"), ("task_steps", "output"), ("task_steps", "error_message"), ("task_events", "data"), ("agents", "name"), ("agents", "instructions"), ("agents", "description")):  # fmt: skip
        assert count(c, "SELECT CASE WHEN has_column_privilege('nexoro_admin_definer', %s, %s, 'SELECT') THEN 1 ELSE 0 END", f"nexoro.{table}", column) == 0, (table, column)  # fmt: skip


def test_unknown_tasks_other_workspaces_and_bad_windows_are_refused(world: World) -> None:
    with pytest.raises(InvalidReferenceError):
        world.repo.monitor_task(world.staff.user, world.tenant, uuid4())
    other = World(world.stack)
    with pytest.raises(InvalidReferenceError):
        world.repo.monitor_task(
            world.staff.user, world.tenant, other.failed.id
        )  # another client's task
    for bad in (0, 101):
        with pytest.raises(InvalidReferenceError):
            world.repo.monitor_tenant(world.staff.user, world.tenant, bad)
    seen = other.repo.monitor_tenant(
        other.staff.user, other.tenant, 50
    )  # each client sees only its own
    assert str(world.failed.id) not in str(seen)


def test_the_database_refuses_forged_wrong_staff_and_reused_claims(world: World) -> None:
    c, tenant, staff = world.stack.cluster, world.tenant, world.staff.user
    overview = MonitorRead(tenant, window=10)
    one = MonitorRead(tenant, task_id=world.failed.id)
    for changes in ({"window": 11}, {"purpose": "platform_monitor_task"}, {"tenant": str(uuid4())}):
        assert raw(c, staff, tenant, Forged(overview, changes), OVERVIEW, (tenant, 10)) == DENIED, changes  # fmt: skip
    for changes in ({"task": str(uuid4())}, {"purpose": "platform_monitor_tenant"}):
        assert raw(c, staff, tenant, Forged(one, changes), ONE, (tenant, world.failed.id)) == DENIED, changes  # fmt: skip
    for who in (Creator(c, admin=False), Creator(c, active=False)):
        assert raw(c, who.user, tenant, overview, OVERVIEW, (tenant, 10)) == DENIED
        assert raw(c, who.user, tenant, one, ONE, (tenant, world.failed.id)) == DENIED
    assert raw(c, staff, tenant, overview, OVERVIEW, (tenant, 10)) == "ok"
    assert raw(c, staff, tenant, overview, OVERVIEW, (tenant, 10)) != "ok"  # a used claim
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'monitor_tenant' AND admin_user_id = %s", staff) == 1  # refused reads leave no row  # fmt: skip
