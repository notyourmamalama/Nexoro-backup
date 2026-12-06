# ruff: noqa: E501, S608
"""PIB-1 (offline): an agent's effective permission is its standing grants INTERSECTED with the tool
scope its current task declares. Deny by default, fixed denial codes, nothing opened or called."""

import logging
import re
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import Response

from app.api.client.tasks import get_task_service
from app.connectors import gmail
from app.connectors.grants_sql import REVISION as CN2
from app.connectors.models import ExecutionStatus
from app.core.security.contracts import TenantNotFoundError
from app.db.names import APP_ROLE
from app.skills.errors import ConflictError
from app.tasks import scope_sql as sql
from app.tasks import sql as tasks_sql
from app.tasks.models import DelegateCreate, TaskAssign, TaskCancel, TaskCreate, TaskStatus
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A
from tests.test_connectors import OWNER, OWNER_B, Env

BACKEND_DIR = Path(__file__).resolve().parent.parent
SEARCH, DRAFT = "gmail.search_messages", "gmail.create_draft"
DRAFT_ARGS = {"to": ["a@example.com"], "subject": "s", "body": "b"}


@pytest.fixture
def env() -> Env:
    e = Env()
    e.w.app.dependency_overrides[get_task_service] = lambda: tasks(e)
    return e


def tasks(env: Env) -> TaskService:
    return TaskService(env.task_repo, env.agents, env.skills, None)  # type: ignore[arg-type]


def ready(env: Env, tools: tuple[str, ...] = (SEARCH, DRAFT)) -> tuple:  # type: ignore[type-arg]
    connection = env.connect()  # holds BOTH oauth scopes
    agent = env.agent()
    skill = env.skill(agent, list(tools))
    env.service.grant(OWNER, connection.id, agent)  # the standing grant exists
    env.gmail_ok()
    env.google.responses[f"{gmail.API}/drafts"] = Response(200, json={"id": "d1"})
    return connection, agent, skill


def run(env: Env, connection, agent, skill, task, tool=SEARCH, args=None):  # type: ignore[no-untyped-def]
    return env.invoke(
        connection.id, agent, skill, tool=tool, args=args, task=task, granted=False, scoped=False
    )


def untouched(env: Env) -> bool:
    """No call went to Gmail and nothing used the credential after the connect-time token exchange
    and account lookup."""
    return env.gmail_calls() == [] and len(env.google.requests) == 2  # token + account lookup


# ---------------------------------------------------------------------------- allowed


def test_a_tool_the_task_declares_runs_for_a_granted_agent(env: Env) -> None:
    connection, agent, skill = ready(env)
    task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    result = run(env, connection, agent, skill, task.id)
    assert (
        result.execution.status is ExecutionStatus.SUCCEEDED and result.execution.task_id == task.id
    )
    both = tasks(env).create(
        OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH, DRAFT])
    )
    drafted = run(env, connection, agent, skill, both.id, DRAFT, DRAFT_ARGS)
    # in scope, and then the sensitive action still waits for a human (PIB-5; tests/test_approvals.py)
    assert drafted.execution.error_code == "approval_required"


# ---------------------------------------------------------------------------- missing scope


def test_no_task_or_a_task_that_declares_nothing_means_no_tool_at_all(env: Env) -> None:
    connection, agent, skill = ready(env)
    undeclared = tasks(env).create(
        OWNER, TaskCreate(title="t", agent_id=agent)
    )  # the default scope
    assert undeclared.tool_scope == []
    for task in (None, undeclared.id):
        result = run(env, connection, agent, skill, task)
        assert (result.execution.status, result.execution.error_code) == (
            ExecutionStatus.DENIED,
            "task_scope_missing",
        )
        assert result.output is None
    assert untouched(env)  # fail closed before any credential or provider
    assert [e.error_code for e in env.repo._executions] == ["task_scope_missing"] * 2


# ---------------------------------------------------------------------------- insufficient or exceeded scope


