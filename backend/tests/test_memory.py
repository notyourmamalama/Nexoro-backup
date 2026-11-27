# ruff: noqa: E501
"""Memory, conversations, summaries and context over HTTP (offline, in-memory repository)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.agents.repository import InMemoryAgentRepository
from app.api.client.agents import get_agent_repository
from app.api.client.memory import get_memory_repository, get_memory_service
from app.core.security.contracts import TenantRole
from app.memory.repository import InMemoryRepository
from app.memory.service import MemoryService
from tests.rbac_support import TENANT_A, TENANT_B, World, build_world

MEMBER_A = UUID("00000000-0000-4000-8000-000000000011")  # member_a in tests.rbac_support
VIEWER_A = UUID("00000000-0000-4000-8000-000000000012")  # viewer_a in tests.rbac_support


class Clock:
    def __init__(self) -> None:
        self.current = datetime.now(UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


def base(tenant: UUID | str) -> str:
    return f"/api/v1/client/tenants/{tenant}"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def world(clock: Clock) -> World:
    w = build_world()
    agents, repo = InMemoryAgentRepository(), InMemoryRepository(clock.now)
    w.app.dependency_overrides[get_agent_repository] = lambda: agents
    w.app.dependency_overrides[get_memory_repository] = lambda: repo
    w.app.dependency_overrides[get_memory_service] = lambda: MemoryService(repo, agents, clock.now)
    w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)  # member_a manages tenant B too
    w.memberships.add(VIEWER_A, TENANT_B, TenantRole.OWNER)  # viewer_a OWNS tenant B
    return w


def send(
    w: World, method: str, url: str, user: str | None, body: object = None, **params: Any
) -> Response:
    headers = {"Authorization": f"Bearer {w.tokens[user]}"} if user else {}
    response: Response = w.client.request(method, url, headers=headers, json=body, params=params)
    return response


def fact(**changes: Any) -> dict[str, Any]:
    return {
        "category": "business",
        "fact_key": "hours.weekday",
        "content": "Open 9 to 5",
        "source_kind": "user_stated",
        **changes,
    }


def customer_fact(subject: str = "cust-1", **changes: Any) -> dict[str, Any]:
    body = fact(
        category="customer", subject_ref=subject, fact_key="pref.contact", content="Prefers email"
    )
    return {**body, **changes}


def memory(
    w: World, body: dict[str, Any], user: str = "owner_a", tenant: UUID = TENANT_A
) -> dict[str, Any]:
    response = send(w, "POST", f"{base(tenant)}/memories", user, body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def conversation(w: World, user: str = "owner_a", tenant: UUID = TENANT_A, **body: Any) -> str:
    response = send(w, "POST", f"{base(tenant)}/conversations", user, body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def say(
    w: World,
    cid: str,
    text: str,
    role: str = "customer",
    user: str = "owner_a",
    tenant: UUID = TENANT_A,
    **extra: Any,
) -> dict[str, Any]:
    body = {"role": role, "content": text, **extra}
    response = send(w, "POST", f"{base(tenant)}/conversations/{cid}/messages", user, body)
    assert response.status_code == 201, response.text
    sent: dict[str, Any] = response.json()
    return sent


def ask(w: World, user: str = "owner_a", tenant: UUID = TENANT_A, **body: Any) -> dict[str, Any]:
    response = send(w, "POST", f"{base(tenant)}/context", user, body)
    assert response.status_code == 200, response.text
    bundle: dict[str, Any] = response.json()
    return bundle


# --------------------------------------------------------------------------- memory records


def test_a_memory_is_an_individual_record_with_provenance(world: World) -> None:
    created = memory(world, fact(source_ref="owner interview", confidence=90))
    assert created["verification"] == "verified" and created["status"] == "active"
    assert created["source_kind"] == "user_stated" and created["source_ref"] == "owner interview"
    assert created["confidence"] == 90 and created["supersedes"] is None
    assert "tenant_id" not in created and "created_by" not in created
    again = send(world, "GET", f"{base(TENANT_A)}/memories/{created['id']}", "viewer_a")
    assert again.json() == created  # business memory is readable by every member
    listed = send(
        world, "GET", f"{base(TENANT_A)}/memories", "viewer_a", category="business"
    ).json()
    assert [m["id"] for m in listed] == [created["id"]]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("user_stated", "verified"),
        ("imported", "verified"),
        ("conversation", "unverified"),
        ("agent_inferred", "unverified"),
    ],
)
def test_verification_follows_the_source_unless_stated(
    world: World, source: str, expected: str
) -> None:
    assert memory(world, fact(source_kind=source, fact_key=None))["verification"] == expected


def test_an_agents_inference_can_never_be_verified(world: World) -> None:
    body = fact(source_kind="agent_inferred", verification="verified")
    assert send(world, "POST", f"{base(TENANT_A)}/memories", "owner_a", body).status_code == 422
    stated = fact(source_kind="conversation", verification="verified")
    assert send(world, "POST", f"{base(TENANT_A)}/memories", "owner_a", stated).status_code == 201


@pytest.mark.parametrize(
    "changes",
    [
        {"subject_ref": "cust-1"},  # business memory has no subject
        {"category": "customer"},  # customer memory needs one
        {"category": "task"},
        {"category": "customer", "subject_ref": "bad subject!"},
        {"content": " "},
        {"fact_key": "Bad Key"},
        {"confidence": 101},
        {"expires_at": "2020-01-01T00:00:00Z"},  # already past
        {"expires_at": "2099-01-01T00:00:00"},  # no timezone
        {"tenant_id": str(TENANT_B)},  # a body can never choose the tenant
        {"status": "archived"},
        {"source_kind": "guess"},
    ],
)
def test_invalid_memories_are_refused_and_nothing_is_stored(
    world: World, changes: dict[str, Any]
) -> None:
    body = fact(**changes)
    assert send(world, "POST", f"{base(TENANT_A)}/memories", "owner_a", body).status_code == 422
    assert send(world, "GET", f"{base(TENANT_A)}/memories", "owner_a").json() == []


def test_task_memory_is_a_third_category_with_its_own_subject(world: World) -> None:
    body = fact(category="task", subject_ref="task-77", fact_key="progress", content="Step 2 done")
    assert memory(world, body)["category"] == "task"
    listed = send(
        world,
        "GET",
        f"{base(TENANT_A)}/memories",
        "owner_a",
        category="task",
        subject_ref="task-77",
    )
    assert len(listed.json()) == 1


# ------------------------------------------------------------------- correction and archival


def test_a_correction_archives_the_old_record_and_keeps_the_history(world: World) -> None:
    old = memory(world, fact())
    url = f"{base(TENANT_A)}/memories/{old['id']}/correct"
    corrected = {"content": "Open 8 to 6", "source_kind": "user_stated"}
    new = send(world, "POST", url, "member_a", corrected)
    assert new.status_code == 201
    body = new.json()
    assert body["content"] == "Open 8 to 6" and body["supersedes"] == old["id"]
    assert body["fact_key"] == "hours.weekday" and body["category"] == "business"
    archived = send(world, "GET", f"{base(TENANT_A)}/memories/{old['id']}", "owner_a").json()
    assert archived["status"] == "archived" and archived["archived_reason"] == "superseded"
    assert archived["content"] == "Open 9 to 5"  # the original text is kept
    active = send(world, "GET", f"{base(TENANT_A)}/memories", "owner_a", status="active").json()
    assert [m["id"] for m in active] == [body["id"]]
    assert send(world, "POST", url, "owner_a", corrected).status_code == 409  # old is archived


def test_an_unverified_claim_cannot_correct_a_verified_fact(world: World) -> None:
    old = memory(world, fact())
    claim = {"content": "Open 8 to 6", "source_kind": "agent_inferred"}
    url = f"{base(TENANT_A)}/memories/{old['id']}/correct"
    response = send(world, "POST", url, "owner_a", claim)
    assert response.status_code == 409 and response.json() == {"detail": "Conflict"}
    assert (
        send(world, "GET", f"{base(TENANT_A)}/memories/{old['id']}", "owner_a").json()["status"]
        == "active"
    )


def test_archiving_a_memory_removes_it_from_context(world: World) -> None:
    created = memory(world, fact())
    assert len(ask(world)["business_memories"]) == 1
    url = f"{base(TENANT_A)}/memories/{created['id']}/archive"
    gone = send(world, "POST", url, "member_a")
    assert gone.status_code == 200 and gone.json()["status"] == "archived"
    assert ask(world)["business_memories"] == []
    assert send(world, "POST", url, "owner_a").status_code == 409
    again = send(world, "GET", f"{base(TENANT_A)}/memories/{created['id']}", "owner_a")
    assert again.json()["status"] == "archived"


# --------------------------------------------------------------------------------- conflicts


def test_an_unverified_claim_never_overwrites_a_verified_fact(world: World) -> None:
    fact_row = memory(world, fact())
    claim = memory(world, fact(content="Open 8 to 6", source_kind="agent_inferred", confidence=40))
    assert claim["verification"] == "unverified" and claim["conflicts_with"] == fact_row["id"]
    context = ask(world)
    assert [m["id"] for m in context["business_memories"]] == [
        fact_row["id"]
    ]  # only the fact is served
    [conflict] = context["conflicts"]
    assert (
        conflict["claim"]["id"] == claim["id"] and conflict["established"]["id"] == fact_row["id"]
    )
    stored = send(world, "GET", f"{base(TENANT_A)}/memories/{fact_row['id']}", "owner_a").json()
    assert stored["content"] == "Open 9 to 5"


def test_a_second_verified_fact_needs_an_explicit_correction(world: World) -> None:
    first = memory(world, fact())
    url = f"{base(TENANT_A)}/memories"
    assert send(world, "POST", url, "owner_a", fact(content="Open 8 to 6")).status_code == 409
    wrong = fact(content="Open 8 to 6", replaces=str(uuid4()))
    assert send(world, "POST", url, "owner_a", wrong).status_code == 409
    done = send(world, "POST", url, "owner_a", fact(content="Open 8 to 6", replaces=first["id"]))
    assert done.status_code == 201 and done.json()["supersedes"] == first["id"]
    assert [m["content"] for m in ask(world)["business_memories"]] == ["Open 8 to 6"]


def test_a_duplicate_fact_is_a_conflict(world: World) -> None:
    memory(world, fact())
    url = f"{base(TENANT_A)}/memories"
    assert send(world, "POST", url, "owner_a", fact(content="  open 9   to 5 ")).status_code == 409
    agree = fact(content="Open 9 to 5", source_kind="agent_inferred")
    assert send(world, "POST", url, "owner_a", agree).status_code == 409  # already known


def test_verifying_a_claim_settles_the_conflict(world: World) -> None:
    claim = memory(world, fact(source_kind="conversation"))  # unverified, no verified fact yet
    other = memory(world, fact(content="Open 7 to 3", source_kind="agent_inferred"))
    assert other["conflicts_with"] == claim["id"]
    confirmed = memory(world, fact(source_kind="user_stated"))  # a person confirms the first claim
    assert confirmed["supersedes"] == claim["id"] and confirmed["verification"] == "verified"
    rows = send(world, "GET", f"{base(TENANT_A)}/memories", "owner_a").json()
    states = {m["id"]: m["status"] for m in rows}
    assert states == {claim["id"]: "archived", other["id"]: "archived", confirmed["id"]: "active"}
    assert ask(world)["conflicts"] == []


# ---------------------------------------------------------------------------------- expiry


def test_expired_memories_are_not_served_and_do_not_block_a_new_fact(
    world: World, clock: Clock
) -> None:
    soon = (clock.now() + timedelta(hours=1)).isoformat()
    memory(world, fact(expires_at=soon))
    memory(world, customer_fact(expires_at=soon))
    assert len(ask(world, subject_ref="cust-1")["business_memories"]) == 1
    clock.advance(hours=2)
    context = ask(world, subject_ref="cust-1")
    assert context["business_memories"] == [] and context["customer_memories"] == []
    url = f"{base(TENANT_A)}/memories"
    assert send(world, "GET", url, "owner_a").json() == []
    assert len(send(world, "GET", url, "owner_a", include_expired="true").json()) == 2
    renewed = send(world, "POST", url, "owner_a", fact(content="Open 10 to 4"))
    assert renewed.status_code == 201  # the expired verified fact did not block it
    old = send(world, "GET", url, "owner_a", status="archived").json()
    assert [m["archived_reason"] for m in old] == ["expired"]


# ---------------------------------------------------------------------- subject isolation


def test_customer_memories_are_only_served_for_their_own_subject(world: World) -> None:
    memory(world, customer_fact("cust-1", content="Prefers email"))
    memory(world, customer_fact("cust-2", content="Prefers phone"))
    one = ask(world, subject_ref="cust-1")["customer_memories"]
    two = ask(world, subject_ref="cust-2")["customer_memories"]
    assert [m["content"] for m in one] == ["Prefers email"]
    assert [m["content"] for m in two] == ["Prefers phone"]
    assert ask(world)["customer_memories"] == []  # no subject: no customer memory at all
    assert ask(world, subject_ref="cust-3")["customer_memories"] == []
    only = send(
        world,
        "GET",
        f"{base(TENANT_A)}/memories",
        "owner_a",
        category="customer",
        subject_ref="cust-2",
    )
    assert [m["content"] for m in only.json()] == ["Prefers phone"]


def test_the_same_key_for_two_subjects_is_not_a_conflict(world: World) -> None:
    memory(world, customer_fact("cust-1"))
    memory(world, customer_fact("cust-2"))  # same key and content, another subject


def test_a_search_query_narrows_the_memories(world: World) -> None:
    memory(world, fact(fact_key="hours", content="Open 9 to 5"))
    memory(world, fact(fact_key="prices.cut", content="A haircut costs 30 euro"))
    hits = ask(world, query="haircut")["business_memories"]
    assert [m["fact_key"] for m in hits] == ["prices.cut"]
    assert len(ask(world)["business_memories"]) == 2


# ------------------------------------------------------------------------- tenant isolation


def test_memories_of_another_tenant_are_invisible_and_untouchable(world: World) -> None:
    created = memory(world, fact())
    cust = memory(world, customer_fact())
    other = base(TENANT_B)  # member_a manages tenant B as well
    correction = {"content": "x", "source_kind": "user_stated"}
    for mid in (created["id"], cust["id"]):
        assert send(world, "GET", f"{other}/memories/{mid}", "member_a").status_code == 404
        assert send(world, "POST", f"{other}/memories/{mid}/archive", "member_a").status_code == 404
        assert (
            send(
                world, "POST", f"{other}/memories/{mid}/correct", "member_a", correction
            ).status_code
            == 404
        )
    assert send(world, "GET", f"{other}/memories", "member_a").json() == []
    context = ask(world, "member_a", TENANT_B, subject_ref="cust-1", query="email")
    assert context["business_memories"] == [] and context["customer_memories"] == []
    assert (
        send(world, "GET", f"{base(TENANT_A)}/memories/{created['id']}", "owner_a").json()["status"]
        == "active"
    )


def test_the_same_subject_name_in_two_tenants_is_two_subjects(world: World) -> None:
    memory(world, customer_fact("shared-id", content="Tenant A secret"))
    memory(world, customer_fact("shared-id", content="Tenant B note"), "member_a", TENANT_B)
    a = ask(world, subject_ref="shared-id")["customer_memories"]
    b = ask(world, "member_a", TENANT_B, subject_ref="shared-id")["customer_memories"]
    assert [m["content"] for m in a] == ["Tenant A secret"]
    assert [m["content"] for m in b] == ["Tenant B note"]


# ------------------------------------------------------------------------- authorization


def test_every_route_requires_authentication(world: World) -> None:
    mid, cid = memory(world, fact())["id"], conversation(world)
    correction = {"content": "x", "source_kind": "user_stated"}
    message = {"role": "customer", "content": "x"}
    routes: list[tuple[str, str, Any]] = [
        ("POST", "/memories", fact()),
        ("GET", "/memories", None),
        ("GET", f"/memories/{mid}", None),
        ("POST", f"/memories/{mid}/correct", correction),
        ("POST", f"/memories/{mid}/archive", None),
        ("DELETE", f"/memories/{mid}", None),
        ("POST", "/conversations", {}),
        ("GET", "/conversations", None),
        ("GET", f"/conversations/{cid}", None),
        ("DELETE", f"/conversations/{cid}", None),
        ("POST", f"/conversations/{cid}/messages", message),
        ("GET", f"/conversations/{cid}/messages", None),
        ("PUT", f"/conversations/{cid}/summary", {}),
        ("GET", f"/conversations/{cid}/summary", None),
        ("POST", "/context", {}),
    ]
    for method, path, body in routes:
        assert send(world, method, f"{base(TENANT_A)}{path}", None, body).status_code == 401, (
            method,
            path,
        )


def test_a_viewer_reads_business_memory_only(world: World) -> None:
    business, cust = memory(world, fact()), memory(world, customer_fact())
    cid = conversation(world, subject_ref="cust-1")
    say(world, cid, "my private message")
    root = base(TENANT_A)
    assert send(world, "GET", f"{root}/memories/{business['id']}", "viewer_a").status_code == 200
    assert (
        send(world, "GET", f"{root}/memories/{cust['id']}", "viewer_a").status_code == 404
    )  # hidden
    assert (
        send(world, "GET", f"{root}/memories", "viewer_a", category="business").status_code == 200
    )
    assert send(world, "GET", f"{root}/memories", "viewer_a").status_code == 403
    assert (
        send(world, "GET", f"{root}/memories", "viewer_a", category="customer").status_code == 403
    )
    for path in (
        "/conversations",
        f"/conversations/{cid}",
        f"/conversations/{cid}/messages",
        f"/conversations/{cid}/summary",
    ):
        assert send(world, "GET", f"{root}{path}", "viewer_a").status_code == 403, path
    context = ask(world, "viewer_a", conversation_id=cid, subject_ref="cust-1")
    assert len(context["business_memories"]) == 1
    assert (
        context["customer_memories"]
        == context["recent_messages"]
        == context["relevant_messages"]
        == []
    )
    assert context["summary"] is None


def test_a_viewer_cannot_change_anything(world: World) -> None:
    mid, cid = memory(world, fact())["id"], conversation(world)
    correction = {"content": "x", "source_kind": "user_stated"}
    writes: list[tuple[str, str, Any]] = [
        ("POST", "/memories", fact(fact_key="other")),
        ("POST", f"/memories/{mid}/archive", None),
        ("POST", f"/memories/{mid}/correct", correction),
        ("POST", "/conversations", {}),
        ("POST", f"/conversations/{cid}/messages", {"role": "customer", "content": "x"}),
    ]
    for method, path, body in writes:
        assert (
            send(world, method, f"{base(TENANT_A)}{path}", "viewer_a", body).status_code == 403
        ), (method, path)


def test_only_owners_erase(world: World) -> None:
    mid, cid = memory(world, fact())["id"], conversation(world)
    root = base(TENANT_A)
    assert send(world, "DELETE", f"{root}/memories/{mid}", "member_a").status_code == 403
    assert send(world, "DELETE", f"{root}/conversations/{cid}", "member_a").status_code == 403
    assert send(world, "DELETE", f"{root}/memories/{mid}", "owner_a").status_code == 204
    assert send(world, "DELETE", f"{root}/conversations/{cid}", "owner_a").status_code == 204
    assert send(world, "GET", f"{root}/memories/{mid}", "owner_a").status_code == 404  # really gone
    assert send(world, "DELETE", f"{root}/memories/{mid}", "owner_a").status_code == 404


def test_outsiders_and_platform_admins_have_no_standing(world: World) -> None:
    for method, path, body in (
        ("GET", "/memories", None),
        ("POST", "/context", {}),
        ("POST", "/memories", fact()),
    ):
        for user in ("outsider", "admin"):
            assert send(world, method, f"{base(TENANT_A)}{path}", user, body).status_code == 404, (
                user,
                path,
            )


def test_without_a_repository_the_routes_answer_503() -> None:
    w = build_world()
    response = send(w, "GET", f"{base(TENANT_A)}/memories", "owner_a")
    assert response.status_code == 503 and response.json() == {"detail": "Service unavailable"}


# ------------------------------------------------------------------ conversations and messages


def test_messages_are_persisted_in_order_with_their_original_text(world: World) -> None:
    cid = conversation(world, subject_ref="cust-1", title="Booking", metadata={"channel": "chat"})
    original = "  Hello,\n  I need a table for TWO  \t"
    first = say(world, cid, original)
    second = say(world, cid, "Sure", role="staff")
    assert (first["seq"], second["seq"]) == (1, 2) and first["content"] == original  # byte for byte
    msgs = send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}/messages", "owner_a").json()
    assert [m["seq"] for m in msgs] == [1, 2] and msgs[0]["content"] == original
    assert {"id", "conversation_id", "role", "created_at"} <= set(
        msgs[0]
    ) and "tenant_id" not in msgs[0]
    meta = send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}", "owner_a").json()
    assert meta["message_count"] == 2 and meta["subject_ref"] == "cust-1"
    assert meta["metadata"] == {"channel": "chat"} and meta["last_message_at"] is not None


def test_recent_history_is_the_latest_messages_oldest_first_with_paging(world: World) -> None:
    cid = conversation(world)
    for i in range(1, 6):
        say(world, cid, f"message {i}")
    url = f"{base(TENANT_A)}/conversations/{cid}/messages"
    assert [m["seq"] for m in send(world, "GET", url, "owner_a", limit=2).json()] == [4, 5]
    assert [m["seq"] for m in send(world, "GET", url, "owner_a", limit=2, before_seq=4).json()] == [
        2,
        3,
    ]


def test_messages_cannot_be_edited_or_deleted_individually(world: World) -> None:
    cid = conversation(world)
    say(world, cid, "original")
    url = f"{base(TENANT_A)}/conversations/{cid}/messages/1"
    for method in ("PUT", "PATCH", "DELETE"):
        assert send(world, method, url, "owner_a", {"content": "forged"}).status_code in (404, 405)
    msgs = send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}/messages", "owner_a").json()
    assert msgs[0]["content"] == "original"


def test_message_rules_agent_role_blank_and_unknown_fields(world: World) -> None:
    agent = send(
        world, "POST", f"{base(TENANT_A)}/agents", "owner_a", {"name": "A", "instructions": "x"}
    ).json()["id"]
    cid = conversation(world, agent_id=agent)
    assert say(world, cid, "Hi!", role="agent", agent_id=agent)["agent_id"] == agent
    url = f"{base(TENANT_A)}/conversations/{cid}/messages"
    not_agent = {"role": "customer", "content": "x", "agent_id": agent}
    assert send(world, "POST", url, "owner_a", not_agent).status_code == 422
    unknown = {"role": "agent", "content": "x", "agent_id": str(uuid4())}
    assert send(world, "POST", url, "owner_a", unknown).status_code == 404
    bad_bodies = (
        {"role": "customer", "content": "   "},
        {"role": "robot", "content": "x"},
        {"role": "customer", "content": "x", "tenant_id": str(TENANT_B)},
        {"role": "customer", "content": "x" * 16001},
    )
    for bad in bad_bodies:
        assert send(world, "POST", url, "owner_a", bad).status_code == 422
    assert len(send(world, "GET", url, "owner_a").json()) == 1


def test_a_conversation_may_only_name_an_agent_of_its_own_tenant(world: World) -> None:
    other_agent = send(
        world, "POST", f"{base(TENANT_B)}/agents", "member_a", {"name": "B", "instructions": "x"}
    ).json()["id"]
    url = f"{base(TENANT_A)}/conversations"
    assert send(world, "POST", url, "owner_a", {"agent_id": other_agent}).status_code == 404
    assert send(world, "POST", url, "owner_a", {"agent_id": str(uuid4())}).status_code == 404
    assert send(world, "POST", url, "owner_a", {"metadata": {"x": "y" * 5000}}).status_code == 422


def test_conversations_of_another_tenant_or_subject_are_not_reachable(world: World) -> None:
    cid = conversation(world, subject_ref="cust-1")
    say(world, cid, "secret")
    other = base(TENANT_B)
    summary = {"content": "x", "source_message_ids": [str(uuid4())]}
    assert send(world, "GET", f"{other}/conversations/{cid}", "member_a").status_code == 404
    assert (
        send(world, "GET", f"{other}/conversations/{cid}/messages", "member_a").status_code == 404
    )
    post = send(
        world,
        "POST",
        f"{other}/conversations/{cid}/messages",
        "member_a",
        {"role": "customer", "content": "x"},
    )
    assert post.status_code == 404
    assert (
        send(world, "PUT", f"{other}/conversations/{cid}/summary", "member_a", summary).status_code
        == 404
    )
    assert (
        send(world, "DELETE", f"{other}/conversations/{cid}", "viewer_a").status_code == 404
    )  # even an owner of B
    assert send(world, "GET", f"{other}/conversations", "member_a").json() == []
    mine = send(
        world, "GET", f"{base(TENANT_A)}/conversations", "owner_a", subject_ref="cust-2"
    ).json()
    assert mine == []  # another subject's filter finds nothing


def test_deleting_a_conversation_removes_its_messages_and_summary(world: World) -> None:
    cid = conversation(world)
    m = say(world, cid, "to be erased")
    summary = {"content": "s", "source_message_ids": [m["id"]]}
    send(world, "PUT", f"{base(TENANT_A)}/conversations/{cid}/summary", "owner_a", summary)
    assert (
        send(world, "DELETE", f"{base(TENANT_A)}/conversations/{cid}", "owner_a").status_code == 204
    )
    for path in ("", "/messages", "/summary"):
        assert (
            send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}{path}", "owner_a").status_code
            == 404
        )
    assert ask(world, subject_ref="cust-1", query="erased")["relevant_messages"] == []


# ------------------------------------------------------------------------------ summaries


def test_a_summary_cites_its_messages_and_is_never_a_fact(world: World) -> None:
    cid = conversation(world)
    m1, m2 = say(world, cid, "I prefer mornings"), say(world, cid, "And no mondays")
    url = f"{base(TENANT_A)}/conversations/{cid}/summary"
    ids = [m1["id"], m2["id"]]
    put = send(
        world,
        "PUT",
        url,
        "member_a",
        {"content": "Prefers mornings, not mondays", "source_message_ids": ids},
    )
    assert put.status_code == 200
    body = put.json()
    assert body["kind"] == "summary" and body["verified"] is False and body["revision"] == 1
    assert body["source_message_ids"] == ids
    assert send(world, "GET", url, "owner_a").json() == body
    assert (
        send(world, "GET", f"{base(TENANT_A)}/memories", "owner_a").json() == []
    )  # nothing became a fact
    msgs = send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}/messages", "owner_a").json()
    assert [m["content"] for m in msgs] == [
        "I prefer mornings",
        "And no mondays",
    ]  # originals untouched


def test_a_summary_can_be_regenerated_and_keeps_pointing_at_the_originals(world: World) -> None:
    cid = conversation(world)
    m1, m2 = say(world, cid, "one"), say(world, cid, "two")
    url = f"{base(TENANT_A)}/conversations/{cid}/summary"
    send(world, "PUT", url, "owner_a", {"content": "first", "source_message_ids": [m1["id"]]})
    better = {"content": "better", "source_message_ids": [m1["id"], m2["id"]]}
    again = send(world, "PUT", url, "owner_a", better).json()
    assert (
        again["revision"] == 2
        and again["content"] == "better"
        and len(again["source_message_ids"]) == 2
    )
    assert (
        len(send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}/messages", "owner_a").json())
        == 2
    )


def test_a_summary_may_not_cite_messages_it_cannot_see(world: World) -> None:
    cid, other = conversation(world), conversation(world)
    mine = say(world, cid, "mine")
    theirs = say(world, other, "another conversation")
    url = f"{base(TENANT_A)}/conversations/{cid}/summary"
    for ids in ([theirs["id"]], [mine["id"], str(uuid4())], [mine["id"], theirs["id"]]):
        bad = send(world, "PUT", url, "owner_a", {"content": "x", "source_message_ids": ids})
        assert bad.status_code == 422 and bad.json() == {"detail": "Invalid reference"}
    invalid = (
        {"content": "x", "source_message_ids": []},
        {"content": "x", "source_message_ids": [mine["id"], mine["id"]]},
        {"content": "x"},
    )
    for body in invalid:
        assert send(world, "PUT", url, "owner_a", body).status_code == 422
    assert send(world, "GET", url, "owner_a").status_code == 404  # nothing was stored


# ---------------------------------------------------------------------------------- context


def test_context_is_structured_by_kind_with_recent_history_first(world: World) -> None:
    memory(world, fact(content="We open at nine"))
    memory(world, customer_fact(content="Prefers email"))
    cid = conversation(world, subject_ref="cust-1")
    for i in range(1, 5):
        say(world, cid, f"turn {i}")
    first = send(world, "GET", f"{base(TENANT_A)}/conversations/{cid}/messages", "owner_a").json()[
        0
    ]
    summary = {"content": "chat so far", "source_message_ids": [first["id"]]}
    send(world, "PUT", f"{base(TENANT_A)}/conversations/{cid}/summary", "owner_a", summary)
    context = ask(world, conversation_id=cid, recent_limit=3)
    assert set(context) == {
        "recent_messages",
        "business_memories",
        "customer_memories",
        "relevant_messages",
        "conflicts",
        "summary",
    }
    assert [m["content"] for m in context["recent_messages"]] == ["turn 2", "turn 3", "turn 4"]
    assert [m["content"] for m in context["business_memories"]] == ["We open at nine"]
    assert [m["content"] for m in context["customer_memories"]] == [
        "Prefers email"
    ]  # subject from the conversation
    assert context["summary"]["verified"] is False and context["summary"]["kind"] == "summary"
    assert "tenant_id" not in str(context)


def test_relevant_history_comes_from_the_same_subjects_other_conversations_only(
    world: World,
) -> None:
    old = conversation(world, subject_ref="cust-1")
    say(world, old, "I am allergic to peanuts")
    stranger = conversation(world, subject_ref="cust-2")
    say(world, stranger, "I love peanuts")
    elsewhere = conversation(world, "member_a", TENANT_B, subject_ref="cust-1")
    say(world, elsewhere, "peanuts in another tenant", "customer", "member_a", TENANT_B)
    current = conversation(world, subject_ref="cust-1")
    say(world, current, "Any peanuts in the cake?")
    context = ask(world, conversation_id=current, query="peanuts")
    assert [m["content"] for m in context["relevant_messages"]] == ["I am allergic to peanuts"]
    assert [m["content"] for m in context["recent_messages"]] == [
        "Any peanuts in the cake?"
    ]  # not repeated
    assert ask(world, query="peanuts")["relevant_messages"] == []  # no subject, no history search
    assert (
        ask(world, subject_ref="cust-1", query="peanuts", history_limit=0)["relevant_messages"]
        == []
    )


def test_context_for_another_subjects_conversation_is_not_found(world: World) -> None:
    cid = conversation(world, subject_ref="cust-1")
    url = f"{base(TENANT_A)}/context"
    mismatch = {"conversation_id": cid, "subject_ref": "cust-2"}
    assert send(world, "POST", url, "owner_a", mismatch).status_code == 404
    assert send(world, "POST", url, "owner_a", {"conversation_id": str(uuid4())}).status_code == 404


def test_context_does_not_depend_on_which_agent_asks_but_the_agent_must_exist(world: World) -> None:
    memory(world, fact())
    a1 = send(
        world, "POST", f"{base(TENANT_A)}/agents", "owner_a", {"name": "A1", "instructions": "x"}
    ).json()["id"]
    a2 = send(
        world, "POST", f"{base(TENANT_A)}/agents", "owner_a", {"name": "A2", "instructions": "x"}
    ).json()["id"]
    assert ask(world, agent_id=a1) == ask(world, agent_id=a2) == ask(world)
    foreign = send(
        world, "POST", f"{base(TENANT_B)}/agents", "member_a", {"name": "B", "instructions": "x"}
    ).json()["id"]
    assert (
        send(
            world, "POST", f"{base(TENANT_A)}/context", "owner_a", {"agent_id": foreign}
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "body",
    [
        {"recent_limit": 0},
        {"recent_limit": 51},
        {"history_limit": 21},
        {"query": "  "},
        {"subject_ref": "no spaces"},
        {"tenant_id": str(TENANT_B)},
    ],
)
def test_context_requests_are_validated(world: World, body: dict[str, Any]) -> None:
    assert send(world, "POST", f"{base(TENANT_A)}/context", "owner_a", body).status_code == 422
