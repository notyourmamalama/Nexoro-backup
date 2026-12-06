# ruff: noqa: E501, S608
"""Agent versioning hardening (offline): atomic agent creation, the av2_0001 backfill and one
execution identity per task. The backfill rules are run against SQLite as an EMULATION of the two
INSERT statements (same text, a tiny schema): evidence for the case logic, not for PostgreSQL."""

import sqlite3
import threading
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app import entitlements as ent
from app.agents import backfill_sql as bf
from app.agents import postgres as pg
from app.agents.models import AgentCreate, AgentVersionCreate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.tasks.models import StepCreate, TaskCreate, TaskStatus
from tests import test_memory_postgres as mp
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig
from tests.test_tasks import OWNER, OWNER_B, Env

# ---------------------------------------------------------------------------- atomic creation


@pytest.fixture
def db() -> mp.FakeDatabase:
    return mp.FakeDatabase()


@pytest.fixture
def repo(db: mp.FakeDatabase) -> pg.PostgresAgentRepository:
    signer = TenantContextSigner(ContextKey("k-1", mp.SECRET), lambda: mp.NOW)
    return pg.PostgresAgentRepository(db, signer)  # type: ignore[arg-type]


def agent_row(tenant: Any = mp.TENANT) -> tuple[Any, ...]:
    return (
        uuid4(),
        tenant,
        "A",
        "",
        "Be brief.",
        True,
        mp.STAMP,
        mp.STAMP,
        False,
        "",
        "active",
        None,
        False,  # staff_stopped
    )


NEW = AgentCreate(name="A", instructions="Be brief.")


def test_the_agent_its_version_1_and_its_publication_are_one_transaction(
    repo: pg.PostgresAgentRepository, db: mp.FakeDatabase
) -> None:
    db.script[pg._INSERT] = [agent_row()]
    repo.create(mp.principal(), NEW)
    statements = db.statements()
    assert [s for s, _ in statements] == [
        ent._READ,  # the entitlement read (max_agents) runs first, in the same transaction
        pg._INSERT,
        pg._INSERT_FIRST_VERSION,
        pg._INSERT_PUBLICATION,
    ]
    assert db.begun == 1 and db.committed == 1  # one transaction, committed once
    agent_id, tenant = statements[1][1][:2]
    assert tenant == mp.TENANT and statements[2][1] == (
        agent_id,
        mp.TENANT,
        "Be brief.",
        mp.USER,
        "worker",
    )
    assert statements[3][1] == (
        mp.TENANT,
        agent_id,
        1,
        mp.USER,
    )  # the same agent, version 1, by the caller
    assert "UPDATE" not in pg._INSERT_FIRST_VERSION and " 1, " in pg._INSERT_FIRST_VERSION


@pytest.mark.parametrize("failing", ["_INSERT", "_INSERT_FIRST_VERSION", "_INSERT_PUBLICATION"])
def test_a_failure_in_any_of_the_three_rolls_all_of_them_back(
    repo: pg.PostgresAgentRepository, db: mp.FakeDatabase, failing: str
) -> None:
    db.script[pg._INSERT] = [agent_row()]
    db.script[getattr(pg, failing)] = mp.error(OperationalError, "08006")
    with pytest.raises(Exception, match="service unavailable"):
        repo.create(mp.principal(), NEW)
    assert db.begun == 1 and db.committed == 0  # the exception leaves the transaction uncommitted
    done = [s for s, _ in db.statements()]
    assert done[-1] == getattr(pg, failing)  # nothing runs after the failure
    if failing != "_INSERT_PUBLICATION":
        assert pg._INSERT_PUBLICATION not in done


def test_a_contradictory_agent_row_is_never_returned_as_success(
    repo: pg.PostgresAgentRepository, db: mp.FakeDatabase
) -> None:
    db.script[pg._INSERT] = [agent_row(mp.OTHER_TENANT)]  # RLS never does this
    with pytest.raises(Exception, match="service unavailable"):
        repo.create(mp.principal(), NEW)
    assert db.committed == 0


