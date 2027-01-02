# ruff: noqa: E501, S608, S603
"""DB-1: the database-dependent invariants, proven against a REAL PostgreSQL (not scripted fakes).

How to run (the exact command):

    NEXORO_IT_PG_BIN="C:\\path\\to\\postgresql-17\\bin" uv run pytest tests/test_pg_integration.py -q

``NEXORO_IT_PG_BIN`` is the ``bin`` directory of a PostgreSQL 17 installation that includes the
contrib modules (the migrations need ``pgcrypto``). The tests start a brand-new cluster in a temporary
directory on 127.0.0.1 (see ``tests/pg_support.py``), apply the repo's bootstrap and the whole
migration chain to it, run as the real application role ``nexoro_app`` (row-level security applies)
and always stop the server and delete its files.

- Variable NOT set: every test here is skipped with the reason above. Nothing else is affected.
- Variable set but unusable (wrong directory, wrong major version, server will not start, a
  migration fails): the tests FAIL loudly. A configured database is never silently skipped.

The PostgreSQL behaviour verified here is exactly what these tests assert when they run; when they
are skipped it is unverified. The unit suite does not need any of this."""

import logging
import os
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app.agents.models import AgentCreate
from app.agents.postgres import PostgresAgentRepository
from app.connectors.executor import ToolExecutor
from app.connectors.postgres import PostgresConnectorRepository
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import TenantNotFoundError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.migrate import BASE, HEAD, REVISIONS, rollback_statements
from app.db.tenant_tx import run_in_tenant_transaction
from app.execution.runner import TaskRunner
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.memory.repository import StaleClaimError
from app.memory.service import MemoryService
from app.sandbox.backend import InProcessBackend
from app.sandbox.context import ActiveSandboxes, SandboxViolation
from app.sandbox.models import SandboxStatus
from app.sandbox.postgres import PostgresSandboxRepository
from app.sandbox.service import SandboxManager
from app.skills.errors import ConflictError
from app.skills.postgres import PostgresSkillRepository
from app.tasks.models import Origin, StepCreate, Task, TaskCreate, TaskStatus
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.repository import NewStep, NewTask
from app.tasks.service import TaskService
from app.usage.models import Category, PriceBook, PricePoint, UsageCreate, UsageFilter
from app.usage.postgres import PostgresUsageRepository
from app.usage.service import UsageService
from tests.pg_support import (
    BIN_ENV,
    Cluster,
    Member,
    add_member,
    pg_bin,
    principal_of,
    provisioned_cluster,
    rows,
    scalar,
    wait_until,
)

pytestmark = pytest.mark.pgreal
SKIP_REASON = f"real PostgreSQL tests: set {BIN_ENV} to the bin directory of a PostgreSQL 17 install (with contrib/pgcrypto)"


