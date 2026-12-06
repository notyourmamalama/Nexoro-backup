# ruff: noqa: E501, S101, F811
"""Milestone 1, over HTTP: what the customer's task-history, task-detail and email-review screens read, with the real
task service, approval gate, reply service and runner over in-memory stores and a scripted provider. Nothing here
reaches a mailbox, a model or a real email."""

import json
from typing import Any

from tests.test_agentidentity import AID
from tests.test_agentidentity_draft import run
from tests.test_channels_identity import Http
from tests.test_draft_approval import Flow
from tests.test_draft_approval import f as _f  # noqa: F401 - fixture
from tests.test_draft_approval import m as m  # noqa: F401 - fixture


class Customer:
    """A customer's view: the draft task, its proposal, and the HTTP calls the screens make."""

    def __init__(self, m: AID) -> None:
        self.f = Flow(m)
        self.http = Http(m)  # type: ignore[arg-type]
        self.http.w.app.state.reply_repository = m.reply_repo
        self.p = self.f.proposed()
        run(m)  # the send task pauses at the approval gate
        [self.draft_task] = [
            t for t in self.tasks("owner_a") if t["id"] == str(self.p.origin_task_id)
        ]

    def get(self, path: str, who: str = "owner_a") -> Any:
        return self.http.send("GET", path, who)

    def post(self, path: str, who: str = "owner_a", body: Any = None) -> Any:
        return self.http.send("POST", path, who, body if body is not None else {})

    def tasks(self, who: str) -> list[dict[str, Any]]:
        r = self.get("/tasks?limit=100", who)
        assert r.status_code == 200
        out: list[dict[str, Any]] = r.json()
        return out


def test_the_task_history_lists_the_customers_tasks_with_agent_status_and_times(m: AID) -> None:
    c = Customer(m)
    for who in ("owner_a", "member_a"):
        mine = {t["id"]: t for t in c.tasks(who)}
        t = mine[str(c.p.origin_task_id)]
        assert t["agent_id"] == str(c.f.agent) and t["status"] == "completed"
        assert (
            t["title"]
            and t["description"]
            and t["created_at"]
            and t["completed_at"]
            and t["updated_at"]
        )
        assert t["tool_scope"] == [
            "agentidentity.create_draft"
        ]  # (the screens do not show it; the API is unchanged)
    send = {t["id"]: t for t in c.tasks("owner_a")}[str(c.p.send_task_id)]
    assert (
        send["status"] == "awaiting_approval"
    )  # the customer-friendly "Awaiting your approval" state


def test_a_viewer_and_another_tenants_user_see_no_tasks_results_events_or_approvals(m: AID) -> None:
    c = Customer(m)
    tid, sid = c.draft_task["id"], str(c.p.send_task_id)
    for path in (
        "/tasks",
        f"/tasks/{tid}",
        f"/tasks/{tid}/result",
        f"/tasks/{sid}/events",
        f"/approvals?task_id={sid}",
    ):
        assert c.get(path, "viewer_a").status_code == 403, path
        r = c.get(path, "outsider")  # a user of tenant C, asking tenant A's paths
        assert r.status_code in (403, 404), path
        assert "notyourmamalama" not in r.text and "Research Agent" not in r.text
    assert c.get("/tasks", None).status_code == 401  # type: ignore[arg-type]


def test_the_task_detail_shows_the_result_and_the_proposal_points_back_to_its_task_and_agent(
    m: AID,
) -> None:
    c = Customer(m)
    tid = c.draft_task["id"]
    result = c.get(f"/tasks/{tid}/result").json()
    assert result["state"] == "completed" and result["task_id"] == tid and result["answer"]
    proposal = c.get(f"/replies/{c.p.id}").json()
    assert proposal["origin_task_id"] == tid and proposal["agent_id"] == c.draft_task["agent_id"]
    assert proposal["send_task_id"] == str(c.p.send_task_id) and proposal["status"] == "pending"


