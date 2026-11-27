"""Memory models: provenance, subject and size rules (offline)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.memory.models import (
    ContextRequest,
    ConversationCreate,
    MemoryCorrect,
    MemoryCreate,
    SummaryCreate,
    SummaryOut,
    Verification,
)

BASE: dict[str, Any] = {
    "category": "business",
    "content": "Open 9 to 5",
    "source_kind": "user_stated",
}


def test_verification_is_derived_from_the_source_when_not_given() -> None:
    assert MemoryCreate(**BASE).verification is Verification.VERIFIED
    assert MemoryCreate(**{**BASE, "source_kind": "imported"}).verification is Verification.VERIFIED
    for source in ("conversation", "agent_inferred"):
        assert (
            MemoryCreate(**{**BASE, "source_kind": source}).verification is Verification.UNVERIFIED
        )


def test_an_inference_is_never_verified_but_a_person_can_confirm_a_conversation_fact() -> None:
    with pytest.raises(ValidationError):
        MemoryCreate(**{**BASE, "source_kind": "agent_inferred", "verification": "verified"})
    with pytest.raises(ValidationError):
        MemoryCorrect(content="x", source_kind="agent_inferred", verification="verified")
    confirmed = MemoryCreate(**{**BASE, "source_kind": "conversation", "verification": "verified"})
    assert confirmed.verification is Verification.VERIFIED
    assert (
        MemoryCreate(**{**BASE, "verification": "unverified"}).verification
        is Verification.UNVERIFIED
    )


def test_subject_rules_per_category() -> None:
    with pytest.raises(ValidationError):
        MemoryCreate(**{**BASE, "subject_ref": "cust-1"})
    for category in ("customer", "task"):
        with pytest.raises(ValidationError):
            MemoryCreate(**{**BASE, "category": category})
        assert (
            MemoryCreate(**{**BASE, "category": category, "subject_ref": "x-1"}).subject_ref
            == "x-1"
        )


@pytest.mark.parametrize("subject", ["", "has space", "x" * 129, "semi;colon", "new\nline", "ü"])
def test_a_subject_reference_is_a_short_plain_token(subject: str) -> None:
    with pytest.raises(ValidationError):
        MemoryCreate(**{**BASE, "category": "customer", "subject_ref": subject})


def test_expiry_must_be_a_future_aware_time() -> None:
    future = datetime.now(UTC) + timedelta(days=1)
    assert MemoryCreate(**{**BASE, "expires_at": future}).expires_at == future
    for bad in (datetime.now(UTC) - timedelta(seconds=1), datetime(2099, 1, 1)):
        with pytest.raises(ValidationError):
            MemoryCreate(**{**BASE, "expires_at": bad})


def test_unknown_fields_are_refused_so_a_body_cannot_set_tenant_or_status() -> None:
    for extra in (
        {"tenant_id": str(uuid4())},
        {"status": "archived"},
        {"created_by": str(uuid4())},
    ):
        with pytest.raises(ValidationError):
            MemoryCreate(**{**BASE, **extra})


def test_conversation_metadata_is_plain_bounded_json() -> None:
    assert (
        ConversationCreate(metadata={"channel": "chat", "n": [1, 2]}).metadata["channel"] == "chat"
    )
    for bad in ({"x": "y" * 4001}, {"x": float("nan")}):
        with pytest.raises(ValidationError):
            ConversationCreate(metadata=bad)


def test_a_summary_needs_distinct_sources_and_is_never_marked_verified() -> None:
    one = uuid4()
    with pytest.raises(ValidationError):
        SummaryCreate(content="s", source_message_ids=[])
    with pytest.raises(ValidationError):
        SummaryCreate(content="s", source_message_ids=[one, one])
    out = SummaryOut(
        conversation_id=uuid4(),
        content="s",
        source_message_ids=[one],
        revision=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    assert out.kind == "summary" and out.verified is False
    with pytest.raises(ValidationError):
        SummaryOut(**{**out.model_dump(), "verified": True})


def test_context_limits_are_bounded() -> None:
    assert ContextRequest().recent_limit == 10
    for bad in ({"recent_limit": 0}, {"memory_limit": 51}, {"history_limit": -1}, {"query": " "}):
        with pytest.raises(ValidationError):
            ContextRequest(**bad)