def _binaries() -> Any:
    if not os.environ.get(BIN_ENV):
        pytest.skip(SKIP_REASON)
    found = pg_bin()
    if found is None:
        pytest.fail(
            f"{BIN_ENV} is set to {os.environ[BIN_ENV]!r} but that directory has no initdb/pg_ctl"
        )
    version = subprocess.run(
        [str(found / ("postgres.exe" if os.name == "nt" else "postgres")), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if " 17." not in version:
        pytest.fail(
            f"{BIN_ENV} must point at PostgreSQL 17 (the major version the migrations target); found: {version.strip()}"
        )
    return found


@pytest.fixture(scope="session")
def pg_cluster() -> Iterator[Cluster]:
    cluster = provisioned_cluster(_binaries())
    try:
        yield cluster
    finally:
        cluster.stop()


@pytest.fixture
def fresh_cluster() -> Iterator[Cluster]:
    """An EMPTY cluster (bootstrap only, no migrations) for the migration tests."""
    cluster = Cluster(_binaries())
    try:
        cluster.start()
        cluster.bootstrap()
        yield cluster
    finally:
        cluster.stop()


# ---------------------------------------------------------------------------- the real stack


class DbError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Stack:
    """Every Postgres repository over ONE application-role engine, plus helpers."""

    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.engine = cluster.app_engine()
        self.signer = cluster.signer()
        e, s = self.engine, self.signer
        self.agents = PostgresAgentRepository(e, s)
        self.skills = PostgresSkillRepository(e, s)
        self.tasks_repo = PostgresTaskRepository(e, s)
        self.connectors = PostgresConnectorRepository(e, s)
        self.memory_repo = PostgresMemoryRepository(e, s)
        self.usage_repo = PostgresUsageRepository(e, s)
        self.sandbox_repo = PostgresSandboxRepository(e, s)
        self.memory = MemoryService(self.memory_repo, self.agents)
        self.tasks = TaskService(self.tasks_repo, self.agents, self.skills, self.memory)
        self.usage = UsageService(self.usage_repo, self.tasks_repo)
        self.active = ActiveSandboxes()
        connections = ConnectionService(self.connectors, ToolRegistry([]), None, agents=self.agents)
        self.executor = ToolExecutor(
            self.connectors,
            ToolRegistry([]),
            connections,
            self.agents,
            self.skills,
            self.tasks_repo,
            sandboxes=self.active,
        )
        self.backend = InProcessBackend(profile="test")
        self.sandbox = SandboxManager(
            self.sandbox_repo, self.executor, self.backend, registry=self.active
        )

    def member(self, tenant: UUID | None = None, role: str = "owner") -> Member:
        return add_member(self.cluster, tenant, role)

    def agent(self, who: Member) -> UUID:
        return self.agents.create(principal_of(who), AgentCreate(name="a", instructions="work")).id

    def task(
        self,
        who: Member,
        agent: UUID,
        *,
        steps: tuple[dict[str, Any], ...] = (),
        max_attempts: int = 3,
        scope: tuple[str, ...] = (),
    ) -> Task:
        new = NewTask(
            id=uuid4(), title="t", description="", input={}, priority=50, status=TaskStatus.QUEUED, agent_id=agent,
            skill_id=None, skill_version=None, subject_ref=None, conversation_id=None, parent_task_id=None,
            delegated_by_agent_id=None, depth=0, origin=Origin.API, max_attempts=max_attempts, tool_scope=list(scope),
            idempotency_key=None, request_hash=None, agent_version=1,
        )  # fmt: skip
        built = [NewStep(uuid4(), i, f"s{i}", None, s) for i, s in enumerate(steps, start=1)]
        return self.tasks_repo.insert_task(principal_of(who), new, built)

    def claim(self, who: Member, worker: str, lease: int = 60) -> Task | None:
        return self.tasks.claim(principal_of(who), worker, lease)

    def sql(self, who: Member, statement: str, params: tuple[Any, ...] = ()) -> int:
        """One statement as the application role under the tenant's signed context. Returns the row
        count; a constraint or policy violation raises DbError with the SQLSTATE."""
        known = {c: (lambda c=c: DbError(c)) for c in ("23502", "23503", "23505", "23514", "42501")}

        def work(c: Any) -> int:
            return int(c.exec_driver_sql(statement, params).rowcount)

        done: int = run_in_tenant_transaction(
            self.engine, self.signer, principal_of(who), work, known
        )
        return done

    def read(
        self, who: Member, statement: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]:
        def work(c: Any) -> list[tuple[Any, ...]]:
            return [tuple(r) for r in c.exec_driver_sql(statement, params).all()]

        found: list[tuple[Any, ...]] = run_in_tenant_transaction(
            self.engine, self.signer, principal_of(who), work
        )
        return found

    @contextmanager
    def inject(self, startswith: str) -> Iterator[None]:
        """Make the database fail (as an outage would) for statements that start with this text."""

        def hook(
            conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
        ) -> None:
            if statement.lstrip().startswith(startswith):
                raise OperationalError(
                    statement, parameters, psycopg.OperationalError("injected outage")
                )

        event.listen(self.engine, "before_cursor_execute", hook)
        try:
            yield
        finally:
            event.remove(self.engine, "before_cursor_execute", hook)


@pytest.fixture(scope="session")
def stack(pg_cluster: Cluster) -> Iterator[Stack]:
    s = Stack(pg_cluster)
    try:
        yield s
    finally:
        s.engine.dispose()


def expect_sqlstate(cluster: Cluster, sqlstate: str, statement: str, params: list[Any]) -> None:
    with pytest.raises(psycopg.Error) as raised, cluster.admin() as conn:
        conn.execute(statement.encode(), params)
    assert raised.value.sqlstate == sqlstate


def threads(count: int, work: Callable[[int], Any]) -> list[Any]:
    """Run ``work(i)`` in ``count`` threads released together; results (or exceptions) in order."""
    barrier = threading.Barrier(count)
    out: list[Any] = [None] * count

    def go(i: int) -> None:
        barrier.wait()
        try:
            out[i] = work(i)
        except BaseException as error:  # noqa: BLE001 - reported to the test
            out[i] = error

    pool = [threading.Thread(target=go, args=(i,)) for i in range(count)]
    for t in pool:
        t.start()
    for t in pool:
        t.join(timeout=120)
    return out


# ---------------------------------------------------------------------------- migrations


@pytest.mark.registry
def test_the_whole_chain_applies_to_a_fresh_postgres_17_and_is_recorded(
    pg_cluster: Cluster,
) -> None:
    assert int(scalar(pg_cluster, "SHOW server_version_num")) // 10000 == 17
    assert (
        scalar(pg_cluster, "SELECT version_num FROM nexoro_migrations.alembic_version")
        == HEAD
        == REVISIONS[-1].id
    )
    for table in (
        "agents",
        "agent_versions",
        "agent_publications",
        "tasks",
        "task_steps",
        "usage_records",
        "usage_estimates",
        "sandbox_executions",
        "task_handovers",
        "conversation_events",
        "token_budgets",
        "token_reservations",
        "platform_counters",
    ):
        assert (
            scalar(pg_cluster, "SELECT to_regclass(%s) IS NOT NULL", [f"nexoro.{table}"]) is True
        ), table


@pytest.mark.registry
def test_catalog_forced_rls_exact_grants_policies_keys_and_indexes(pg_cluster: Cluster) -> None:
    from app.agents import tier_sql, version_sql
    from app.memory import conversation_sql
    from app.sandbox import sql as sandbox_sql
    from app.usage import budget_sql
    from app.usage import sql as usage_sql

    expected_insert = {
        "usage_records": set(usage_sql.RECORD_INSERT),
        "usage_estimates": set(usage_sql.ESTIMATE_INSERT),
        "sandbox_executions": set(sandbox_sql.INSERT_COLUMNS),
        "agent_versions": set(tier_sql.INSERT_COLUMNS),  # the av1 columns plus the tier
        "agent_publications": set(version_sql._PUBLICATION_INSERT),
        "conversation_events": set(
            conversation_sql.EVENT_INSERT
        ),  # seq and created_at are defaults
        "messages": set(
            conversation_sql.MESSAGE_INSERT
        ),  # the mem1 columns plus provenance and key
        "token_reservations": set(budget_sql.RESERVATION_INSERT),
    }
    expected_update = {
        "usage_records": set(),
        "usage_estimates": set(),
        "sandbox_executions": set(sandbox_sql.UPDATE_COLUMNS),
        "agent_versions": set(),
        "agent_publications": set(),
        "conversation_events": set(),
        "messages": set(),
        "token_reservations": set(budget_sql.RESERVATION_UPDATE),
    }
    for table, inserts in expected_insert.items():
        qualified = f"nexoro.{table}"
        assert rows(
            pg_cluster,
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            [qualified],
        ) == [(True, True)], table
        for privilege in ("DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            assert (
                scalar(
                    pg_cluster,
                    "SELECT has_table_privilege('nexoro_app', %s, %s)",
                    [qualified, privilege],
                )
                is False
            ), (table, privilege)
        assert (
            scalar(
                pg_cluster, "SELECT has_table_privilege('nexoro_app', %s, 'SELECT')", [qualified]
            )
            is True
        )
        for privilege, wanted in (("INSERT", inserts), ("UPDATE", expected_update[table])):
            have = {
                r[0]
                for r in rows(
                    pg_cluster,
                    "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, %s)",
                    [qualified, privilege],
                )
            }
            assert have == wanted, (table, privilege, have ^ wanted)
        assert (
            rows(
                pg_cluster,
                "SELECT count(*) FROM pg_policies WHERE schemaname = 'nexoro' AND tablename = %s AND NOT ('nexoro_app' = ANY(roles))",
                [table],
            )
            == [
                (
                    {
                        "token_reservations": 3,
                        "agent_versions": 3,
                        "agent_publications": 2,
                        "token_budgets": 4,
                        "task_events": 1,
                        "usage_records": 1,
                    }.get(table, 0),
                )
            ]
        )  # bg2_0001: owner policies, platform rows; ad5_0001 and ad7_0001, ad12_0001: the staff functions' policies
    policies = {
        r[0]: r[1]
        for r in rows(
            pg_cluster,
            "SELECT policyname, qual FROM pg_policies WHERE tablename = 'sandbox_executions' AND cmd = 'UPDATE'",
        )
    }
    assert (
        list(policies) == ["sb1_sandboxes_update"] and "running" in policies["sb1_sandboxes_update"]
    )
    constraints = {
        r[0]
        for r in rows(
            pg_cluster,
            "SELECT conname FROM pg_constraint WHERE connamespace = 'nexoro'::regnamespace",
        )
    }
    for name in (
        "usage_key_once",
        "usage_task_fk",
        "usage_version_fk",
        "usage_corrects_fk",
        "estimates_once",
        "estimates_usage_fk",
        "sandbox_attempt_once",
        "sandbox_task_fk",
        "sandbox_version_fk",
        "tasks_agent_version_fk",
        "agent_versions_agent_fk",
        "conv_events_conversation_fk",
        "conv_events_task_fk",
        "messages_task_fk",
        "messages_source_check",
        "token_budgets_agent_fk",
        "token_reservations_key_once",
        "token_reservations_task_fk",
        "token_reservations_agent_fk",
    ):
        assert name in constraints, name
    indexes = {
        r[0]
        for r in rows(pg_cluster, "SELECT indexname FROM pg_indexes WHERE schemaname = 'nexoro'")
    }
    assert {
        "usage_time_idx",
        "usage_task_idx",
        "usage_agent_idx",
        "usage_estimates_latest_idx",
        "sandbox_task_idx",
        "agent_publications_current_idx",
        "conv_events_tenant_idx",
        "conv_events_conversation_idx",
        "conv_events_dedupe_key",
        "messages_idem_key",
        "token_budgets_tenant_key",
        "token_budgets_agent_key",
        "token_reservations_status_idx",
        "token_reservations_agent_idx",
        "usage_budget_idx",
    } <= indexes
    # token_budgets: forced RLS, the app may delete a limit and change only the limit itself
    assert rows(
        pg_cluster,
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'nexoro.token_budgets'::regclass",
    ) == [(True, True)]
    assert (
        scalar(
            pg_cluster, "SELECT has_table_privilege('nexoro_app', 'nexoro.token_budgets', 'DELETE')"
        )
        is True
    )
    for privilege, wanted in (
        ("INSERT", set(budget_sql.BUDGET_INSERT)),
        ("UPDATE", set(budget_sql.BUDGET_UPDATE)),
    ):
        have = {
            r[0]
            for r in rows(
                pg_cluster,
                "SELECT attname FROM pg_attribute WHERE attrelid = 'nexoro.token_budgets'::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, %s)",
                [privilege],
            )
        }
        assert have == wanted, (privilege, have ^ wanted)
    # the aggregate platform counters: no RLS and no tenant column by design, two counters only
    assert rows(
        pg_cluster,
        "SELECT relrowsecurity FROM pg_class WHERE oid = 'nexoro.platform_counters'::regclass",
    ) == [(False,)]
    for privilege in ("SELECT", "INSERT", "UPDATE"):  # bg2_0001: no privilege of any kind remains
        assert {
            r[0]
            for r in rows(
                pg_cluster,
                "SELECT attname FROM pg_attribute WHERE attrelid = 'nexoro.platform_counters'::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, %s)",
                [privilege],
            )
        } == set(), privilege
    for privilege in ("DELETE", "TRUNCATE"):
        assert (
            scalar(
                pg_cluster,
                "SELECT has_table_privilege('nexoro_app', 'nexoro.platform_counters', %s)",
                [privilege],
            )
            is False
        ), privilege


def test_av2_backfill_runs_on_real_postgres_cases_counts_and_idempotency(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "av1_0001")
    tenant = add_member(cluster).tenant
    other = add_member(cluster).tenant
    legacy = {
        name: uuid4() for name in ("active", "disabled", "published", "drafts", "blank", "other")
    }
    user = uuid4()
    with cluster.admin() as conn:
        for name, tid, text, enabled in (
            ("active", tenant, "Handle support.", True),
            ("disabled", tenant, "Old billing.", False),
            ("published", tenant, "Legacy text.", True),
            ("drafts", tenant, "Draft only.", True),
            ("blank", tenant, "   ", True),
            ("other", other, "Tenant B.", True),
        ):
            conn.execute(
                "INSERT INTO nexoro.agents (id, tenant_id, name, instructions, enabled) VALUES (%s, %s, %s, %s, %s)",
                [legacy[name], tid, name, text, enabled],
            )
        for v, text in ((1, "Live one."), (2, "Draft two."), (3, "Live three.")):
            conn.execute(
                "INSERT INTO nexoro.agent_versions (agent_id, tenant_id, version, instructions, created_by) VALUES (%s, %s, %s, %s, %s)",
                [legacy["published"], tenant, v, text, user],
            )
        for v in (1, 3):
            conn.execute(
                "INSERT INTO nexoro.agent_publications (tenant_id, agent_id, version, published_by) VALUES (%s, %s, %s, %s)",
                [tenant, legacy["published"], v, user],
            )
        for v in (1, 2):
            conn.execute(
                "INSERT INTO nexoro.agent_versions (agent_id, tenant_id, version, instructions, created_by) VALUES (%s, %s, %s, %s, %s)",
                [legacy["drafts"], tenant, v, f"Draft v{v}", user],
            )
    notices: list[str] = []
    cluster.migrate("av1_0001", "av2_0001", notices=notices)
    nil = "00000000-0000-0000-0000-000000000000"

    def versions(name: str) -> list[tuple[Any, ...]]:
        return rows(
            cluster,
            "SELECT version, instructions, created_by::text FROM nexoro.agent_versions WHERE agent_id = %s ORDER BY version",
            [legacy[name]],
        )

    def published(name: str) -> list[int]:
        return [
            r[0]
            for r in rows(
                cluster,
                "SELECT version FROM nexoro.agent_publications WHERE agent_id = %s ORDER BY seq",
                [legacy[name]],
            )
        ]

    for name, text in (
        ("active", "Handle support."),
        ("disabled", "Old billing."),
        ("other", "Tenant B."),
    ):
        assert versions(name) == [(1, text, nil)] and published(name) == [1], name
    assert (
        scalar(cluster, "SELECT enabled FROM nexoro.agents WHERE id = %s", [legacy["disabled"]])
        is False
    )  # disabled stays disabled
    assert [v[1] for v in versions("published")] == [
        "Live one.",
        "Draft two.",
        "Live three.",
    ] and published("published") == [1, 3]
    assert (
        versions("drafts")[0][2] != nil and published("drafts") == []
    )  # a draft is never published for someone
    assert versions("blank") == [] and published("blank") == []  # nothing invented
    assert any(
        "backfilled=3" in n and "drafts_unpublished=1" in n and "blank_unresolved=1" in n
        for n in notices
    ), notices
    before = rows(cluster, "SELECT agent_id, version FROM nexoro.agent_versions ORDER BY 1, 2")
    cluster.run_statements(
        REVISIONS[[r.id for r in REVISIONS].index("av2_0001")].upgrade()
    )  # a second run changes nothing
    assert (
        rows(cluster, "SELECT agent_id, version FROM nexoro.agent_versions ORDER BY 1, 2") == before
    )
    cluster.migrate("av2_0001", HEAD)
    # A rollback runs the revisions ABOVE its target: to undo av1 itself the target is the one below
    # it (kn1_0001). av1's rollback must refuse because agent versions (the backfilled ones) exist.
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements(HEAD, "kn1_0001"))
    assert "rollback refused" in str(refused.value)
    assert scalar(cluster, "SELECT to_regclass('nexoro.agent_versions') IS NOT NULL") is True
    assert (
        scalar(cluster, "SELECT version_num FROM nexoro_migrations.alembic_version") == HEAD
    )  # all or nothing
    assert (
        scalar(cluster, "SELECT count(*) FROM nexoro.agent_versions") == 8
    )  # 3 backfilled + 3 + 2 existing


def test_tier_defaults_old_versions_to_worker_is_checked_and_guards_its_own_rollback(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "sb1_0001")
    tenant, agent, user = add_member(cluster).tenant, uuid4(), uuid4()
    version = "INSERT INTO nexoro.agent_versions (agent_id, tenant_id, version, instructions, created_by{}) VALUES (%s, %s, %s, 'x', %s{})"
    with cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.agents (id, tenant_id, name, instructions, enabled) VALUES (%s, %s, 'a', 'x', true)",
            [agent, tenant],
        )
        conn.execute(version.format("", ""), [agent, tenant, 1, user])
    cluster.migrate("sb1_0001", HEAD)
    assert scalar(cluster, "SELECT tier FROM nexoro.agent_versions WHERE version = 1") == "worker"
    with pytest.raises(psycopg.Error):  # a tier outside nano / worker / boss is refused
        with cluster.admin() as conn:
            conn.execute(version.format(", tier", ", 'oracle'"), [agent, tenant, 2, user])
    with cluster.admin() as conn:
        conn.execute(version.format(", tier", ", 'boss'"), [agent, tenant, 2, user])
    with pytest.raises(psycopg.Error) as refused:  # dropping the column would demote that boss
        cluster.run_statements(rollback_statements(HEAD, "sb1_0001"))
    assert "tr1 downgrade refused" in str(refused.value)
    with cluster.admin() as conn:  # (owner-level cleanup, only to prove the rollback path itself)
        conn.execute("DELETE FROM nexoro.agent_versions WHERE version = 2")
    cluster.run_statements(rollback_statements(HEAD, "sb1_0001"))
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'agent_versions' AND column_name = 'tier'",
        )
        == 0
    )


