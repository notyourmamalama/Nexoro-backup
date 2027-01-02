"""What a chat is called, and the list of chats over HTTP (S9-T04). SQL: ``test_pg_chats``."""

from uuid import uuid4

import pytest

from app.memory.names import chat_name
from tests.test_memory import TENANT_A, TENANT_B, World, base, clock, say, send, world  # noqa: F401

CHATS = f"{base(TENANT_A)}/conversations"


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("What does a haircut cost?", "What does a haircut cost?"),
        ("\n  \n--\nHello   there\nsecond line", "Hello there"),
        ("a" * 60, "a" * 60),
        ("a" * 61, "a" * 60 + "…"),
        ("word " * 11 + "abcde tail", "word " * 11 + "abcde…"),  # a word that ends at 60 stays
        ("word " * 11 + "abcdef tail", ("word " * 11).strip() + "…"),
        ("Hello\u202e\u200b world\x07", "Hello world"),
        (" \n\t ", None),
        ("?!", None),
    ],
)
def test_a_name_is_the_first_line_cut_at_a_whole_word(text: str, name: str | None) -> None:
    assert chat_name(text) == name


def make(world: World, title: str | None = None, text: str | None = "Hello") -> str:  # noqa: F811
    body = {} if title is None else {"title": title}
    made = send(world, "POST", CHATS, "member_a", body)
    assert made.status_code == 201
    if text is not None:
        say(world, made.json()["id"], text)
    return str(made.json()["id"])


def listed(world: World, **params: str) -> list[str]:  # noqa: F811
    found = send(world, "GET", CHATS, "member_a", **params)
    assert found.status_code == 200, found.text
    return [c["id"] for c in found.json()]


def test_the_list_leaves_out_empty_chats_and_finds_names_and_words(world: World) -> None:  # noqa: F811
    prices = make(world, "Price list")
    hours = make(world, "Hours", "When do you open on Sunday?")
    make(world, "Price of nothing", None)
    assert set(listed(world)) == {prices, hours}
    assert listed(world, q="PRICE") == [prices]
    assert listed(world, q="sunday") == [hours]
    assert listed(world, before="2020-01-01T00:00:00Z") == []
    for bad in ({"before": "yesterday"}, {"before": "2026-01-01T00:00:00"}, {"q": "\x00"}):
        assert send(world, "GET", CHATS, "member_a", **bad).status_code == 422


def test_members_rename_and_only_owners_delete(world: World) -> None:  # noqa: F811
    chat = f"{CHATS}/{make(world, 'Old')}"
    done = send(world, "PATCH", chat, "member_a", {"title": "  New name "})
    assert done.status_code == 200 and done.json()["title"] == "New name"
    for bad in ("", "   ", "x" * 81, "a\nb", "a\u202eb", "!!"):
        assert send(world, "PATCH", chat, "member_a", {"title": bad}).status_code == 422
    assert send(world, "PATCH", chat, "viewer_a", {"title": "No"}).status_code == 403
    assert (
        send(world, "PATCH", f"{CHATS}/{uuid4()}", "member_a", {"title": "No"}).status_code == 404
    )
    other = f"{base(TENANT_B)}/conversations/{chat.rsplit('/', 1)[1]}"
    assert send(world, "PATCH", other, "member_a", {"title": "No"}).status_code == 404
    assert send(world, "DELETE", chat, "member_a").status_code == 403
    assert send(world, "GET", chat, "member_a").json()["title"] == "New name"
