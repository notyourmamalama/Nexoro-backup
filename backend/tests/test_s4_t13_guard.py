# ruff: noqa: E501, S101
"""S4-T13 live-test guard, offline: a scripted provider transport and synthetic stored evidence. No database, no
network, no model, no mailbox."""

import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.connectors.http import HttpResponse
from app.connectors.provider import ProviderError
from tools import s4_t13_guard as g13

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
CH = g13.CHANNEL_ID
HOST = g13.HOST
SUBJECT, TEXT = "Re: S4T13-B approve test", "Thank you. We will reply shortly."
OWNER = next(iter(g13.HUMAN_APPROVERS))
SERVICE = "00000000-0000-4000-8000-0000000005a1"


def evidence(**over: Any) -> g13.Evidence:
    base = g13.Evidence(
        proposal_id="p-b",
        tenant_id=g13.TENANT,
        channel_address=g13.CHANNEL_ADDRESS,
        proposal_status="approved",
        message_id=None,
        approval_status="consumed",
        approved_by=OWNER,
        requested_by=SERVICE,
        approver_role="owner",
        decided_at=NOW - timedelta(minutes=5),
        consumed_at=NOW - timedelta(seconds=1),
        expires_at=NOW + timedelta(hours=23),
        payload_digest="d" * 64,
        proposal_to=(g13.RECIPIENT,),
        proposal_subject=SUBJECT,
        proposal_text=TEXT,
        approved_to=(g13.RECIPIENT,),
        approved_subject=SUBJECT,
        approved_text=TEXT,
    )
    return replace(base, **over)


class Source:
    def __init__(self, *found: g13.Evidence, boom: bool = False) -> None:
        self.found, self.boom, self.calls = list(found), boom, 0

    def find(self, content_hash: str) -> list[g13.Evidence]:
        self.calls += 1
        if self.boom:
            raise RuntimeError("database unavailable")
        return [
            e
            for e in self.found
            if g13.content_hash(e.approved_to, e.approved_subject, e.approved_text) == content_hash
        ]


class Inner:
    """The provider transport behind the guard: records what actually left the process."""

    def __init__(self, status: int = 202, error: Exception | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.status, self.error = status, error

    def request(self, method: str, url: str, **kw: Any) -> HttpResponse:
        self.sent.append((method, url))
        if self.error is not None:
            raise self.error
        return HttpResponse(
            self.status, json.dumps({"id": "msg_1", "thread_id": "th_1", "status": "sent"}).encode()
        )

    def sends(self) -> list[tuple[str, str]]:
        return [s for s in self.sent if s[1].endswith("/mail/send")]


class Rig:
    def __init__(
        self,
        tmp: Path,
        *found: g13.Evidence,
        inner: Inner | None = None,
        authorize: bool = True,
        boom: bool = False,
    ) -> None:
        self.log = tmp / "guard.jsonl"
        self.source = Source(*found, boom=boom)
        self.guard = g13.Guard13(self.log, self.source, now=lambda: NOW)
        self.inner = inner or Inner()
        self.transport = g13.GuardedTransport(self.inner, self.guard)
        if authorize and found:
            g13.authorize_send(self.log, found[0].proposal_id, found[0].payload_digest)

    def post(self, path: str, body: dict[str, Any], **kw: Any) -> HttpResponse:
        return self.transport.request(
            "POST",
            f"{HOST}{path}",
            body=json.dumps(body).encode(),
            headers={"idempotency-key": "nx-abc"},
            **kw,
        )

    def draft(self, to: str = g13.RECIPIENT, channel: str = CH) -> HttpResponse:
        return self.post(
            f"/identities/{channel}/mail/drafts", {"to": [to], "subject": "Re: x", "text": "t"}
        )

    def send(
        self, to: str = g13.RECIPIENT, channel: str = CH, subject: str = SUBJECT, text: str = TEXT
    ) -> HttpResponse:
        return self.post(
            f"/identities/{channel}/mail/send", {"to": [to], "subject": subject, "text": text}
        )

    def both_drafts(self) -> None:
        self.draft()
        self.draft()

    def trips(self) -> list[str]:
        return g13.summarize(self.log)["trips"]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path, evidence())


