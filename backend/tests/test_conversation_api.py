# ruff: noqa: E501
"""The conversation turn and event routes over HTTP, through the real auth/RBAC harness and the
in-memory repositories (offline). Written against the agreed spec (conversation-spec.md)."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.memory.turns import TurnService
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A, TENANT_B, TENANT_C, effective_routes
from tests.sandbox_support import claim_holds
from tests.test_connectors import OWNER, Env

ALIASES = {"nano": "nano", "worker": "worker", "boss": "boss"}
EVENT_FIELDS = {
    "seq",
    "type",
    "conversation_id",
    "message_id",
    "task_id",
    "actor_id",
    "data",
    "created_at",
}


class Api:
    def __init__(self, *, memory: bool = True, aliases: Any = ALIASES) -> None:
        self.env = Env()
        self.memory_repo = InMemoryMemoryRepository(
            self.env.clock.now, claim_check=claim_holds(self.env.task_repo, self.env.clock.now)
        )
        app = self.env.w.app
        if memory:
            app.state.memory_repository = self.memory_repo
        if aliases is not None:
            app.state.tier_aliases = aliases
        self.agent = self.env.agent(OWNER)

    def call(
        self,
        method: str,
        tenant: UUID | str,
        path: str,
        user: str | None,
        body: object = None,
        **params: Any,
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.env.w.tokens[user]}"} if user else {}
        url = f"/api/v1/client/tenants/{tenant}{path}"
        response: Response = self.env.w.client.request(
            method, url, headers=headers, json=body, params=params
        )
        return response

    def conversation(
        self, tenant: UUID = TENANT_A, user: str = "owner_a", agent: bool = True
    ) -> str:
        body = {"agent_id": str(self.agent)} if agent and tenant == TENANT_A else {}
        response = self.call("POST", tenant, "/conversations", user, body)
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    def turn(
        self,
        cid: str,
        text: str = "Where is my order?",
        user: str = "owner_a",
        tenant: UUID = TENANT_A,
        **extra: Any,
    ) -> Response:
        return self.call(
            "POST", tenant, f"/conversations/{cid}/turns", user, {"content": text, **extra}
        )

    def events(
        self, cid: str, user: str = "owner_a", tenant: UUID = TENANT_A, **params: Any
    ) -> Response:
        return self.call("GET", tenant, f"/conversations/{cid}/events", user, **params)

    def feed(self, user: str = "owner_a", tenant: UUID = TENANT_A, **params: Any) -> Response:
        return self.call("GET", tenant, "/events", user, **params)


@pytest.fixture
def api() -> Api:
    return Api()


# ------------------------------------------------------------------------------ POST turns


def test_a_new_turn_is_201_a_replay_is_200_with_the_same_message_and_task(api: Api) -> None:
    cid = api.conversation()
    first = api.turn(cid, idempotency_key="retry-1")
    assert first.status_code == 201, first.text
    body = first.json()
    assert set(body) == {"message", "task_id", "replayed"} and body["replayed"] is False
    assert body["task_id"] is not None
    msg = body["message"]
    assert (msg["role"], msg["content"], msg["seq"], msg["conversation_id"]) == (
        "staff",  # the documented default role
        "Where is my order?",
        1,
        cid,
    )
    assert "tenant_id" not in msg and "created_by" not in msg and msg["task_id"] is None
    assert "no-store" in first.headers["cache-control"]
    again = api.turn(cid, idempotency_key="retry-1")
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert (again.json()["message"]["id"], again.json()["task_id"]) == (msg["id"], body["task_id"])
    messages = api.call("GET", TENANT_A, f"/conversations/{cid}/messages", "owner_a").json()
    assert len(messages) == 1
    kinds = [e["type"] for e in api.events(cid).json()]
    assert kinds == ["conversation.created", "message.added", "turn.requested"]


def test_the_turn_creates_a_tool_less_task_for_the_conversations_agent(api: Api) -> None:
    cid = api.conversation()
    task_id = api.turn(cid).json()["task_id"]
    task = api.call("GET", TENANT_A, f"/tasks/{task_id}", "owner_a")
    assert task.status_code == 200
    data = task.json()
    assert (data["conversation_id"], data["agent_id"], data["tool_scope"]) == (
        cid,
        str(api.agent),
        [],
    )
    steps = api.call("GET", TENANT_A, f"/tasks/{task_id}/steps", "owner_a").json()
    assert steps[0]["input"] == {"model": {"model": "worker", "prompt": "Where is my order?"}}


def test_a_conversation_without_an_agent_or_without_aliases_stores_the_message_only(
    api: Api,
) -> None:
    cid = api.conversation(agent=False)
    out = api.turn(cid)
    assert out.status_code == 201 and out.json()["task_id"] is None
    bare = Api(aliases=None)
    out2 = bare.turn(bare.conversation())
    assert out2.status_code == 201 and out2.json()["task_id"] is None
    assert bare.call("GET", TENANT_A, "/tasks", "owner_a").json() == []


def test_a_member_may_send_a_turn_and_the_role_is_kept(api: Api) -> None:
    cid = api.conversation()
    out = api.turn(cid, "please follow up", user="member_a", role="customer")
    assert out.status_code == 201 and out.json()["message"]["role"] == "customer"


def test_the_reply_and_its_events_come_back_through_the_api(api: Api) -> None:
    cid = api.conversation()
    task_id = UUID(api.turn(cid).json()["task_id"])
    tasks = TaskService(
        api.env.task_repo,
        api.env.agents,
        api.env.skills,
        MemoryService(api.memory_repo, api.env.agents),
    )
    task = tasks.claim(OWNER, "w1", 60)
    assert task is not None and task.id == task_id
    step = tasks.steps(OWNER, task_id)[0]
    recorder = TurnService(MemoryService(api.memory_repo, api.env.agents), tasks)
    recorder.record_reply(OWNER, task, step.id, "It ships tomorrow.")
    recorder.record_reply(OWNER, task, step.id, "It ships tomorrow.")  # a retry
    messages = api.call("GET", TENANT_A, f"/conversations/{cid}/messages", "owner_a").json()
    assert [(m["role"], m["content"]) for m in messages] == [
        ("staff", "Where is my order?"),
        ("agent", "It ships tomorrow."),
    ]
    assert (messages[1]["task_id"], messages[1]["step_id"]) == (str(task_id), str(step.id))
    events = api.events(cid).json()
    assert [e["type"] for e in events] == [
        "conversation.created",
        "message.added",
        "turn.requested",
        "message.added",
        "turn.replied",
    ]
    assert events[-1]["task_id"] == str(task_id) and events[-1]["message_id"] == messages[1]["id"]
    assert "It ships tomorrow." not in str([e["data"] for e in events])


# ------------------------------------------------------------------------------ POST turns: errors


def test_turn_requests_need_a_token_and_a_manage_role(api: Api) -> None:
    cid = api.conversation()
    assert api.turn(cid, user=None).status_code == 401  # type: ignore[arg-type]
    bad = api.env.w.client.post(
        f"/api/v1/client/tenants/{TENANT_A}/conversations/{cid}/turns",
        headers={"Authorization": "Bearer not-a-token"},
        json={"content": "x"},
    )
    assert bad.status_code == 401
    assert api.turn(cid, user="viewer_a").status_code == 403  # a viewer cannot send
    assert api.turn(cid, user="outsider").status_code in (403, 404)  # not in the tenant at all
    assert api.turn(cid, user="inactive").status_code in (401, 403)
    assert (
        api.call("GET", TENANT_A, f"/conversations/{cid}/messages", "owner_a").json() == []
    )  # nothing stored


def test_unknown_malformed_and_foreign_conversations_are_404(api: Api) -> None:
    cid = api.conversation()
    assert api.turn(str(uuid4())).status_code == 404
    assert api.turn("not-a-uuid").status_code == 404
    # viewer_a OWNS tenant B: it may send turns there, but not into A's conversation
    assert api.turn(cid, user="viewer_a", tenant=TENANT_B).status_code == 404
    assert api.call("GET", TENANT_A, f"/conversations/{cid}/messages", "owner_a").json() == []
    assert api.turn(cid, tenant=TENANT_C).status_code in (403, 404)  # owner_a is nobody in C


@pytest.mark.parametrize(
    "body",
    [
        {"content": "   "},
        {"content": ""},
        {},
        {"content": "x", "role": "agent"},
        {"content": "x", "role": "system"},
        {"content": "x", "idempotency_key": "bad key!"},
        {"content": "x", "tenant_id": str(TENANT_B)},
        {"content": "x", "tool_scope": ["gmail.search_messages"]},
        {"content": "x", "agent_id": str(uuid4())},
    ],
)
def test_a_malformed_turn_body_is_422_and_stores_nothing(api: Api, body: dict[str, Any]) -> None:
    cid = api.conversation()
    assert (
        api.call("POST", TENANT_A, f"/conversations/{cid}/turns", "owner_a", body).status_code
        == 422
    )
    assert api.events(cid).json()[-1]["type"] == "conversation.created"


def test_reusing_an_idempotency_key_for_other_content_is_409(api: Api) -> None:
    cid = api.conversation()
    assert api.turn(cid, "first", idempotency_key="k1").status_code == 201
    assert api.turn(cid, "second", idempotency_key="k1").status_code == 409
    assert api.turn(cid, "first", idempotency_key="k1", role="customer").status_code == 409
    assert len(api.call("GET", TENANT_A, f"/conversations/{cid}/messages", "owner_a").json()) == 1


def test_without_a_memory_repository_the_route_is_503_like_the_other_routes() -> None:
    bare = Api(memory=False)
    cid = str(uuid4())
    assert bare.turn(cid).status_code == 503
    assert bare.events(cid).status_code == 503
    assert bare.feed().status_code == 503


# ------------------------------------------------------------------------------ events


def test_events_list_ascending_with_the_documented_shape_and_no_tenant_id(api: Api) -> None:
    cid = api.conversation()
    api.turn(cid, "one")
    api.turn(cid, "two")
    response = api.events(cid)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    events = response.json()
    assert [e["type"] for e in events] == ["conversation.created"] + [
        "message.added",
        "turn.requested",
    ] * 2
    assert all(set(e) == EVENT_FIELDS for e in events)
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == 5 and all(isinstance(s, int) for s in seqs)
    assert {e["conversation_id"] for e in events} == {cid}
    assert all(e["actor_id"] is not None for e in events if e["type"] == "message.added")


def test_the_cursor_pages_through_conversation_events_without_gaps_or_repeats(api: Api) -> None:
    cid = api.conversation()
    for i in range(4):
        api.turn(cid, f"q{i}")
    everything = api.events(cid).json()
    assert len(everything) == 9
    cursor, seen = 0, []
    while True:
        page = api.events(cid, after_seq=cursor, limit=2).json()
        assert len(page) <= 2
        if not page:
            break
        seen += page
        cursor = page[-1]["seq"]
    assert seen == everything
    assert api.events(cid, after_seq=everything[-1]["seq"]).json() == []
    assert api.events(cid, after_seq=everything[2]["seq"]).json() == everything[3:]
    api.turn(cid, "late")
    fresh = api.events(cid, after_seq=everything[-1]["seq"]).json()
    assert [e["type"] for e in fresh] == ["message.added", "turn.requested"]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 501},
        {"limit": -1},
        {"after_seq": -1},
        {"after_seq": "x"},
        {"limit": "many"},
    ],
)
def test_bad_cursor_parameters_are_422(api: Api, params: dict[str, Any]) -> None:
    cid = api.conversation()
    assert api.events(cid, **params).status_code == 422
    assert api.feed(**params).status_code == 422


def test_the_limit_bounds_are_inclusive(api: Api) -> None:
    cid = api.conversation()
    assert api.events(cid, limit=1).status_code == 200 and len(api.events(cid, limit=1).json()) == 1
    assert api.events(cid, limit=500).status_code == 200
    assert api.feed(limit=500).status_code == 200


def test_the_tenant_feed_interleaves_conversations_and_pages_by_one_cursor(api: Api) -> None:
    a, b = api.conversation(), api.conversation(agent=False)
    api.turn(a, "qa")
    api.turn(b, "qb")
    feed = api.feed().json()
    assert {e["conversation_id"] for e in feed} == {a, b} and len(feed) == 5
    seqs = [e["seq"] for e in feed]
    assert seqs == sorted(seqs)
    assert [e for e in feed if e["conversation_id"] == a] == api.events(a).json()
    assert api.feed(after_seq=seqs[1], limit=2).json() == feed[2:4]
    assert api.feed(after_seq=seqs[-1]).json() == []


def test_event_reads_need_a_token_and_a_manage_role(api: Api) -> None:
    cid = api.conversation()
    api.turn(cid)
    assert api.events(cid, user=None).status_code == 401  # type: ignore[arg-type]
    assert api.feed(user=None).status_code == 401  # type: ignore[arg-type]
    assert api.events(cid, user="viewer_a").status_code == 403
    assert api.events(cid, user="outsider").status_code in (403, 404)
    assert api.events(cid, user="member_a").status_code == 200
    viewer_feed = api.feed(user="viewer_a")
    assert viewer_feed.status_code == 403 or viewer_feed.json() == []  # a viewer never sees events
    assert api.events(str(uuid4())).status_code == 404 and api.events("nope").status_code == 404


def test_events_never_cross_tenants(api: Api) -> None:
    a = api.conversation()
    api.turn(a, "tenant a private")
    b = api.conversation(tenant=TENANT_B, user="viewer_a")  # viewer_a owns tenant B
    api.turn(b, "tenant b private", user="viewer_a", tenant=TENANT_B)
    assert api.events(a, user="viewer_a", tenant=TENANT_B).status_code == 404  # A's id under B
    assert api.events(b, tenant=TENANT_A).status_code == 404  # B's id under A
    assert (
        api.events(a, user="viewer_a", tenant=TENANT_A).status_code == 403
    )  # B's owner is a viewer in A
    feed_b = api.feed(user="viewer_a", tenant=TENANT_B).json()
    assert {e["conversation_id"] for e in feed_b} == {b} and len(feed_b) == 2
    feed_a = api.feed().json()
    assert {e["conversation_id"] for e in feed_a} == {a}
    assert api.events(a, user="owner_a", tenant=TENANT_B).status_code in (403, 404)  # a viewer of B


def test_the_turn_and_event_routes_are_in_the_route_table(api: Api) -> None:
    paths = {r.path for r in effective_routes(api.env.w.app)}
    prefix = "/api/v1/client/tenants/{tenant_id}"
    assert prefix + "/conversations/{conversation_id}/turns" in paths
    assert prefix + "/conversations/{conversation_id}/events" in paths
    assert prefix + "/events" in paths