@pytest.mark.registry
def test_full_rollback_then_reapply_on_an_empty_database(fresh_cluster: Cluster) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    cluster.run_statements(rollback_statements(HEAD, BASE))
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname IN ('nexoro', 'nexoro_sec', 'nexoro_auth', 'nexoro_admin', 'nexoro_migrations') AND c.relkind IN ('r', 'v', 'S')",
        )
        == 0
    )
    cluster.migrate(BASE, HEAD)  # compatible with a clean second apply
    assert scalar(cluster, "SELECT version_num FROM nexoro_migrations.alembic_version") == HEAD


def test_rollback_refuses_while_usage_or_sandbox_data_exists(fresh_cluster: Cluster) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    cluster.add_signing_key()
    stack = Stack(cluster)
    try:
        who = stack.member()
        task = stack.task(who, stack.agent(who))
        claimed = stack.claim(who, "w1")
        assert claimed is not None and claimed.id == task.id
        stack.usage.record_task_attempt(principal_of(who), claimed, "w1")
    finally:
        stack.engine.dispose()
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(
            rollback_statements(HEAD, "st1_0001")
        )  # sb1 (empty) then us1 (has data)
    assert "rollback refused" in str(refused.value)
    assert scalar(cluster, "SELECT count(*) FROM nexoro.usage_records") == 1  # nothing was dropped
    assert (
        scalar(cluster, "SELECT to_regclass('nexoro.sandbox_executions') IS NOT NULL") is True
    )  # sb1's drop rolled back too
    assert scalar(cluster, "SELECT version_num FROM nexoro_migrations.alembic_version") == HEAD


# ---------------------------------------------------------------------------- tenant isolation (application role)