def test_the_two_authorized_drafts_are_allowed_and_a_draft_alone_never_authorizes_a_send(
    tmp_path: Path,
) -> None:
    r = Rig(tmp_path, authorize=False)
    assert r.draft().status == 202 and r.draft().status == 202
    assert len([s for s in r.inner.sent if s[1].endswith("/mail/drafts")]) == 2
    with pytest.raises(ProviderError):
        r.send()  # two drafts and no approval, no authorization: nothing leaves
    assert r.inner.sends() == [] and r.trips()


def test_a_wrong_channel_or_recipient_is_rejected_and_nothing_leaves(rig: Rig) -> None:
    with pytest.raises(ProviderError):
        rig.draft(channel="other-identity")
    assert rig.inner.sent == [] and rig.trips()
    for later in (rig.draft, rig.send):
        with pytest.raises(ProviderError):
            later()  # a tripped guard refuses every later request
    assert rig.inner.sent == []


def test_a_wrong_recipient_cannot_be_drafted_or_sent(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence())
    with pytest.raises(ProviderError):
        r.draft(to="someone.else@example.com")
    assert r.inner.sent == []
    (tmp_path / "2").mkdir()
    r2 = Rig(tmp_path / "2", evidence())
    r2.both_drafts()
    with pytest.raises(ProviderError):
        r2.send(to="someone.else@example.com")
    assert r2.inner.sends() == []


def test_a_third_draft_is_rejected(rig: Rig) -> None:
    rig.both_drafts()
    with pytest.raises(ProviderError):
        rig.draft()
    assert len(rig.inner.sent) == 2 and any(
        "third_draft" in t or "draft_limit" in t for t in rig.trips()
    )


def test_the_correct_human_approval_is_eligible_and_the_send_is_allowed_exactly_once(
    rig: Rig,
) -> None:
    rig.both_drafts()
    assert rig.send().status == 202
    assert len(rig.inner.sends()) == 1 and rig.guard.claim_path.exists()
    with pytest.raises(ProviderError):
        rig.send()  # a duplicate is refused ...
    assert len(rig.inner.sends()) == 1
    assert g13.summarize(rig.log)["sends"] == 1 and rig.trips()  # ... and recorded


@pytest.mark.parametrize(
    "name,change",
    [
        ("no approval row", None),
        ("rejected proposal", {"approval_status": "rejected", "proposal_status": "rejected"}),
        ("expired approval", {"approval_status": "expired"}),
        (
            "approval lapsed before use",
            {
                "approval_status": "approved",
                "consumed_at": None,
                "expires_at": NOW - timedelta(seconds=1),
            },
        ),
        (
            "consumed after expiry",
            {"consumed_at": NOW + timedelta(hours=30), "expires_at": NOW + timedelta(hours=23)},
        ),
        ("revoked approval", {"approval_status": "revoked"}),
        (
            "pending approval",
            {
                "approval_status": "pending",
                "approved_by": None,
                "decided_at": None,
                "consumed_at": None,
            },
        ),
        ("approved by the service identity", {"approved_by": SERVICE, "approver_role": "viewer"}),
        ("approved by a non-owner member", {"approver_role": "member"}),
        (
            "approved by someone who is not the authorized human",
            {"approved_by": "11111111-1111-4111-8111-111111111111"},
        ),
        ("self-approved by the requester", {"requested_by": OWNER}),
        ("another tenant", {"tenant_id": "00000000-0000-4000-8000-000000000999"}),
        ("another inbox", {"channel_address": "other@agent-identity.dev"}),
        ("already sent", {"proposal_status": "sent", "message_id": "msg_old"}),
        (
            "proposal content differs from the approved content",
            {"proposal_text": "Edited after approval."},
        ),
        (
            "approved text differs from the content being sent",
            {"approved_text": "Something else entirely."},
        ),
    ],
)
def test_without_a_valid_human_approval_of_exactly_this_content_nothing_is_sent(
    tmp_path: Path, name: str, change: dict[str, Any] | None
) -> None:
    r = Rig(tmp_path, *([] if change is None else [evidence(**change)]), authorize=False)
    if change is not None:
        g13.authorize_send(r.log, "p-b", "d" * 64)
    r.both_drafts()
    with pytest.raises(ProviderError):
        r.send()
    assert r.inner.sends() == [] and not r.guard.claim_path.exists(), name


