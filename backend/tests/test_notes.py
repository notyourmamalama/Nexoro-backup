"""The notes page (S9-T06): finding, paging, the password check, and that a stopped note never
reaches an agent again."""

from uuid import UUID

import pytest

from app.api.client.memory import get_memory_repository
from app.core.security.contracts import TenantRole
from app.knowledge.repository import InMemoryRepository as InMemoryKnowledge
from app.knowledge.retrieval import ContextBuilder
from tests.rbac_support import TENANT_A, World
from tests.test_memory import base, clock, fact, memory, send, world  # noqa: F401
from tests.test_tasks import principal

NOTES = f"{base(TENANT_A)}/memories"


def note(w: World, text: str) -> dict[str, object]:
    return memory(w, fact(content=text, fact_key=None))


def listed(w: World, **how: object) -> list[str]:
    answer = send(w, "GET", NOTES, "member_a", **how)
    assert answer.status_code == 200, answer.text
    return [m["content"] for m in answer.json()]


def test_notes_are_found_by_part_of_a_word_or_by_their_words(world: World) -> None:  # noqa: F811
    note(world, "Haircut costs 40 EUR, 50% for children")
    note(world, "Closed on 24 December")
    assert listed(world, q="AIRCU") == ["Haircut costs 40 EUR, 50% for children"]
    assert listed(world, q="december closed") == ["Closed on 24 December"]
    assert listed(world, q="0%") == ["Haircut costs 40 EUR, 50% for children"]
    assert listed(world, q="sunday") == []
    assert len(listed(world, q=" ")) == 2


def test_the_pages_have_no_gap_and_no_double(world: World) -> None:  # noqa: F811
    for n in range(5):
        note(world, f"Note {n}")
    everything = listed(world)
    paged: list[str] = []
    after: dict[str, object] = {}
    while page := send(world, "GET", NOTES, "member_a", limit=2, **after).json():
        paged += [m["content"] for m in page]
        after = {"before": page[-1]["created_at"], "before_id": page[-1]["id"]}
    assert paged == everything and len(paged) == 5


SECRET = "The password: hunter2hunter2"


def test_a_note_that_looks_like_a_password_is_refused(world: World) -> None:  # noqa: F811
    refused = send(world, "POST", NOTES, "member_a", fact(content=SECRET, fact_key=None))
    assert (refused.status_code, refused.json()["detail"]) == (422, "looks_like_secret")
    kept = note(world, "Closed on 24 December")
    body = {"content": SECRET, "source_kind": "user_stated"}
    corrected = send(world, "POST", f"{NOTES}/{kept['id']}/correct", "member_a", body)
    assert (corrected.status_code, corrected.json()["detail"]) == (422, "looks_like_secret")
    assert listed(world) == ["Closed on 24 December"]


@pytest.mark.parametrize("how", ["archive", "correct"])
def test_an_agent_is_not_given_a_note_after_it_is_stopped(
    world: World,  # noqa: F811
    how: str,
) -> None:
    made = note(world, "Haircut costs 40 EUR")
    repository = world.app.dependency_overrides[get_memory_repository]()
    context = ContextBuilder(repository, InMemoryKnowledge())
    agent = principal(TENANT_A, TenantRole.MEMBER)

    def given() -> list[str]:
        found = context.build(agent, "What is a haircut?")
        return [i.text for i in (*found.facts, *found.unverified)]

    assert given() == ["Haircut costs 40 EUR"]
    body = {"content": "Haircut costs 45 EUR", "source_kind": "user_stated"}
    done = send(
        world, "POST", f"{NOTES}/{UUID(str(made['id']))}/{how}", "member_a",
        body if how == "correct" else None,
    )  # fmt: skip
    assert done.status_code < 300
    assert given() == (["Haircut costs 45 EUR"] if how == "correct" else [])