def test_rls_shows_each_tenant_only_its_own_rows_and_nothing_without_a_context(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    ta = stack.task(a, stack.agent(a))
    tb = stack.task(b, stack.agent(b))
    for who, task in ((a, ta), (b, tb)):
        claimed = stack.claim(who, "w1")
        assert claimed is not None and claimed.id == task.id
        stack.usage.record_task_attempt(principal_of(who), claimed, "w1")
        stack.sandbox.open(principal_of(who), claimed, "w1", 60)._close("completed")
    for who, mine, theirs in ((a, ta, tb), (b, tb, ta)):
        assert stack.read(who, "SELECT DISTINCT tenant_id FROM nexoro.usage_records") == [
            (who.tenant,)
        ]
        assert (
            stack.read(who, "SELECT id FROM nexoro.usage_records WHERE task_id = %s", (theirs.id,))
            == []
        )
        assert stack.read(
            who, "SELECT task_id FROM nexoro.sandbox_executions WHERE task_id = %s", (mine.id,)
        ) == [(mine.id,)]
        assert (
            stack.read(
                who, "SELECT 1 FROM nexoro.sandbox_executions WHERE task_id = %s", (theirs.id,)
            )
            == []
        )
        assert (
            stack.read(who, "SELECT 1 FROM nexoro.agents WHERE tenant_id = %s", (theirs.tenant_id,))
            == []
        )
    with stack.engine.begin() as conn:  # the application role with NO tenant context sees nothing
        for table in ("usage_records", "sandbox_executions", "agents", "tasks", "agent_versions"):
            assert conn.exec_driver_sql(f"SELECT count(*) FROM nexoro.{table}").scalar() == 0, table
    with stack.engine.begin() as conn:  # and a forged context is refused, not ignored
        conn.exec_driver_sql("SELECT set_config('app.ctx', 'v1.forged.forged', true)")
        with pytest.raises(Exception, match="principal context rejected|InsufficientPrivilege"):
            conn.exec_driver_sql("SELECT count(*) FROM nexoro.usage_records").scalar()


def test_the_application_role_cannot_write_into_another_tenant_or_rewrite_history(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    ta = stack.task(a, stack.agent(a))
    claimed = stack.claim(a, "w1")
    assert claimed is not None
    usage = stack.usage.record_task_attempt(principal_of(a), claimed, "w1")[0]
    insert = "INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, created_by) VALUES (%s, %s, 'external_api', 1, 'request', 'actual', 'it', %s, %s)"
    with pytest.raises(DbError) as foreign:  # tenant A's context writing a row that claims tenant B
        stack.sql(a, insert, (uuid4(), b.tenant, f"k{uuid4()}", a.user))
    assert foreign.value.code == "42501"
    assert (
        stack.sql(a, insert, (uuid4(), a.tenant, f"k{uuid4()}", a.user)) == 1
    )  # its own tenant is fine
    for statement, params in (
        ("UPDATE nexoro.usage_records SET quantity = 99 WHERE id = %s", (usage.id,)),
        ("DELETE FROM nexoro.usage_records WHERE id = %s", (usage.id,)),
        ("UPDATE nexoro.agent_versions SET instructions = 'x' WHERE agent_id = %s", (ta.agent_id,)),
        ("UPDATE nexoro.agent_versions SET tier = 'boss' WHERE agent_id = %s", (ta.agent_id,)),
        ("DELETE FROM nexoro.agent_versions WHERE agent_id = %s", (ta.agent_id,)),
        ("DELETE FROM nexoro.agent_publications WHERE agent_id = %s", (ta.agent_id,)),
    ):
        with pytest.raises(DbError) as denied:
            stack.sql(a, statement, params)
        assert denied.value.code == "42501", statement  # no privilege: history is append-only
    assert (
        scalar(stack.cluster, "SELECT quantity FROM nexoro.usage_records WHERE id = %s", [usage.id])
        == 1
    )


def test_cross_tenant_references_are_refused_by_the_database_itself(stack: Stack) -> None:
    a, b = stack.member(), stack.member()
    agent_a = stack.agent(a)
    task_a = stack.task(a, agent_a)
    cluster = stack.cluster
    usage_id = uuid4()
    base = "INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, created_by, {col}) VALUES (%s, %s, 'external_api', 1, 'request', 'actual', 'it', %s, %s, {val})"
    # the superuser bypasses RLS, so these prove the tenant-composite FOREIGN KEYS, not the policies
    expect_sqlstate(
        cluster,
        "23503",
        base.format(col="task_id", val="%s"),
        [usage_id, b.tenant, f"k{uuid4()}", b.user, task_a.id],
    )
    expect_sqlstate(
        cluster,
        "23503",
        base.format(col="agent_id", val="%s"),
        [usage_id, b.tenant, f"k{uuid4()}", b.user, agent_a],
    )
    expect_sqlstate(
        cluster,
        "23503",
        "INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, created_by, agent_id, agent_version) VALUES (%s, %s, 'external_api', 1, 'request', 'actual', 'it', %s, %s, %s, 1)",
        [usage_id, b.tenant, f"k{uuid4()}", b.user, agent_a],
    )
    mine = uuid4()
    with cluster.admin() as conn:
        conn.execute(
            base.format(col="task_id", val="%s").encode(),
            [mine, a.tenant, f"k{uuid4()}", a.user, task_a.id],
        )
    expect_sqlstate(
        cluster,
        "23503",
        base.format(col="corrects_usage_id", val="%s"),
        [uuid4(), b.tenant, f"k{uuid4()}", b.user, mine],
    )
    expect_sqlstate(
        cluster,
        "23503",
        "INSERT INTO nexoro.sandbox_executions (id, tenant_id, task_id, attempt, worker, agent_id, agent_version, backend, isolation, limits, created_by) VALUES (%s, %s, %s, 1, 'w', %s, 1, 'in_process', 'logical', '{}'::jsonb, %s)",
        [uuid4(), b.tenant, task_a.id, agent_a, b.user],
    )
    other_agent = stack.agent(b)
    expect_sqlstate(
        cluster,
        "23503",
        "UPDATE nexoro.tasks SET agent_id = %s WHERE id = %s",
        [other_agent, task_a.id],
    )  # another tenant's agent
    expect_sqlstate(
        cluster,
        "23503",
        "INSERT INTO nexoro.usage_estimates (tenant_id, usage_id, amount, currency, unit_price, pricing_version, pricing_source) VALUES (%s, %s, 1, 'EUR', 1, 'v1', 's')",
        [b.tenant, mine],
    )
    # the application layer agrees: the same attempts are refused before reaching the database
    with pytest.raises(TenantNotFoundError):
        stack.usage.record(
            principal_of(b),
            UsageCreate(
                category=Category.EXTERNAL_API,
                quantity=Decimal(1),
                unit="request",
                source="it",
                idempotency_key=f"k{uuid4()}",
                task_id=task_a.id,
            ),
        )


# ---------------------------------------------------------------------------- claims, fencing, concurrency


def test_two_workers_never_claim_the_same_task_with_real_concurrent_connections(
    stack: Stack,
) -> None:
    who = stack.member()
    agent = stack.agent(who)
    for _ in range(5):  # one task, two racing claimers, five times over
        task = stack.task(who, agent)
        won = [
            r
            for r in threads(
                2, lambda i: stack.tasks_repo.claim_next(principal_of(who), f"w{i}", 60)
            )
            if isinstance(r, Task)
        ]
        assert [t.id for t in won] == [task.id]
        assert stack.tasks_repo.cancel_tree(principal_of(who), task.id, "done")
    many = [stack.task(who, agent).id for _ in range(12)]  # six workers drain twelve tasks
    seen: list[UUID] = []
    lock = threading.Lock()

    def drain(i: int) -> None:
        while (t := stack.tasks_repo.claim_next(principal_of(who), f"d{i}", 60)) is not None:
            with lock:
                seen.append(t.id)

    threads(6, lambda i: drain(i))
    assert sorted(seen) == sorted(many)  # every task exactly once


def lapse(stack: Stack, who: Member, task: Task) -> None:
    with stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.tasks SET claim_expires_at = now() - interval '1 minute' WHERE id = %s",
            [task.id],
        )


def test_a_stale_worker_can_neither_record_an_attempt_nor_open_a_sandbox(stack: Stack) -> None:
    who = stack.member()
    task = stack.task(who, stack.agent(who), max_attempts=3)
    first = stack.claim(who, "w1")
    assert first is not None and first.id == task.id
    lapse(stack, who, first)
    second = stack.claim(who, "w2")  # expires w1's lease and takes the task over
    assert second is not None and second.id == task.id and second.attempts == 2
    p = principal_of(who)
    with pytest.raises(StaleClaimError):
        stack.usage.record_task_attempt(p, first, "w1")  # w1's attempt 1
    with pytest.raises(StaleClaimError):
        stack.usage.record_task_attempt(p, second, "w1")  # right attempt, wrong worker
    with pytest.raises(StaleClaimError):
        stack.sandbox.open(p, first, "w1", 60)
    with pytest.raises(StaleClaimError):
        stack.sandbox.open(p, second, "w1", 60)
    assert (
        scalar(
            stack.cluster, "SELECT count(*) FROM nexoro.usage_records WHERE task_id = %s", [task.id]
        )
        == 0
    )
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == 0
    )
    assert stack.backend.live() == 0  # the failed opens left no environment behind
    assert stack.usage.record_task_attempt(p, second, "w2")[1] is True  # the real holder can
    session = stack.sandbox.open(p, second, "w2", 60)
    session._close("completed")


def test_a_crashed_attempts_execution_is_found_and_closed_on_real_postgres(stack: Stack) -> None:
    who = stack.member()
    task = stack.task(who, stack.agent(who), max_attempts=3)
    first = stack.claim(who, "w1")
    assert first is not None and first.id == task.id
    p = principal_of(who)
    crashed = stack.sandbox.open(p, first, "w1", 60)  # the worker dies here: no close, no destroy
    lapse(stack, who, first)
    second = stack.claim(who, "w2")
    assert second is not None and second.attempts == 2
    future = datetime.now(UTC) + timedelta(days=1)
    assert [r.id for r in stack.sandbox_repo.list_running(p, future, 10)] == [crashed.id]
    session = stack.sandbox.open(p, second, "w2", 60)  # the new attempt recovers the old one first
    assert stack.backend.live() == 1  # the crashed attempt's environment is gone, the new one is up
    states = scalar(
        stack.cluster,
        "SELECT string_agg(attempt || ':' || status || ':' || coalesce(outcome_code, '') || ':' || cleanup, ',' ORDER BY attempt) "
        "FROM nexoro.sandbox_executions WHERE task_id = %s",
        [task.id],
    )
    assert states == "1:abandoned:worker_lost:done,2:running::pending"
    assert [r.attempt for r in stack.sandbox_repo.list_running(p, future, 10)] == [2]
    assert stack.sandbox.recover_earlier_attempts(p, second) == 0  # idempotent
    stack.sandbox.recover_orphans(
        p, lambda task_id, attempt: True, now=future
    )  # a live task is left alone
    assert [r.attempt for r in stack.sandbox_repo.list_running(p, future, 10)] == [2]
    session._close("completed")
    assert stack.backend.live() == 0


def test_the_fenced_write_locks_the_claim_row_so_a_takeover_must_wait(stack: Stack) -> None:
    who = stack.member()
    task = stack.task(who, stack.agent(who))
    claimed = stack.claim(who, "w1")
    assert claimed is not None
    from app.db.tenant_tx import _SET_CONTEXT, _TXID
    from app.memory.postgres import _FENCE_TASK

    p = principal_of(who)
    holder = stack.engine.connect()
    try:
        trans = holder.begin()
        token = stack.signer.sign(
            p.user_id, p.tenant.tenant_id, int(holder.exec_driver_sql(_TXID).scalar_one())
        )
        holder.exec_driver_sql(_SET_CONTEXT, (token,))
        assert (
            holder.exec_driver_sql(_FENCE_TASK, (who.tenant, task.id, "w1", 1)).all() != []
        )  # the claim is held, row locked FOR SHARE
        outcome: list[Any] = []
        cancel = threading.Thread(
            target=lambda: outcome.append(stack.tasks_repo.cancel_tree(p, task.id, "takeover"))
        )
        cancel.start()  # an UPDATE of the same row (what any takeover or finish does)
        assert not wait_until(lambda: bool(outcome), timeout=1.5)  # blocked behind the lock
        trans.commit()  # the fenced writer finishes...
        cancel.join(timeout=30)
        assert outcome and outcome[0]  # ...and only then does the update go through
    finally:
        holder.close()
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "cancelled"
    )