def test_a_changed_content_hash_cannot_send_under_the_old_approval(rig: Rig) -> None:
    rig.both_drafts()
    with pytest.raises(ProviderError):
        rig.send(text=TEXT + " Plus an unapproved sentence.")
    assert rig.inner.sends() == []


def test_a_send_needs_the_explicit_authorization_bound_to_this_proposal(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence(), authorize=False)
    r.both_drafts()
    with pytest.raises(ProviderError):
        r.send()  # approved by a human, but the live operation was never authorized
    (tmp_path / "x").mkdir()
    r2 = Rig(tmp_path / "x", evidence(), authorize=False)
    g13.authorize_send(r2.log, "another-proposal", "d" * 64)
    r2.both_drafts()
    with pytest.raises(ProviderError):
        r2.send()
    with pytest.raises(FileExistsError):
        g13.authorize_send(r2.log, "p-b", "d" * 64)
    assert r.inner.sends() == [] and r2.inner.sends() == []


def test_a_send_before_both_drafts_exist_is_outside_the_sequence(rig: Rig) -> None:
    rig.draft()
    with pytest.raises(ProviderError):
        rig.send()
    assert rig.inner.sends() == []


def test_concurrent_send_attempts_claim_once(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence())
    r.both_drafts()
    results: list[Any] = []

    def go() -> None:
        try:
            results.append(r.send().status)
        except ProviderError as e:
            results.append(e)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(202) == 1 and len(r.inner.sends()) == 1


def test_a_second_guard_process_cannot_claim_again_because_the_claim_is_durable(
    tmp_path: Path,
) -> None:
    r = Rig(tmp_path, evidence())
    r.both_drafts()
    assert r.send().status == 202
    again = g13.Guard13(r.log, r.source, now=lambda: NOW)  # a restarted stack on the same log
    again.drafts = 2
    t2 = g13.GuardedTransport(r.inner, again)
    with pytest.raises(ProviderError):
        t2.request(
            "POST",
            f"{HOST}/identities/{CH}/mail/send",
            body=json.dumps({"to": [g13.RECIPIENT], "subject": SUBJECT, "text": TEXT}).encode(),
        )
    assert len(r.inner.sends()) == 1


def test_an_unexpected_provider_operation_is_rejected_and_trips_the_guard(rig: Rig) -> None:
    for n, (method, path) in enumerate(
        (
            ("DELETE", f"/identities/{CH}/mail/messages/m1"),
            ("PATCH", f"/identities/{CH}/mail/messages/m1"),
            ("POST", f"/identities/{CH}/mail/messages/m1/reply"),
            ("GET", "/account"),
        )
    ):
        (rig.log.parent / str(n)).mkdir()
        r = Rig(rig.log.parent / str(n), evidence())
        with pytest.raises(ProviderError):
            r.transport.request(method, f"{HOST}{path}")
        assert r.inner.sent == [] and r.trips()


def test_a_thread_read_that_would_mark_mail_read_is_refused(rig: Rig) -> None:
    ok = rig.transport.request(
        "GET", f"{HOST}/identities/{CH}/mail/threads/th1", params={"mark_read": "false"}
    )
    assert ok.status == 202
    with pytest.raises(ProviderError):
        rig.transport.request("GET", f"{HOST}/identities/{CH}/mail/threads/th1")
    assert rig.trips()