def test_approving_is_bound_to_the_exact_version_audited_and_never_sends_twice(m: AID) -> None:
    c = Customer(m)
    digest, path = c.p.payload_digest, f"/replies/{c.p.id}"
    assert (
        c.post(path + "/approve", "member_a", {"payload_digest": digest}).status_code == 403
    )  # a member cannot decide
    assert (
        c.post(path + "/approve", "owner_a", {"payload_digest": "f" * 64}).status_code == 409
    )  # not the version shown
    assert c.f.sends() == []
    first = c.post(path + "/approve", "owner_a", {"payload_digest": digest})
    again = c.post(path + "/approve", "owner_a", {"payload_digest": digest})  # a double click
    assert first.status_code == 200 and again.status_code == 200
    run(m)
    run(m)
    assert len(c.f.sends()) == 1  # exactly one send, whatever the clicks
    c.f.replies.sync(c.f.svc)
    assert c.get(path).json()["status"] == "sent" and c.get(path).json()["message_id"]
    sid = str(c.p.send_task_id)
    kinds = [e["type"] for e in c.get(f"/tasks/{sid}/events?limit=200").json()]
    assert [k for k in kinds if k.startswith("approval.")] == [
        "approval.requested",
        "approval.approved",
        "approval.consumed",
    ]
    [approval] = c.get(f"/approvals?task_id={sid}").json()
    assert approval["status"] == "consumed" and approval["payload_digest"] == digest
    assert (
        approval["decided_by"] and approval["decided_by"] != approval["requested_by"]
    )  # not the requester
    assert approval["decided_at"] and approval["consumed_at"]
    sent = json.loads(c.f.sends()[0].content)
    assert sent["text"] == c.p.body and sent["to"] == [
        c.p.recipient
    ]  # the approved content, nothing else


def test_rejecting_sends_nothing_and_the_decision_is_in_the_history(m: AID) -> None:
    c = Customer(m)
    path = f"/replies/{c.p.id}"
    assert c.post(path + "/reject", "owner_a", {"reason": "not this one"}).status_code == 200
    run(m)
    run(m)
    c.f.replies.sync(c.f.svc)
    assert c.f.sends() == [] and c.get(path).json()["status"] == "rejected"
    assert (
        c.post(path + "/approve", "owner_a", {"payload_digest": c.p.payload_digest}).status_code
        == 409
    )  # final
    sid = str(c.p.send_task_id)
    [approval] = c.get(f"/approvals?task_id={sid}").json()
    assert (
        approval["status"] == "rejected"
        and approval["decision_reason"] == "not this one"
        and approval["decided_by"]
    )
    assert "approval.rejected" in [
        e["type"] for e in c.get(f"/tasks/{sid}/events?limit=200").json()
    ]
    assert c.get(f"/tasks/{sid}").json()["status"] == "failed"


def test_another_tenants_user_cannot_approve_or_reject(m: AID) -> None:
    c = Customer(m)
    path = f"/replies/{c.p.id}"
    for action, body in (
        ("approve", {"payload_digest": c.p.payload_digest}),
        ("reject", {"reason": "x"}),
    ):
        assert c.post(f"{path}/{action}", "outsider", body).status_code in (403, 404)
    run(m)
    assert c.f.sends() == [] and c.get(path).json()["status"] == "pending"


def test_the_history_query_filters_over_http_and_refuses_bad_values(m: AID) -> None:
    c = Customer(m)
    requests = c.get("/tasks?customer_only=true").json()
    ids = [t["id"] for t in requests]
    assert str(c.p.origin_task_id) in ids and str(c.p.send_task_id) not in ids
    word = c.draft_task["title"][:6]
    assert c.get(f"/tasks?customer_only=true&q={word.upper()}").json()
    assert c.get("/tasks?customer_only=true&q=no-such-words").json() == []
    assert c.get("/tasks?status=completed&status=failed&customer_only=true").status_code == 200
    assert c.get(f"/tasks?customer_only=true&before={ids[-1]}").json() == []
    for bad in ("before=nonsense", "status=nonsense", "q=" + "x" * 201, "q=%00", "limit=201"):
        assert c.get(f"/tasks?{bad}").status_code == 422, bad
    assert c.get("/tasks?customer_only=true&q=a", "viewer_a").status_code == 403