def test_concurrent_duplicate_usage_events_are_stored_once_and_conflicts_are_refused(
    stack: Stack,
) -> None:
    who = stack.member()
    p = principal_of(who)
    key = f"dup:{uuid4()}"

    def record(quantity: int) -> Any:
        return stack.usage.record(
            p,
            UsageCreate(
                category=Category.EXTERNAL_API,
                quantity=Decimal(quantity),
                unit="request",
                source="it",
                idempotency_key=key,
            ),
        )

    results = threads(12, lambda i: record(1 if i % 2 == 0 else 5))
    created = [r for r in results if isinstance(r, tuple) and r[1] is True]
    assert (
        len(created) == 1
        and scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.usage_records WHERE idempotency_key = %s",
            [key],
        )
        == 1
    )
    winner = created[0][0].quantity
    for r in (
        results
    ):  # same measurement: the stored record; different measurement: a conflict, never a second row
        assert isinstance(r, ConflictError) or (
            isinstance(r, tuple) and r[0].id == created[0][0].id
        )
    assert sum(isinstance(r, ConflictError) for r in results) == 6 and winner in (1, 5)
    other = stack.member()  # the same key in another tenant is its own record
    assert (
        stack.usage.record(
            principal_of(other),
            UsageCreate(
                category=Category.EXTERNAL_API,
                quantity=Decimal(1),
                unit="request",
                source="it",
                idempotency_key=key,
            ),
        )[1]
        is True
    )


def test_concurrent_sandbox_opens_for_one_attempt_create_exactly_one_row(stack: Stack) -> None:
    who = stack.member()
    task = stack.task(who, stack.agent(who))
    claimed = stack.claim(who, "w1")
    assert claimed is not None
    p = principal_of(who)
    results = threads(8, lambda i: stack.sandbox.open(p, claimed, "w1", 60))
    winners = [r for r in results if not isinstance(r, BaseException)]
    assert len(winners) == 1 and all(
        isinstance(r, (ConflictError, SandboxViolation))
        for r in results
        if isinstance(r, BaseException)
    )
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == 1
    )
    winners[0]._close("completed")
    assert stack.backend.live() == 0


# ---------------------------------------------------------------------------- sandbox lifecycle and audit immutability


def test_closed_and_abandoned_sandbox_rows_can_never_be_changed(stack: Stack) -> None:
    who = stack.member()
    p = principal_of(who)
    agent = stack.agent(who)
    stack.task(who, agent)
    one = stack.claim(who, "w1")
    assert one is not None
    session = stack.sandbox.open(p, one, "w1", 60)
    closed = session._close("completed")
    assert (
        closed is not None and closed.status is SandboxStatus.COMPLETED and closed.cleanup == "done"
    )
    assert session._close("failed", "late") is None  # a second close finds it already ended
    assert (
        stack.sandbox.reap(p, datetime.now(UTC) + timedelta(days=1)) == 0
    )  # the reaper leaves closed rows alone
    row = scalar(
        stack.cluster, "SELECT status FROM nexoro.sandbox_executions WHERE id = %s", [session.id]
    )
    assert row == "completed"
    # the application role cannot touch a closed row: the UPDATE policy only admits running rows
    assert (
        stack.sql(
            who,
            "UPDATE nexoro.sandbox_executions SET status = 'failed', outcome_code = 'x' WHERE id = %s",
            (session.id,),
        )
        == 0
    )
    with pytest.raises(DbError) as identity:  # and identity columns have no UPDATE grant at all
        stack.sql(
            who, "UPDATE nexoro.sandbox_executions SET worker = 'evil' WHERE id = %s", (session.id,)
        )
    assert identity.value.code == "42501"
    with pytest.raises(DbError) as gone:
        stack.sql(who, "DELETE FROM nexoro.sandbox_executions WHERE id = %s", (session.id,))
    assert gone.value.code == "42501"
    stack.task(who, agent)
    two = stack.claim(who, "w2")
    assert two is not None
    crashed = stack.sandbox.open(p, two, "w2", 60)  # a worker that dies before closing
    assert stack.sandbox.reap(p, datetime.now(UTC) + timedelta(days=1)) == 1
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.sandbox_executions WHERE id = %s",
            [crashed.id],
        )
        == "abandoned"
    )
    assert crashed._close("completed") is None  # an abandoned row cannot be overwritten either
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.sandbox_executions WHERE id = %s",
            [crashed.id],
        )
        == "abandoned"
    )
    assert stack.backend.live() == 0


# ---------------------------------------------------------------------------- the real runner, usage and sandbox together


def run_one_task(
    stack: Stack,
    who: Member,
    *,
    steps: tuple[dict[str, Any], ...] = (
        {
            "proposal": {
                "kind": "learning",
                "key": "k",
                "content": "c",
                "evidence": ["task:00000000-0000-4000-8000-000000000001"],
            }
        },
    ),
) -> tuple[Task, Any]:
    task = stack.task(who, stack.agent(who), steps=steps)
    runner = TaskRunner(stack.tasks, stack.executor, stack.sandbox, usage=stack.usage)
    return task, runner


def test_every_attempt_has_one_sandbox_and_the_usage_record_agrees_with_it(stack: Stack) -> None:
    who = stack.member()
    p = principal_of(who)
    task, runner = run_one_task(stack, who)
    report = runner.run_once(p, "w1")
    assert (report.outcome, report.task_id) == ("completed", task.id)
    sandboxes = rows(
        stack.cluster,
        "SELECT id, attempt, status, cleanup, steps_run, agent_id, agent_version FROM nexoro.sandbox_executions WHERE task_id = %s",
        [task.id],
    )
    assert (
        len(sandboxes) == 1
        and sandboxes[0][1:5] == (1, "completed", "done", 1)
        and sandboxes[0][5:] == (task.agent_id, 1)
    )
    usage = rows(
        stack.cluster,
        "SELECT provenance->>'sandbox_id', provenance->>'isolation', agent_id, agent_version, cost_amount FROM nexoro.usage_records WHERE task_id = %s AND category = 'task_execution'",
        [task.id],
    )
    assert usage == [
        (str(sandboxes[0][0]), "logical", task.agent_id, 1, None)
    ]  # same execution identity, no invented cost
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "completed"
    )
    # a retried task: two attempts, two sandboxes, each attempt's usage points at its own sandbox
    retry = stack.task(who, stack.agent(who), max_attempts=3)
    a1 = stack.claim(who, "r1")
    assert a1 is not None and a1.id == retry.id
    s1 = stack.sandbox.open(p, a1, "r1", 60)
    stack.usage.record_task_attempt(p, a1, "r1", {"sandbox_id": str(s1.id), "isolation": "logical"})
    s1._close("failed", "provider_unavailable")
    stack.tasks.fail(
        p, retry.id, attempt=1, worker="r1", error_code="provider_unavailable", error_message="m"
    )
    with stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.tasks SET available_at = now() - interval '1 minute' WHERE id = %s",
            [retry.id],
        )
    a2 = stack.claim(who, "r2")
    assert a2 is not None and a2.attempts == 2
    s2 = stack.sandbox.open(p, a2, "r2", 60)
    stack.usage.record_task_attempt(p, a2, "r2", {"sandbox_id": str(s2.id), "isolation": "logical"})
    s2._close("completed")
    joined = rows(
        stack.cluster,
        "SELECT u.provenance->>'attempt', s.attempt, s.status FROM nexoro.usage_records u JOIN nexoro.sandbox_executions s ON s.id::text = u.provenance->>'sandbox_id' WHERE u.task_id = %s ORDER BY s.attempt",
        [retry.id],
    )
    assert joined == [("1", 1, "failed"), ("2", 2, "completed")]


def test_unknown_costs_stay_unknown_estimates_are_append_only_and_currencies_never_mix(
    stack: Stack,
) -> None:
    who = stack.member()
    p = principal_of(who)
    for i, (amount, currency) in enumerate(
        (("1.10", "EUR"), ("2.20", "EUR"), ("100", "INR"), ("3", "USD"))
    ):
        stack.usage.record(
            p,
            UsageCreate(
                category=Category.EXTERNAL_API,
                provider="acme",
                quantity=Decimal(1),
                unit="request",
                source="it",
                idempotency_key=f"c{i}:{who.tenant}",
                cost_amount=Decimal(amount),
                currency=currency,
            ),
        )
    unknown = stack.usage.record(
        p,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal("1234567"),
            unit="unit",
            source="it",
            idempotency_key=f"u:{who.tenant}",
        ),
    )[0]
    assert unknown.cost_amount is None and unknown.currency is None and unknown.cost_basis is None
    summary = {
        (s.category, s.unit): s
        for s in stack.usage.summary(p, UsageFilter(category=Category.EXTERNAL_API), ())
    }
    requests = summary[(Category.EXTERNAL_API, "request")]
    assert requests.quantity == 4 and requests.unpriced_records == 0
    assert sorted((c.basis, c.currency, c.amount) for c in requests.costs) == [
        ("actual", "EUR", Decimal("3.30")),
        ("actual", "INR", Decimal("100")),
        ("actual", "USD", Decimal("3")),
    ]
    assert (
        summary[(Category.EXTERNAL_API, "unit")].unpriced_records == 1
        and summary[(Category.EXTERNAL_API, "unit")].costs == []
    )  # unknown, never zero
    v1 = PriceBook(
        version="v1",
        source="rate card 1",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.0000015"),
                currency="USD",
            ),
        ),
    )
    v2 = PriceBook(
        version="v2",
        source="rate card 2",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.0000012"),
                currency="EUR",
            ),
        ),
    )
    first = stack.usage.estimate(p, unknown.id, v1)
    assert first is not None and first.amount == Decimal("1.8518505") and first.currency == "USD"
    again = stack.usage.estimate(p, unknown.id, v1)
    assert again is not None and again.seq == first.seq  # the same version: the stored estimate
    second = stack.usage.estimate(p, unknown.id, v2)
    assert (
        second is not None
        and second.seq > first.seq
        and second.amount == Decimal("1.4814804")
        and second.currency == "EUR"
    )
    assert [e.pricing_version for e in stack.usage.estimates(p, unknown.id)] == [
        "v1",
        "v2",
    ]  # history kept
    latest = {
        (s.category, s.unit): s
        for s in stack.usage.summary(p, UsageFilter(category=Category.EXTERNAL_API), ())
    }[(Category.EXTERNAL_API, "unit")]
    assert [(c.basis, c.currency, c.amount) for c in latest.costs] == [
        ("estimated", "EUR", Decimal("1.4814804"))
    ] and latest.unpriced_records == 0
    charged = stack.usage.record(
        p,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal(1),
            unit="unit",
            source="it",
            idempotency_key=f"x:{who.tenant}",
            cost_amount=Decimal(5),
            currency="USD",
        ),
    )[0]
    assert (
        stack.usage.estimate(p, charged.id, v1) is None
    )  # a provider's charge is never replaced by an estimate
    for statement in (
        "UPDATE nexoro.usage_estimates SET amount = 0 WHERE usage_id = %s",
        "DELETE FROM nexoro.usage_estimates WHERE usage_id = %s",
    ):
        with pytest.raises(DbError) as denied:
            stack.sql(who, statement, (unknown.id,))
        assert denied.value.code == "42501"
    assert scalar(
        stack.cluster,
        "SELECT amount FROM nexoro.usage_estimates WHERE usage_id = %s ORDER BY seq LIMIT 1",
        [unknown.id],
    ) == Decimal("1.8518505000")  # the first estimate is untouched
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.usage_estimates WHERE usage_id = %s",
            [unknown.id],
        )
        == 2
    )
    expect_sqlstate(
        stack.cluster,
        "23514",
        "INSERT INTO nexoro.usage_records (id, tenant_id, category, quantity, unit, measurement, source, idempotency_key, created_by, cost_amount) VALUES (%s, %s, 'external_api', 1, 'request', 'actual', 'it', %s, %s, 1)",
        [uuid4(), who.tenant, f"bad{uuid4()}", who.user],
    )  # a cost without its currency