def test_a_provider_timeout_never_resets_the_claim_and_is_never_retried(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence())
    r.both_drafts()
    r.inner = Inner(error=ProviderError("timeout"))  # the provider stops answering during the send
    r.transport = g13.GuardedTransport(r.inner, r.guard)
    with pytest.raises(ProviderError):
        r.send()
    assert r.guard.claim_path.exists() and len(r.inner.sends()) == 1
    for _ in range(3):  # an executor's retry, a rerun, a manual retry
        with pytest.raises(ProviderError):
            r.send()
    assert len(r.inner.sends()) == 1
    s = g13.summarize(r.log)
    assert (
        s["sends"] == 1 and s["send_outcome"] == "unknown"
    )  # manual reconciliation, never a resend


def test_a_crash_after_provider_acceptance_still_leaves_the_claim_in_place(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence())
    r.both_drafts()
    r.guard.record = lambda **row: (
        (_ for _ in ()).throw(OSError("disk full"))
        if row.get("kind") == "http" and row.get("status") == 202 and "/send" in row.get("path", "")
        else None
    )  # type: ignore[method-assign]
    with pytest.raises(Exception):  # noqa: B017 - whatever the crash is, nothing may be resent
        r.send()
    assert r.guard.claim_path.exists() and len(r.inner.sends()) == 1
    r.guard.record = lambda **row: None  # type: ignore[method-assign]
    with pytest.raises(ProviderError):
        r.send()
    assert len(r.inner.sends()) == 1


def test_a_failing_evidence_lookup_fails_closed(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence(), boom=True)
    r.both_drafts()
    with pytest.raises(ProviderError):
        r.send()
    assert r.inner.sends() == [] and not r.guard.claim_path.exists() and r.trips()


def test_a_guard_that_cannot_write_its_log_fails_closed(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence())
    r.guard.log = tmp_path / "missing-dir" / "x.jsonl"
    with pytest.raises(ProviderError):
        r.draft()
    assert r.inner.sent == []


def test_ambiguous_evidence_is_not_a_send_permission(tmp_path: Path) -> None:
    r = Rig(tmp_path, evidence(), evidence(proposal_id="p-other"))
    r.both_drafts()
    with pytest.raises(ProviderError):
        r.send()
    assert r.inner.sends() == []


def test_cleanup_releases_the_patched_transport_and_leaves_claims_for_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import agentidentity

    original = agentidentity.UrllibTransport
    guard = g13.install(tmp_path / "g.jsonl", Source(), models=False)
    assert agentidentity.UrllibTransport is not original and g13.summarize(guard.log)["installed"]
    g13.uninstall()
    assert agentidentity.UrllibTransport is original
    assert not guard.claim_path.exists()  # nothing was claimed: nothing to leave behind


def test_the_model_rail_halts_after_its_ceiling_and_never_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(g13.t12, "MAX_CALLS", g13.MAX_MODEL_CALLS)  # what install() sets for a run
    monkeypatch.setattr(g13.t12, "OUTPUT_CEILING", g13.MODEL_OUTPUT_CEILING)
    from app.llm.contracts import ModelError, ModelRequest, ModelResponse, Usage

    guard = g13.Guard13(tmp_path / "g.jsonl", Source(), now=lambda: NOW)
    calls: list[int] = []

    class Model:
        name = "m"

        def complete(self, request: ModelRequest) -> ModelResponse:
            calls.append(1)
            return ModelResponse(
                text="x",
                stop_reason="end_turn",
                usage=Usage(input_tokens=1, output_tokens=1500),
                model="m",
            )

    rail = g13.TokenGuard(Model(), guard)  # type: ignore[arg-type]
    req = ModelRequest(
        model="nano", system="s", turns=(), tools=(), max_tokens=1500, tenant_id=g13.TENANT
    )  # type: ignore[arg-type]
    for _ in range(4):
        rail.complete(req)
    with pytest.raises(ModelError):
        rail.complete(req)
    assert len(calls) == 4 and g13.summarize(guard.log)["trips"]