def test_the_grant_the_skill_and_the_oauth_scope_do_not_widen_a_narrower_task(env: Env) -> None:
    connection, agent, skill = ready(env)  # grant yes, skill requires both, OAuth holds both scopes
    read_only = tasks(env).create(
        OWNER, TaskCreate(title="triage", agent_id=agent, tool_scope=[SEARCH])
    )
    result = run(env, connection, agent, skill, read_only.id, DRAFT, DRAFT_ARGS)
    assert (result.execution.status, result.execution.error_code) == (
        ExecutionStatus.DENIED,
        "tool_outside_task_scope",
    )
    assert untouched(env)
    other_way = tasks(env).create(
        OWNER, TaskCreate(title="draft", agent_id=agent, tool_scope=[DRAFT])
    )
    assert (
        run(env, connection, agent, skill, other_way.id, SEARCH).execution.error_code
        == "tool_outside_task_scope"
    )
    unknown = tasks(env).create(
        OWNER, TaskCreate(title="x", agent_id=agent, tool_scope=["gmail.send_message"])
    )
    assert (
        run(env, connection, agent, skill, unknown.id).execution.error_code
        == "tool_outside_task_scope"
    )
    assert untouched(env)


def test_scope_entries_are_exact_ids_never_patterns_prefixes_or_other_cases(env: Env) -> None:
    connection, agent, skill = ready(env)
    for entry in ("gmail", "gmail.search", "gmail.search_messages.x", "gmail.list_messages"):
        task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[entry]))
        assert (
            run(env, connection, agent, skill, task.id).execution.error_code
            == "tool_outside_task_scope"
        )
    for bad in (
        ["*"],
        ["gmail.*"],
        ["GMAIL.SEARCH_MESSAGES"],
        [""],
        ["gmail.search_messages "],
        [SEARCH, SEARCH],
        ["a"] * 21,
    ):
        response = env.send(
            "POST", TENANT_A, "/tasks", "owner_a", {"title": "t", "tool_scope": bad}
        )
        assert response.status_code == 422, bad
    assert untouched(env)


def test_a_stored_scope_that_is_malformed_fails_closed(env: Env) -> None:
    connection, agent, skill = ready(env)
    task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    key = (TENANT_A, task.id)
    for corrupt in (
        ["*"],
        ["gmail.*"],
        [SEARCH, "BAD ID"],
        [""],
        [SEARCH, "gmail.search_messages\n"],
    ):
        env.task_repo._tasks[key] = task.model_copy(
            update={"tool_scope": corrupt}
        )  # bypasses validation
        result = run(env, connection, agent, skill, task.id)
        assert (result.execution.status, result.execution.error_code) == (
            ExecutionStatus.DENIED,
            "task_scope_invalid",
        ), corrupt
    assert untouched(env)


def test_the_scope_is_fixed_when_the_task_is_created(env: Env) -> None:
    connection, agent, skill = ready(env)
    task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    other = env.agent()
    assert tasks(env).assign(OWNER, task.id, TaskAssign(agent_id=other)).tool_scope == [SEARCH]
    for extra in ({"tool_scope": [DRAFT]}, {"agent_id": str(agent), "tool_scope": [SEARCH, DRAFT]}):
        assert (
            env.send("POST", TENANT_A, f"/tasks/{task.id}/assign", "owner_a", extra).status_code
            == 422
        )
    assert env.send("GET", TENANT_A, f"/tasks/{task.id}", "owner_a").json()["tool_scope"] == [
        SEARCH
    ]
    assert not [n for n in dir(TaskService) if "scope" in n.lower()]  # no operation widens it


def test_a_scope_is_part_of_the_idempotent_request(env: Env) -> None:
    first = tasks(env).create(
        OWNER, TaskCreate(title="t", idempotency_key="k", tool_scope=[SEARCH])
    )
    assert (
        tasks(env).create(OWNER, TaskCreate(title="t", idempotency_key="k", tool_scope=[SEARCH])).id
        == first.id
    )
    with pytest.raises(ConflictError):  # the same key may not quietly carry a wider scope
        tasks(env).create(
            OWNER, TaskCreate(title="t", idempotency_key="k", tool_scope=[SEARCH, DRAFT])
        )