# ---------------------------------------------------------------------------- database failures


def test_a_database_outage_while_opening_the_sandbox_fails_closed_and_nothing_runs(
    stack: Stack,
) -> None:
    who = stack.member()
    task, runner = run_one_task(stack, who)
    with stack.inject("INSERT INTO nexoro.sandbox_executions"):
        report = runner.run_once(principal_of(who), "w1")
    assert (report.outcome, report.error_code) == ("retrying", "sandbox_unavailable")
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "retrying"
    )
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == 0
    )
    assert (
        scalar(
            stack.cluster, "SELECT count(*) FROM nexoro.usage_records WHERE task_id = %s", [task.id]
        )
        == 0
    )
    assert stack.backend.live() == 0 and stack.active.count() == 0


def test_a_database_outage_while_closing_the_sandbox_never_changes_the_task_and_the_reaper_repairs_the_audit(
    stack: Stack,
) -> None:
    who = stack.member()
    p = principal_of(who)
    task, runner = run_one_task(stack, who)
    with stack.inject("UPDATE nexoro.sandbox_executions SET status"):
        report = runner.run_once(p, "w1")
    assert (
        report.outcome == "completed"
        and scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "completed"
    )
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == "running"
    )  # the audit row could not be closed: honestly incomplete
    assert (
        stack.backend.live() == 0 and stack.active.count() == 0
    )  # but the environment and the context were released
    assert stack.sandbox.reap(p, datetime.now(UTC) + timedelta(days=1)) >= 1
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == "abandoned"
    )


def test_a_database_outage_while_recording_usage_never_changes_the_task(stack: Stack) -> None:
    who = stack.member()
    task, runner = run_one_task(stack, who)
    with stack.inject("INSERT INTO nexoro.usage_records"):
        report = runner.run_once(principal_of(who), "w1")
    assert report.outcome == "completed"
    assert (
        scalar(
            stack.cluster, "SELECT count(*) FROM nexoro.usage_records WHERE task_id = %s", [task.id]
        )
        == 0
    )
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.sandbox_executions WHERE task_id = %s",
            [task.id],
        )
        == "completed"
    )


def test_a_database_outage_during_task_completion_closes_the_sandbox_and_leaves_the_task_to_its_lease(
    stack: Stack,
) -> None:
    who = stack.member()
    p = principal_of(who)
    task, runner = run_one_task(stack, who)
    with (
        stack.inject("UPDATE nexoro.tasks SET status = 'completed'"),
        pytest.raises(InfrastructureUnavailableError),
    ):
        runner.run_once(p, "w1")
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "running"
    )  # not completed, not corrupted
    assert rows(
        stack.cluster,
        "SELECT status, outcome_code, cleanup FROM nexoro.sandbox_executions WHERE task_id = %s",
        [task.id],
    ) == [("failed", "internal_error", "done")]
    assert stack.backend.live() == 0 and stack.active.count() == 0
    with stack.cluster.admin() as conn:  # the lease lapses; the existing recovery path takes over
        conn.execute(
            "UPDATE nexoro.tasks SET claim_expires_at = now() - interval '1 minute' WHERE id = %s",
            [task.id],
        )
    assert stack.tasks_repo.expire_leases(p)
    assert (
        scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
        == "retrying"
    )


# ---------------------------------------------------------------------------- the production worker


def _worker_env(
    cluster: Cluster,
    targets: list[Member],
    allowed: list[Member],
    routes_tenant_targets: dict[str, dict[str, str]],
) -> dict[str, str]:
    """The environment a deployment would give the worker, for this disposable cluster."""
    import base64
    import json

    from tests.pg_support import KEY_ID, KEY_SECRET

    return {
        "NEXORO_DISPATCHER_KEY_ID": KEY_ID,
        "NEXORO_DISPATCHER_KEY": base64.urlsafe_b64encode(KEY_SECRET).decode(),
        "NEXORO_DISPATCH_TARGETS": ",".join(f"{m.tenant}:{m.user}" for m in targets),
        "NEXORO_MODEL_ROUTES": json.dumps(
            {
                tier: [{"provider": "scripted", "model": f"m-{tier}", "tier": tier}]
                for tier in ("nano", "worker", "boss")
            }
        ),
        "NEXORO_MODEL_ALLOWED": json.dumps(
            {str(m.tenant): ["nano", "worker", "boss"] for m in allowed}
        ),
        "NEXORO_PROVIDER_KEY_VARIABLES": json.dumps({"scripted": "IT_SCRIPTED_KEY"}),
        "IT_SCRIPTED_KEY": "it-key-value",
        "NEXORO_ESCALATION": json.dumps(
            {
                "targets": routes_tenant_targets,
                "tier_aliases": {"nano": "nano", "worker": "worker", "boss": "boss"},
            }
        ),
        "NEXORO_WORKER_POLL_SECONDS": "0.1",
    }


def _scripted(monkeypatch: pytest.MonkeyPatch, provider: Any) -> None:
    from app.llm.config import SUPPORTED_PROVIDERS

    monkeypatch.setitem(SUPPORTED_PROVIDERS, "scripted", lambda key: provider)


