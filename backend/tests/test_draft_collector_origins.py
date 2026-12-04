# ruff: noqa: E501, S101
"""S4-T13 live finding: the owner's sync route plans ``email-draft:`` tasks with origin ``api``; the proposal collector
used to ignore them. It now collects them ONLY when they are exactly planner-shaped, and nothing else created through
the API. Offline: real task service, runner, executor and reply service over in-memory stores and a scripted provider."""

import json
from typing import Any
from uuid import uuid4

import pytest

from app.comms.replies import ReplyService
from app.tasks.models import Origin
from app.tasks.service import _collectable_origin
from tests.inbound_support import SERVICE_A
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_agentidentity import AID
from tests.test_agentidentity_draft import CREATED, DRAFTS, make_task, run, stored_event
from tests.test_draft_approval import Flow
from tests.test_draft_approval import f as _f  # noqa: F401 - fixture
from tests.test_draft_approval import m as _m  # noqa: F401 - fixture
from tests.test_draft_approval import m as m  # noqa: F401 - fixture


def api_world(m: AID) -> tuple[Any, Any, Any]:
    """An owner-planned (origin ``api``) draft task, completed: what the owner's sync route leaves behind."""
    _, box, agent, skill, event = stored_event(m)
    m.script(DRAFTS, CREATED, 201)
    task = make_task(m, box, agent, skill, event)
    assert task.origin is Origin.API and (task.idempotency_key or "").startswith("email-draft:")
    run(m)
    svc = m.directory.service(TENANT_A, SERVICE_A)
    replies = ReplyService(
        m.reply_repo,
        m.chan_repo,
        m.agents,
        m.tasks,
        m.task_repo,
        m.skills,
        m.registry,
        connectors=m.repo,
    )
    return task, svc, replies


def test_a_connector_origin_draft_task_still_becomes_a_proposal(m: AID) -> None:
    f = Flow(m)
    [(task, snapshot)] = m.tasks.completed_draft_tasks(f.svc)
    assert task.origin is Origin.CONNECTOR and snapshot["to"] == [f.drafted()["to"][0]]
    assert f.proposed().origin_task_id == task.id


def test_an_owner_planned_api_draft_task_becomes_one_proposal_with_the_exact_provider_snapshot(
    m: AID,
) -> None:
    task, svc, replies = api_world(m)
    [(found, snapshot)] = m.tasks.completed_draft_tasks(svc)
    assert found.id == task.id
    [call] = m.requests("/drafts", "POST")
    sent = json.loads(call.content)
    assert (snapshot["to"], snapshot["subject"], snapshot["text"]) == (
        sent["to"],
        sent["subject"],
        sent["text"],
    )
    [proposal] = replies.collect(svc)
    assert (proposal.recipient, proposal.subject, proposal.body) == (
        sent["to"][0],
        sent["subject"],
        sent["text"].strip(),
    )
    assert proposal.origin_task_id == task.id
    assert replies.collect(svc) == []  # idempotent: one proposal, no second collection
    assert (
        len(m.requests("/drafts", "POST")) == 1 and m.requests("/send", "POST") == []
    )  # nothing new left the process


def test_other_tenants_see_none_of_it(m: AID) -> None:
    _, _, _ = api_world(m)
    other = m.directory.service(TENANT_B, SERVICE_A)
    assert m.tasks.completed_draft_tasks(other) == []


@pytest.mark.parametrize(
    "name,change",
    [
        ("a mismatched event in the key", {"idempotency_key": f"email-draft:{uuid4()}"}),
        ("a malformed key", {"idempotency_key": "email-draft:not-an-event"}),
        ("another kind of task", {"idempotency_key": f"turn:{uuid4()}"}),
        ("no key", {"idempotency_key": None}),
        (
            "a wider tool scope",
            {"tool_scope": ["agentidentity.create_draft", "agentidentity.send_message"]},
        ),
        ("no tool scope", {"tool_scope": []}),
        ("a different tool", {"tool_scope": ["agentidentity.send_message"]}),
        ("no inbound in the input", {"input": {"intended_agent_id": "x"}}),
        ("a delegated origin", {"origin": Origin.DELEGATION})
        if hasattr(Origin, "DELEGATION")
        else (
            "a chat origin",
            {"origin": next(o for o in Origin if o not in (Origin.API, Origin.CONNECTOR))},
        ),
    ],
)
def test_arbitrary_or_malformed_tasks_are_never_collected(
    m: AID, name: str, change: dict[str, Any]
) -> None:
    task, _, _ = api_world(m)
    assert _collectable_origin(task) is True  # the real one passes ...
    variant = task.model_copy(update=change)
    if (
        "idempotency_key" not in change and "origin" not in change
    ):  # keep the key and event consistent
        variant = variant.model_copy(update={"idempotency_key": task.idempotency_key})
    assert _collectable_origin(variant) is False, name  # ... and every variant of it is refused


def test_an_unassigned_or_incomplete_task_is_not_collected(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, svc, _ = api_world(m)
    repo = m.tasks._repo
    real = repo.list_tasks
    monkeypatch.setattr(
        repo,
        "list_tasks",
        lambda *a, **k: [t.model_copy(update={"agent_id": None}) for t in real(*a, **k)],
    )
    assert m.tasks.completed_draft_tasks(svc) == []  # no agent: refused
    monkeypatch.setattr(repo, "list_tasks", real)
    steps = repo.list_steps
    monkeypatch.setattr(
        repo,
        "list_steps",
        lambda *a, **k: [
            s.model_copy(update={"output": {"text": "no snapshot"}}) for s in steps(*a, **k)
        ],
    )
    assert (
        m.tasks.completed_draft_tasks(svc) == []
    )  # completed, but nothing the provider received is recorded