# ---------------------------------------------------------------------------- delegation


def test_a_delegated_child_can_never_be_allowed_more_than_its_parent(env: Env) -> None:
    a, b = env.agent(), env.agent()
    parent = tasks(env).create(OWNER, TaskCreate(title="p", agent_id=a, tool_scope=[SEARCH]))
    env.task_repo.claim_next(OWNER, "w", 60)  # the parent is running
    with pytest.raises(ConflictError):
        tasks(env).delegate(
            OWNER, parent.id, DelegateCreate(title="c", agent_id=b, tool_scope=[SEARCH, DRAFT])
        )
    with pytest.raises(ConflictError):
        tasks(env).delegate(
            OWNER, parent.id, DelegateCreate(title="c", agent_id=b, tool_scope=[DRAFT])
        )
    narrower = tasks(env).delegate(
        OWNER, parent.id, DelegateCreate(title="c", agent_id=b, tool_scope=[SEARCH])
    )
    empty = tasks(env).delegate(OWNER, parent.id, DelegateCreate(title="c2", agent_id=b))
    assert narrower.tool_scope == [SEARCH] and empty.tool_scope == []
    over_http = env.send(
        "POST",
        TENANT_A,
        f"/tasks/{parent.id}/delegate",
        "owner_a",
        {"title": "c3", "agent_id": str(b), "tool_scope": [DRAFT]},
    )
    assert over_http.status_code == 409 and over_http.json() == {"detail": "Conflict"}


# ---------------------------------------------------------------------------- tenant and task ownership


def test_another_tenants_task_or_scope_authorizes_nothing_here(env: Env) -> None:
    connection, agent, skill = ready(env)
    foreign_agent = env.agent(OWNER_B)
    foreign = tasks(env).create(
        OWNER_B, TaskCreate(title="t", agent_id=foreign_agent, tool_scope=[SEARCH, DRAFT])
    )
    with pytest.raises(TenantNotFoundError):  # its generous scope is invisible from tenant A
        run(env, connection, agent, skill, foreign.id)
    their_connection = env.connect(OWNER_B)
    mine = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    with pytest.raises(TenantNotFoundError):  # and my scope does not open their connection
        env.executor.invoke(
            OWNER_B,
            __import__("app.connectors.models", fromlist=["InvokeRequest"]).InvokeRequest(
                tool_id=SEARCH,
                connection_id=their_connection.id,
                agent_id=foreign_agent,
                skill_id=skill,
                task_id=mine.id,
                input={"query": "q"},
            ),
        )
    assert env.repo._executions == []


def test_a_task_of_another_agent_in_the_same_tenant_lends_no_scope(env: Env) -> None:
    connection, agent, skill = ready(env)
    other = env.agent()
    theirs = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=other, tool_scope=[SEARCH]))
    result = run(env, connection, agent, skill, theirs.id)
    assert result.execution.error_code == "task_mismatch" and untouched(env)


def test_the_scope_ends_with_the_task(env: Env) -> None:
    connection, agent, skill = ready(env)
    for end in ("cancel", "complete", "fail"):
        task = tasks(env).create(
            OWNER, TaskCreate(title=end, agent_id=agent, tool_scope=[SEARCH], max_attempts=1)
        )
        assert (
            run(env, connection, agent, skill, task.id).execution.status
            is ExecutionStatus.SUCCEEDED
        )
        if end == "cancel":
            tasks(env).cancel(OWNER, task.id, TaskCancel())
        else:
            claimed = tasks(env).claim(OWNER, f"w-{end}")
            assert claimed is not None and claimed.id == task.id
            if end == "complete":
                tasks(env).complete(OWNER, task.id, attempt=1, worker=f"w-{end}", output={})
            else:
                tasks(env).fail(
                    OWNER,
                    task.id,
                    attempt=1,
                    worker=f"w-{end}",
                    error_code="x",
                    error_message="m",
                    retryable=False,
                )
        assert tasks(env).get(OWNER, task.id).status in {
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
        }
        after = run(env, connection, agent, skill, task.id)
        assert (after.execution.status, after.execution.error_code) == (
            ExecutionStatus.DENIED,
            "task_mismatch",
        )
    calls = len(env.gmail_calls())
    assert calls == 3  # only the three runs made while the tasks were live