def test_the_production_worker_runs_nano_and_escalates_end_to_end_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.service import AgentService
    from app.execution.escalation import ESCALATION_TOOL
    from app.execution.runtime import build_runtime
    from app.llm.contracts import ModelResponse, ToolUse, Usage
    from app.llm.fake import ScriptedProvider
    from app.tasks.models import TaskCreate
    from app.worker import Worker, readiness

    a_svc, b_svc = (
        stack.member(role="member"),
        stack.member(role="member"),
    )  # the two tenants' service identities
    a_owner, b_owner = stack.member(a_svc.tenant), stack.member(b_svc.tenant)
    agents = AgentService(stack.agents)

    def mk(who: Member, name: str, tier: Any) -> UUID:
        body = AgentCreate(name=name, instructions=f"You are {name}.", tier=tier)
        return agents.create(principal_of(who), body).id

    def step(alias: str) -> list[dict[str, Any]]:
        return [{"title": "s", "input": {"model": {"model": alias, "prompt": "do the work"}}}]

    nano, worker_agent = mk(a_owner, "nano", "nano"), mk(a_owner, "worker", "worker")
    b_nano = mk(b_owner, "nano-b", "nano")
    parent = stack.tasks.create(
        principal_of(a_owner), TaskCreate(title="contract", agent_id=nano, steps=step("nano"))
    )
    b_task = stack.tasks.create(
        principal_of(b_owner), TaskCreate(title="b", agent_id=b_nano, steps=step("nano"))
    )
    ask = ToolUse(
        id="e1", name=ESCALATION_TOOL, input={"reason": "needs depth", "objective": "analyse it"}
    )
    provider = ScriptedProvider(
        ModelResponse(
            text="",
            tool_uses=(ask,),
            stop_reason="tool_use",
            usage=Usage(input_tokens=11, output_tokens=7),
            model="m-nano",
        ),
        ModelResponse(
            text="analysis",
            stop_reason="end_turn",
            usage=Usage(input_tokens=30, output_tokens=12),
            model="m-worker",
        ),
    )
    _scripted(monkeypatch, provider)
    # tenant B is served (listed) but has NO model allowance: its task must fail at the gateway
    env = _worker_env(
        stack.cluster, [a_svc, b_svc], [a_svc], {str(a_svc.tenant): {"worker": str(worker_agent)}}
    )
    runtime = build_runtime(env, stack.cluster.app_engine(), worker="it-worker-1")
    try:
        assert readiness(runtime.checks) == {
            "database": True,
            "lease_timing": True,
            "dispatch_identity": True,  # every served tenant resolves to a usable service identity
            "model_keys": True,
        }
        assert Worker(runtime.dispatcher, 0.1).run_once() is True
        c = stack.cluster
        assert (
            scalar(c, "SELECT status FROM nexoro.tasks WHERE id = %s", [parent.id]) == "completed"
        )
        [(child_id, child_agent, depth, origin, delegated_by)] = rows(
            c,
            "SELECT id, agent_id, depth, origin, delegated_by_agent_id FROM nexoro.tasks WHERE parent_task_id = %s",
            [parent.id],
        )
        assert (child_agent, depth, origin, delegated_by) == (worker_agent, 1, "delegation", nano)
        assert (
            scalar(c, "SELECT status FROM nexoro.tasks WHERE id = %s", [child_id]) == "completed"
        )  # same pass: the child ran too
        assert rows(
            c,
            "SELECT agent_version, tier FROM nexoro.tasks t JOIN nexoro.agent_versions v ON (v.agent_id, v.version, v.tenant_id) = (t.agent_id, t.agent_version, t.tenant_id) WHERE t.id = %s",
            [child_id],
        ) == [(1, "worker")]
        usage = rows(
            c,
            "SELECT task_id, category, provider, quantity::int FROM nexoro.usage_records WHERE category LIKE 'model_%%' AND task_id = ANY(%s) ORDER BY task_id, category",
            [[parent.id, child_id]],
        )
        assert sorted((str(t) == str(parent.id), cat, prov, q) for t, cat, prov, q in usage) == [
            (False, "model_input_tokens", "scripted", 30),
            (False, "model_output_tokens", "scripted", 12),
            (True, "model_input_tokens", "scripted", 11),
            (True, "model_output_tokens", "scripted", 7),
        ]
        assert (
            scalar(
                c,
                "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = ANY(%s) AND status = 'completed'",
                [[parent.id, child_id]],
            )
            == 2
        )
        out = rows(
            c,
            "SELECT output->'escalation'->>'child_task_id' FROM nexoro.task_steps WHERE task_id = %s",
            [parent.id],
        )
        assert out == [(str(child_id),)]
        # tenant B: never reached a provider, failed with the fixed gateway code; tenant isolation held
        assert rows(
            c, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [b_task.id]
        ) == [("failed", "model_not_allowed")]
        assert len(provider.requests) == 2 and {r.tenant_id for r in provider.requests} == {
            a_svc.tenant
        }
        assert (
            Worker(runtime.dispatcher, 0.1).run_once() is False
        )  # nothing left: no duplicate child, no re-run
        assert (
            scalar(c, "SELECT count(*) FROM nexoro.tasks WHERE parent_task_id = %s", [parent.id])
            == 1
        )
    finally:
        runtime.close()


def test_two_production_workers_never_run_the_same_task_twice_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.service import AgentService
    from app.execution.runtime import build_runtime
    from app.llm.contracts import ModelResponse, Usage
    from app.llm.fake import ScriptedProvider
    from app.tasks.models import TaskCreate
    from app.worker import Worker

    svc, owner = stack.member(role="member"), None
    owner = stack.member(svc.tenant)
    agent = (
        AgentService(stack.agents)
        .create(
            principal_of(owner), AgentCreate(name="n", instructions="You are Nano.", tier="nano")
        )
        .id
    )
    ids = [
        stack.tasks.create(
            principal_of(owner),
            TaskCreate(
                title=f"t{i}",
                agent_id=agent,
                steps=[{"title": "s", "input": {"model": {"model": "nano", "prompt": "go"}}}],
            ),
        ).id
        for i in range(6)
    ]
    reply = ModelResponse(
        text="ok", stop_reason="end_turn", usage=Usage(input_tokens=3, output_tokens=2), model="m"
    )
    provider = ScriptedProvider(*[reply] * 6)
    _scripted(monkeypatch, provider)
    env = _worker_env(stack.cluster, [svc], [svc], {})
    env.pop("NEXORO_ESCALATION")
    runtimes = [build_runtime(env, stack.cluster.app_engine(), worker=f"it-w{i}") for i in range(2)]
    try:

        def drain(i: int) -> None:
            worker = Worker(runtimes[i].dispatcher, 0.05)
            for _ in range(10):
                if not worker.run_once():
                    break

        out = threads(2, drain)
        assert all(r is None for r in out), out
    finally:
        for r in runtimes:
            r.close()
    c = stack.cluster
    assert (
        rows(c, "SELECT status, attempts FROM nexoro.tasks WHERE id = ANY(%s)", [ids])
        == [("completed", 1)] * 6
    )
    assert (
        scalar(c, "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = ANY(%s)", [ids])
        == 6
    )  # one attempt each
    assert len(provider.requests) == 6  # each task asked the model exactly once
    names = rows(
        c, "SELECT DISTINCT worker FROM nexoro.sandbox_executions WHERE task_id = ANY(%s)", [ids]
    )
    assert {r[0] for r in names} <= {"it-w0", "it-w1"}