def test_in_memory_creation_gives_every_agent_exactly_one_published_version_1_even_concurrently() -> (
    None
):
    repo = InMemoryAgentRepository()
    made: list[Any] = []
    barrier = threading.Barrier(16)

    def go() -> None:
        barrier.wait()
        made.append(AgentService(repo).create(OWNER, AgentCreate(name="a", instructions="x")))

    threads = [threading.Thread(target=go) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({a.id for a in made}) == 16
    for agent in made:
        versions = repo.list_versions(OWNER, agent.id)
        current = repo.current_version(OWNER, agent.id)
        assert [v.version for v in versions] == [1] and current is not None and current.version == 1
        assert repo._published[(TENANT_A, agent.id)] == [1]  # one publication, never a duplicate


def test_creation_is_tenant_scoped_and_later_versions_continue_from_2() -> None:
    repo = InMemoryAgentRepository()
    service = AgentService(repo)
    a = service.create(OWNER, AgentCreate(name="a", instructions="one"))
    assert (
        repo.get_version(OWNER_B, a.id, 1) is None and repo.current_version(OWNER_B, a.id) is None
    )
    assert service.create_version(OWNER, a.id, AgentVersionCreate(instructions="two")).version == 2
    assert (
        service.current_version(OWNER, a.id).version == 1
    )  # version 2 stays a draft until published


# ---------------------------------------------------------------------------- backfill


NIL = bf.BACKFILL_ACTOR


def emulate(statement: str) -> str:
    return statement.replace("pg_catalog.", "")


@pytest.fixture
def lite() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.create_function("btrim", 1, lambda s: s.strip(" "))
    c.execute("ATTACH ':memory:' AS nexoro")
    c.executescript(
        """
        CREATE TABLE nexoro.agents (id TEXT PRIMARY KEY, tenant_id TEXT, instructions TEXT, enabled INTEGER);
        CREATE TABLE nexoro.agent_versions (agent_id TEXT, tenant_id TEXT, version INTEGER, instructions TEXT,
            created_by TEXT, PRIMARY KEY (agent_id, version));
        CREATE TABLE nexoro.agent_publications (seq INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT,
            agent_id TEXT, version INTEGER, published_by TEXT);
        """
    )
    return c


def seed(c: sqlite3.Connection) -> dict[str, str]:
    ids = {
        name: str(uuid4())
        for name in ("active", "disabled", "published", "drafts", "blank", "other")
    }
    t1, t2 = str(TENANT_A), str(TENANT_B)
    for name, tenant, text, enabled in (
        ("active", t1, "Handle support.", 1),
        ("disabled", t1, "Old billing agent.", 0),
        ("published", t1, "Legacy text that must not win.", 1),
        ("drafts", t1, "Draft-only agent.", 1),
        ("blank", t1, "   ", 1),
        ("other", t2, "Tenant B agent.", 1),
    ):
        c.execute(
            "INSERT INTO nexoro.agents VALUES (?, ?, ?, ?)", (ids[name], tenant, text, enabled)
        )
    # published history: v1 published, v2 a draft, v3 published again
    for v, text in ((1, "Live one."), (2, "Draft two."), (3, "Live three.")):
        c.execute(
            "INSERT INTO nexoro.agent_versions VALUES (?, ?, ?, ?, ?)",
            (ids["published"], t1, v, text, "user"),
        )
    for v in (1, 3):
        c.execute(
            "INSERT INTO nexoro.agent_publications (tenant_id, agent_id, version, published_by) VALUES (?, ?, ?, 'user')",
            (t1, ids["published"], v),
        )
    # drafts only: versions, no publication
    c.execute(
        "INSERT INTO nexoro.agent_versions VALUES (?, ?, 1, 'Draft v1', 'user')",
        (ids["drafts"], t1),
    )
    c.execute(
        "INSERT INTO nexoro.agent_versions VALUES (?, ?, 2, 'Draft v2', 'user')",
        (ids["drafts"], t1),
    )
    return ids


def run_backfill(c: sqlite3.Connection) -> None:
    c.execute(emulate(bf._BACKFILL_VERSIONS))
    c.execute(emulate(bf._BACKFILL_PUBLICATIONS))


def snapshot(c: sqlite3.Connection) -> tuple[Any, ...]:
    return tuple(
        tuple(c.execute(f"SELECT * FROM nexoro.{t} ORDER BY 1, 2, 3").fetchall())
        for t in ("agents", "agent_versions", "agent_publications")
    )


def versions_of(c: sqlite3.Connection, agent: str) -> list[tuple[Any, ...]]:
    return c.execute(
        "SELECT version, instructions, created_by FROM nexoro.agent_versions WHERE agent_id = ? ORDER BY version",
        (agent,),
    ).fetchall()


def published_of(c: sqlite3.Connection, agent: str) -> list[int]:
    return [
        r[0]
        for r in c.execute(
            "SELECT version FROM nexoro.agent_publications WHERE agent_id = ? ORDER BY seq",
            (agent,),
        )
    ]


def test_active_and_disabled_agents_get_a_published_version_1_from_their_own_instructions(
    lite: sqlite3.Connection,
) -> None:
    ids = seed(lite)
    run_backfill(lite)
    for name, text in (
        ("active", "Handle support."),
        ("disabled", "Old billing agent."),
        ("other", "Tenant B agent."),
    ):
        assert versions_of(lite, ids[name]) == [
            (1, text, NIL)
        ]  # verbatim, attributed to the backfill
        assert published_of(lite, ids[name]) == [1]
    enabled = dict(lite.execute("SELECT id, enabled FROM nexoro.agents").fetchall())
    assert (
        enabled[ids["disabled"]] == 0 and enabled[ids["active"]] == 1
    )  # a disabled agent stays disabled
    tenants = dict(
        lite.execute("SELECT agent_id, tenant_id FROM nexoro.agent_publications").fetchall()
    )
    assert tenants[ids["other"]] == str(TENANT_B)  # each row stays in its own tenant


def test_existing_history_drafts_and_blank_agents_are_left_exactly_as_they_were(
    lite: sqlite3.Connection,
) -> None:
    ids = seed(lite)
    before = {
        n: (versions_of(lite, ids[n]), published_of(lite, ids[n]))
        for n in ("published", "drafts", "blank")
    }
    run_backfill(lite)
    after = {
        n: (versions_of(lite, ids[n]), published_of(lite, ids[n]))
        for n in ("published", "drafts", "blank")
    }
    assert before == after
    assert after["published"][1] == [1, 3] and [v[1] for v in after["published"][0]] == [
        "Live one.",
        "Draft two.",
        "Live three.",
    ]
    assert after["drafts"][1] == []  # a draft is never published on someone's behalf
    assert after["blank"] == ([], [])  # nothing invented, nothing published
    assert lite.execute(
        "SELECT instructions FROM nexoro.agents WHERE id = ?", (ids["published"],)
    ).fetchone() == ("Legacy text that must not win.",)  # the draft column is untouched


def test_the_backfill_is_idempotent(lite: sqlite3.Connection) -> None:
    seed(lite)
    run_backfill(lite)
    once = snapshot(lite)
    run_backfill(lite)
    run_backfill(lite)
    assert snapshot(lite) == once
    # the unresolved ones remain identifiable: agents without any version
    unresolved = lite.execute(
        "SELECT count(*) FROM nexoro.agents a WHERE NOT EXISTS (SELECT 1 FROM nexoro.agent_versions v WHERE v.agent_id = a.id)"
    ).fetchone()
    assert unresolved == (1,)


def test_the_backfill_only_ever_inserts_and_the_checks_report_counts_not_tenant_data() -> None:
    texts = [s.sql for s in bf.upgrade_statements()]
    joined = "\n".join(texts)
    for forbidden in ("UPDATE ", "DELETE ", "TRUNCATE", "DROP ", "enabled"):
        assert forbidden not in joined, (
            forbidden
        )  # no change to agents, no removal, no status change
    assert (
        joined.count("NO FORCE ROW LEVEL SECURITY")
        == 3
        == joined.count("ALTER TABLE nexoro.agents FORCE")
        + joined.count("ALTER TABLE nexoro.agent_versions FORCE")
        + joined.count("ALTER TABLE nexoro.agent_publications FORCE")
    )
    verify = next(s for s in texts if "av2 invariant" in s)
    notice = verify.split("RAISE NOTICE")[1]
    assert (
        "backfilled=" in notice
        and "drafts_unpublished=" in notice
        and "blank_unresolved=" in notice
    )
    assert "tenant_id" not in notice and "instructions" not in notice and "id::text" not in notice
    assert (
        "RAISE EXCEPTION 'av2 invariant" in verify
    )  # usable agents left without a version fail the migration
    assert (
        "ON CONFLICT DO NOTHING" in bf._BACKFILL_VERSIONS and "NOT EXISTS" in bf._BACKFILL_VERSIONS
    )
    assert (
        "btrim(a.instructions) <> ''" in bf._BACKFILL_VERSIONS
    )  # blank text is never turned into a version
    assert (
        f"created_by = '{NIL}'" in bf._BACKFILL_PUBLICATIONS
    )  # only what this backfill wrote is published


def test_av2_is_a_follow_up_after_av1_and_never_changes_the_applied_schema() -> None:
    from app.agents import version_sql as av1

    assert bf.DOWN_REVISION == av1.REVISION and bf.REVISION == "av2_0001"
    joined = "\n".join(s.sql for s in bf.upgrade_statements())
    assert (
        "CREATE " not in joined
        and "ALTER TABLE nexoro.agents ADD" not in joined
        and "GRANT" not in joined
    )


# ---------------------------------------------------------------------------- one execution identity


@pytest.mark.parametrize("field", ["agent_id", "agent_version", "agent_version_id"])
def test_a_step_cannot_name_an_agent_or_version_and_the_error_says_to_delegate(field: str) -> None:
    for model in (StepCreate, TaskCreate):
        body: dict[str, Any] = {"title": "s", field: str(uuid4()) if field == "agent_id" else 2}
        with pytest.raises(ValidationError, match="delegate a child task"):
            model.model_validate(body if model is StepCreate else {"title": "t", "steps": [body]})
    assert "agent_id" not in StepCreate.model_fields  # no field to be silently ignored


def test_the_api_refuses_step_level_agent_references_with_a_clear_422() -> None:
    env = Env()
    env.w.app.state.agent_repository = env.agents
    agent = env.agent()
    for bad in ({"agent_id": str(agent)}, {"agent_version": 1}, {"agent_version_id": str(uuid4())}):
        response = env.send(
            "POST",
            TENANT_A,
            "/tasks",
            "owner_a",
            {"title": "t", "agent_id": str(agent), "steps": [{"title": "s", **bad}]},
        )
        assert response.status_code == 422 and "delegate a child task" in response.text, bad
    assert env.svc.list_tasks(OWNER) == []  # nothing was created
    fine = env.send(
        "POST",
        TENANT_A,
        "/tasks",
        "owner_a",
        {"title": "t", "agent_id": str(agent), "steps": [{"title": "s"}]},
    )
    assert fine.status_code == 201


def test_steps_run_under_the_task_pinned_version_even_if_a_new_one_goes_live_mid_run() -> None:
    HOOKS.clear()
    rig = Rig()
    service = AgentService(rig.env.agents)
    from tests.test_connectors import OWNER as RIG_OWNER

    task = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    HOOKS.append(
        lambda: service.create_version(
            RIG_OWNER, rig.agent, AgentVersionCreate(instructions="mid-run", publish=True)
        )
    )
    report = rig.run()
    assert report.outcome == "completed" and report.steps_run == 2 and report.task_id == task.id
    assert report.context is not None and report.context.agent is not None
    assert report.context.agent.version == 1  # the run's identity was fixed when it started
    assert {e.agent_id for e in rig.env.repo._executions} == {
        rig.agent
    }  # every call used the task's agent
    assert rig.tasks.get(RIG_OWNER, task.id).agent_version == 1


def test_a_stored_step_that_names_another_agent_fails_the_task_instead_of_being_ignored() -> None:
    HOOKS.clear()
    rig = Rig()
    from tests.test_connectors import OWNER as RIG_OWNER

    other = rig.env.agent()
    task = rig.task(TWO_STEPS(rig))
    key = (TENANT_A, task.id)
    steps = rig.env.task_repo._steps[key]
    steps[0] = steps[0].model_copy(
        update={"agent_id": other}
    )  # legacy data: not creatable any more
    report = rig.run()
    assert (report.outcome, report.error_code) == ("failed", "step_agent_unsupported")
    assert rig.tasks.get(RIG_OWNER, task.id).status is TaskStatus.FAILED
    assert rig.env.repo._executions == []  # nothing ran as another agent


def test_a_step_naming_the_tasks_own_agent_is_the_same_identity_and_runs() -> None:
    HOOKS.clear()
    rig = Rig()
    task = rig.task(TWO_STEPS(rig))
    steps = rig.env.task_repo._steps[(TENANT_A, task.id)]
    steps[0] = steps[0].model_copy(update={"agent_id": rig.agent})
    assert rig.run().outcome == "completed"


def test_retries_and_delegated_children_keep_their_own_independent_pins() -> None:
    env = Env()
    service = AgentService(env.agents)
    a, b = env.agent(), env.agent()
    parent = env.task(agent_id=a, max_attempts=3, steps=[{"title": "s"}])
    claimed = env.svc.claim(OWNER, "w1")
    assert claimed is not None and claimed.agent_version == 1
    service.create_version(OWNER, b, AgentVersionCreate(instructions="b2", publish=True))
    from tests.test_tasks import delegate

    child = delegate(env, claimed, b)
    service.create_version(OWNER, a, AgentVersionCreate(instructions="a2", publish=True))
    service.create_version(OWNER, b, AgentVersionCreate(instructions="b3", publish=True))
    retrying = env.svc.fail(
        OWNER, parent.id, attempt=1, worker="w1", error_code="x", error_message="m"
    )
    assert retrying.agent_version == 1  # the retry keeps the parent's original version
    assert (child.agent_id, child.agent_version) == (b, 2)  # the child was pinned at ITS creation
    assert env.svc.get(OWNER, child.id).agent_version == 2