# ---------------------------------------------------------------------------- existing checks still come first


def test_every_earlier_control_still_applies_before_the_task_scope(env: Env) -> None:
    connection, agent, skill = ready(env)
    task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    env.service.ungrant(OWNER, connection.id, agent)
    assert (
        run(env, connection, agent, skill, task.id).execution.error_code == "connection_not_granted"
    )
    env.service.grant(OWNER, connection.id, agent)
    assert (
        run(env, connection, agent, uuid4(), task.id).execution.error_code == "skill_not_assigned"
    )
    env.service.revoke(OWNER, connection.id)
    assert run(env, connection, agent, skill, task.id).execution.error_code == "connection_unusable"


def test_denials_carry_a_fixed_code_and_no_payload_or_secret(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection, agent, skill = ready(env)
    task = tasks(env).create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[SEARCH]))
    secret_args = {
        "to": ["victim@example.com"],
        "subject": "SENSITIVE-SUBJECT",
        "body": "SENSITIVE-BODY",
    }
    result = run(env, connection, agent, skill, task.id, DRAFT, secret_args)
    codes = {e.error_code for e in env.repo._executions}
    assert codes == {"tool_outside_task_scope"} and re.fullmatch(r"[a-z_]+", str(next(iter(codes))))
    shown = (
        result.model_dump_json()
        + caplog.text
        + env.send("GET", TENANT_A, "/tool-executions", "owner_a").text
    )
    for secret in ("SENSITIVE", "victim@example.com", "ya29.", "1//"):
        assert secret not in shown


# ---------------------------------------------------------------------------- migration tsk2_0001

UP = "\n".join(s.sql for s in sql.upgrade_statements())
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())


def test_the_migration_adds_one_bounded_column_insertable_but_never_updatable() -> None:
    assert "ADD COLUMN tool_scope text[] NOT NULL DEFAULT '{}'" in UP  # empty = no tool
    assert (
        "cardinality(tool_scope) <= 20" in UP and "'^[a-z0-9_.,-]*$'" in UP
    )  # no wildcard or free text
    assert f"GRANT INSERT (tool_scope) ON TABLE {tasks_sql.TASKS} TO {APP_ROLE}" in UP
    assert "GRANT UPDATE" not in UP
    assert "tool_scope" not in tasks_sql._TASK_UPDATE  # a scope is fixed at creation
    assert sql._INSERT == (*tasks_sql._TASK_INSERT, "tool_scope")
    assert (
        "tsk2 invariant" in UP
    )  # the whole table's privileges are re-asserted with the new column
    assert "tool_scope" in UP.split("tsk2 invariant")[0]


def test_the_rollback_refuses_declared_scopes_and_restores_forced_rls() -> None:
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP COLUMN tool_scope")
    )
    assert DOWN.rindex("FORCE ROW LEVEL SECURITY") > DOWN.index("DROP COLUMN")
    assert DOWN.rstrip().endswith("FORCE ROW LEVEL SECURITY\nRESET ROLE")
    assert "cardinality(tool_scope) > 0" in DOWN and "CASCADE" not in DOWN


def test_the_revision_follows_cn2_and_its_alembic_file_runs_only_the_reviewed_statements() -> None:
    assert sql.DOWN_REVISION == CN2 and sql.REVISION == "tsk2_0001" and len(sql.REVISION) <= 32
    source = (BACKEND_DIR / "alembic" / "versions" / "tsk2_0001_task_tool_scope.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source