def test_the_worker_check_command_reads_real_readiness(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.execution.runtime import build_runtime
    from app.llm.fake import ScriptedProvider
    from app.worker import main

    _scripted(monkeypatch, ScriptedProvider())
    svc = stack.member(role="member")
    env = _worker_env(stack.cluster, [svc], [svc], {})
    env.pop("NEXORO_ESCALATION")
    runtime = build_runtime(env, stack.cluster.app_engine())
    assert main(["--check"], runtime) == 0
    env["IT_SCRIPTED_KEY"] = ""
    assert (
        main(["--check"], build_runtime(env, stack.cluster.app_engine())) == 1
    )  # a missing provider key


# ---------------------------------------------------------------------------- the production API


def test_the_production_api_serves_authenticated_tenant_requests_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import base64
    import time

    from fastapi.testclient import TestClient

    import app.production_app as production
    from app.core.security.signature import build_token_verifier as real_verifier
    from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks, sign
    from tests.pg_support import KEY_ID, KEY_SECRET

    password = "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8"
    owner_a, viewer_a, owner_b = stack.member(role="owner"), None, stack.member(role="owner")
    viewer_a = stack.member(owner_a.tenant, "viewer")
    key = ec_key("production-api")
    source = ScriptedSource(jwks(jwk_ec(key, "k1")))
    monkeypatch.setattr(
        production, "build_token_verifier", lambda settings: real_verifier(settings, source=source)
    )
    monkeypatch.setattr(production, "create_app_engine", lambda *a, **k: stack.cluster.app_engine())
    for name, value in (
        ("ENVIRONMENT", "staging"),
        ("SUPABASE_URL", "https://abcdefgh.supabase.co"),
        ("AUTH_JWT_ALGORITHMS", "ES256"),
    ):
        monkeypatch.setenv(name, value)
    env = {
        "ENVIRONMENT": "staging",
        "SUPABASE_PROJECT_REF": "abcdefgh",
        "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
        "NEXORO_APP_DB_PASSWORD": password,
        "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
        "NEXORO_PRINCIPAL_KEY": base64.urlsafe_b64encode(KEY_SECRET).decode(),
    }
    caplog.set_level(logging.DEBUG)
    client = TestClient(production.create_production_app(env))

    def token(who: Member, audience: str = "authenticated") -> dict[str, str]:
        now = int(time.time())
        claims = {
            "iss": "https://abcdefgh.supabase.co/auth/v1",
            "aud": audience,
            "sub": str(who.user),
            "aal": "aal2",
            "iat": now - 60,
            "exp": now + 3600,
        }
        return {"Authorization": "Bearer " + sign(claims, key, "ES256", "k1")}

    def tenant(m: Member) -> str:
        return f"/api/v1/client/tenants/{m.tenant}"

    assert client.get("/health").status_code == 200
    ready = client.get("/ready")
    assert (ready.status_code, ready.json()) == (
        200,
        {"status": "ready", "checks": {"database": True, "auth": True}},
    )
    # authentication
    assert client.get(tenant(owner_a) + "/me").status_code == 401
    assert (
        client.get(tenant(owner_a) + "/me", headers=token(owner_a, "wrong-audience")).status_code
        == 401
    )
    me = client.get(tenant(owner_a) + "/me", headers=token(owner_a))
    assert (me.status_code, me.json()["role"], me.json()["user_id"]) == (
        200,
        "owner",
        str(owner_a.user),
    )
    # tenant isolation: a member of A is nobody in B
    assert client.get(tenant(owner_b) + "/me", headers=token(owner_a)).status_code in (403, 404)
    # real repositories behind the real routes, tier included
    created = client.post(
        tenant(owner_a) + "/agents",
        headers=token(owner_a),
        json={"name": "Nano", "instructions": "Be brief.", "tier": "nano"},
    )
    assert created.status_code == 201
    agent_id = created.json()["id"]
    assert (
        scalar(
            stack.cluster,
            "SELECT tier FROM nexoro.agent_versions WHERE agent_id = %s AND version = 1",
            [agent_id],
        )
        == "nano"
    )
    assert [
        a["id"] for a in client.get(tenant(owner_a) + "/agents", headers=token(owner_a)).json()
    ] == [agent_id]
    assert client.get(tenant(owner_b) + "/agents", headers=token(owner_b)).json() == []
    assert (
        client.get(f"{tenant(owner_b)}/agents/{agent_id}", headers=token(owner_b)).status_code
        == 404
    )
    # authorization: a viewer reads but cannot create
    assert client.get(tenant(owner_a) + "/agents", headers=token(viewer_a)).status_code == 200
    assert (
        client.post(
            tenant(owner_a) + "/agents",
            headers=token(viewer_a),
            json={"name": "x", "instructions": "y"},
        ).status_code
        == 403
    )
    assert password not in caplog.text and "Bearer" not in caplog.text


def test_the_production_api_reports_not_ready_when_the_database_goes_away(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    import app.production_app as production

    engine = stack.cluster.app_engine()
    for name, value in (
        ("ENVIRONMENT", "staging"),
        ("SUPABASE_URL", "https://abcdefgh.supabase.co"),
        ("AUTH_JWT_ALGORITHMS", "ES256"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(production, "create_app_engine", lambda *a, **k: engine)
    import base64

    from app.core.security.signature import build_token_verifier as real_verifier
    from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks
    from tests.pg_support import KEY_ID, KEY_SECRET

    keys = ScriptedSource(
        jwks(jwk_ec(ec_key("ready"), "k1"))
    )  # readiness probes the issuer's key set
    monkeypatch.setattr(
        production, "build_token_verifier", lambda settings: real_verifier(settings, source=keys)
    )
    env = {
        "ENVIRONMENT": "staging",
        "SUPABASE_PROJECT_REF": "abcdefgh",
        "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
        "NEXORO_APP_DB_PASSWORD": "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8",
        "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
        "NEXORO_PRINCIPAL_KEY": base64.urlsafe_b64encode(KEY_SECRET).decode(),
    }
    client = TestClient(production.create_production_app(env))
    assert client.get("/ready").status_code == 200

    def outage(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if statement.lstrip().startswith("SELECT 1"):
            raise OperationalError(
                statement, parameters, psycopg.OperationalError("injected outage")
            )

    event.listen(engine, "before_cursor_execute", outage)  # the API's own engine starts failing
    try:
        down = client.get("/ready")
        assert (down.status_code, down.json()["checks"]["database"]) == (503, False)
        assert "injected" not in down.text and "Operational" not in down.text
        assert client.get("/health").status_code == 200  # still alive
    finally:
        event.remove(engine, "before_cursor_execute", outage)
    assert client.get("/ready").status_code == 200  # and ready again when it recovers


def test_coordinator_column_defaults_existing_agents_to_false_and_guards_its_rollback(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "bg1_0001")
    tenant, agent = add_member(cluster).tenant, uuid4()
    with cluster.admin() as conn:  # an agent that exists BEFORE the coordinator column
        conn.execute(
            "INSERT INTO nexoro.agents (id, tenant_id, name, instructions, enabled) VALUES (%s, %s, 'a', 'x', true)",
            [agent, tenant],
        )
    cluster.migrate("bg1_0001", HEAD)
    assert scalar(cluster, "SELECT coordinator FROM nexoro.agents WHERE id = %s", [agent]) is False
    for privilege in ("INSERT", "UPDATE"):
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.agents', 'coordinator', %s)",
                [privilege],
            )
            is True
        )
    for column in ("id", "tenant_id"):  # the identity columns stay immutable
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.agents', %s, 'UPDATE')",
                [column],
            )
            is False
        )
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET coordinator = true WHERE id = %s", [agent])
    with pytest.raises(psycopg.Error) as refused:  # dropping the column would demote the Lead
        cluster.run_statements(rollback_statements(HEAD, "bg1_0001"))
    assert "co1 downgrade refused" in str(refused.value)
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET coordinator = false WHERE id = %s", [agent])
    cluster.run_statements(rollback_statements(HEAD, "bg1_0001"))
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'agents' AND column_name = 'coordinator'",
        )
        == 0
    )


def test_the_coordinator_flag_persists_through_the_repository_and_only_the_owner_sets_it(
    stack: Stack,
) -> None:
    from app.agents.models import AgentUpdate
    from app.agents.service import AgentService
    from app.core.security.contracts import PermissionDeniedError

    owner, other = stack.member(), stack.member()
    service = AgentService(stack.agents)
    lead = service.create(
        principal_of(owner), AgentCreate(name="lead", instructions="x", coordinator=True)
    )
    assert lead.coordinator is True
    assert service.get(principal_of(owner), lead.id).coordinator is True  # read back from Postgres
    plain = stack.agent(owner)
    assert service.get(principal_of(owner), plain).coordinator is False  # the default
    promoted = service.update(principal_of(owner), plain, AgentUpdate(coordinator=True))
    assert promoted.coordinator is True
    # a member of the SAME tenant is refused; a user of ANOTHER tenant never sees the agent at all
    member_here = stack.member(owner.tenant, role="member")
    with pytest.raises(PermissionDeniedError):
        service.update(principal_of(member_here), plain, AgentUpdate(coordinator=False))
    assert service.get(principal_of(owner), plain).coordinator is True
    assert stack.agents.update(principal_of(other), plain, AgentUpdate(coordinator=False)) is None
    assert service.get(principal_of(owner), plain).coordinator is True


def test_the_task_repository_clock_is_the_database_clock_and_is_timezone_aware(
    stack: Stack,
) -> None:
    p = principal_of(stack.member())
    before = datetime.now(UTC)
    found = stack.tasks_repo.now(p)
    after = datetime.now(UTC)
    assert found.tzinfo is not None  # a naive value could not be compared with the stored deadlines
    # the disposable cluster runs on this host, so its clock must sit within seconds of ours
    assert before - timedelta(seconds=30) <= found <= after + timedelta(seconds=30)
    assert stack.tasks.now(p) >= found  # the service delegates to the same repository clock


def test_the_m2_search_path_pin_is_transaction_local_on_a_reused_connection(
    pg_cluster: Cluster,
) -> None:
    from app.db.migrate import apply_statements, rollback_statements

    for plan in (apply_statements(), rollback_statements()):
        pin = plan[0].sql
        assert pin == "SET LOCAL search_path = pg_catalog, pg_temp"
        with pg_cluster.admin() as conn:  # one connection, as a pool would reuse it

            def path() -> str:
                return str(conn.execute("SHOW search_path").fetchone()[0])  # type: ignore[index]

            before = path()
            conn.execute(pin.encode())
            assert path() == "pg_catalog, pg_temp"  # in force inside the transaction
            conn.commit()
            assert path() == before  # gone after COMMIT: the next transaction is not pinned
            conn.execute(pin.encode())
            conn.rollback()
            assert path() == before  # and after ROLLBACK


def test_task_history_pages_and_searches_past_internal_rows_per_tenant(stack: Stack) -> None:
    """S6-T08: 130 customer requests and 120 internal rows on real PostgreSQL under forced RLS."""
    a, b = stack.member(), stack.member()
    agent = stack.agent(a)
    owner = principal_of(a)

    def add(title: str, key: str | None) -> Task:
        task = stack.task(a, agent)
        with stack.cluster.admin() as conn:  # the application role may not rewrite a title
            conn.execute(
                "UPDATE nexoro.tasks SET title = %s, idempotency_key = %s WHERE id = %s",
                (title, key, task.id),
            )
        return task

    oldest = add("Oldest NEEDLE_100% request", None)
    made = [oldest.id] + [add(f"request {n}", None).id for n in range(1, 130)]
    for n in range(120):
        add("internal NEEDLE_100% row", f"synth:{n}")
    mine = stack.task(b, stack.agent(b))

    def page(who: Any = owner, **more: Any) -> list[Task]:
        given = {"customer_only": True, "limit": 50, **more}
        return stack.tasks.list_tasks(who, **given)

    seen: list[Any] = []
    before = None
    while rows := page(before=before):
        seen += [t.id for t in rows]
        before = rows[-1].id
    assert seen == made[::-1]  # every request once, newest first, no internal row
    assert [t.id for t in page(search="needle_100%")] == [oldest.id]
    assert page(search="needle%") == []  # the text is literal, not a pattern
    assert page(statuses=[TaskStatus.COMPLETED]) == []
    assert len(page(statuses=[TaskStatus.QUEUED, TaskStatus.COMPLETED])) == 50
    other = principal_of(b)
    assert [t.id for t in page(other)] == [mine.id]
    assert page(other, search="NEEDLE") == []
    assert page(other, before=made[-1]) == []  # another tenant's id as a cursor gives nothing
    assert page(before=uuid4()) == []

    # a chat request: shortened title, the full words only in its step's prompt
    words = "Plan the launch. " * 40 + "and book the LATE-WORD venue"
    chat = stack.tasks.create(
        owner,
        TaskCreate(
            title="Reply: Plan the launch.",
            idempotency_key=f"turn:{uuid4()}",
            steps=[StepCreate(title="reply", input={"model": {"model": "m", "prompt": words}})],
        ),
    )
    assert [t.id for t in page(search="late-word VENUE")] == [chat.id]
    assert page(search="late-word", statuses=[TaskStatus.COMPLETED]) == []
    assert page(search="late-word", before=chat.id) == []
    assert page(other, search="late-word") == []
