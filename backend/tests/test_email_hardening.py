# ruff: noqa: E501
"""The shared email workflow, hardened: conversation threading (Gmail threadId + In-Reply-To/References,
AgentMail's reply endpoint), recoverable inbound sync (expired history, catch-up, gap marker, resume,
reconcile, retries, duplicates) and send outcomes that are never guessed (an ambiguous send is
surfaced for a person and never resent). Providers mocked at the HTTP boundary; nothing is live."""

import base64
import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from app.comms.gmail_sync import META_GAP, META_HISTORY, META_SYNCED_AT, SyncFailed
from app.comms.inbound import InboundRouter
from app.comms.replies import NOT_SENT, SEND_TOOLS, UNCERTAIN, ReplyStatus, failure_code
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError
from tests.test_connectors import MEMBER, OWNER
from tests.test_gmail_inbound import G, drain, run_reply
from tests.test_reply_workflow import ALIASES

RFC = "<CAF=abc123@mail.gmail.com>"


def arrive(g: G, mid: str = "in1", rfc: str | None = RFC, start: str | None = None) -> UUID:
    g.api.page(start or g.cursor() or "100", [g.api.message(mid, rfc=rfc)], "200", "200")
    [event_id] = g.push("200").event_ids
    InboundRouter(g.m.chan_repo, g.m.agents, g.m.tasks, ALIASES).process(g.service, event_id)
    return UUID(str(event_id))


def proposal(g: G, **arrival: Any) -> Any:
    g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    arrive(g, **arrival)
    drain(run_reply(g))
    [made] = g.m.replies.collect(g.service)
    return made


def approve_and_send(g: G, made: Any) -> None:
    g.m.replies.approve(OWNER, made.id, made.payload_digest or "")
    drain(run_reply(g))
    g.m.replies.sync(g.service)


def sends(g: G) -> list[Any]:
    return g.calls("/messages/send")


# ------------------------------------------------------------------ threading


def test_a_gmail_reply_carries_the_thread_id_and_reply_headers_of_the_original() -> None:
    g = G()
    made = proposal(g)
    [event] = g.events()
    assert (event.thread_id, event.message_id, event.event_id) == ("t-in1", RFC, "gmail:in1")
    send = g.m.tasks.get(MEMBER, made.send_task_id)
    [step] = g.m.tasks.steps(MEMBER, send.id)
    call = step.input["tool_call"]["input"]
    assert (
        call["thread_id"] == "t-in1"
        and call["in_reply_to"] == RFC
        and call["to"] == ["jane@example.com"]
    )
    approve_and_send(g, made)
    [sent] = sends(g)
    payload = json.loads(sent.content)
    assert payload["threadId"] == "t-in1"
    raw = payload["raw"]
    mime = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    assert f"In-Reply-To: {RFC}" in mime and f"References: {RFC}" in mime
    assert "Subject: Re: Hello" in mime and "To: jane@example.com" in mime
    assert g.m.replies.get_proposal(OWNER, made.id).status is ReplyStatus.SENT


def test_a_gmail_original_without_a_usable_message_id_threads_by_thread_id_only() -> None:
    g = G()
    made = proposal(g, rfc=None)  # no Message-ID header: Gmail's own id is NOT a valid In-Reply-To
    [step] = g.m.tasks.steps(MEMBER, g.m.tasks.get(MEMBER, made.send_task_id).id)
    call = step.input["tool_call"]["input"]
    assert call["thread_id"] == "t-in1" and "in_reply_to" not in call
    approve_and_send(g, made)
    raw = json.loads(sends(g)[0].content)["raw"]
    assert b"In-Reply-To" not in base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))


def test_threading_fields_cannot_inject_headers() -> None:
    g = G()
    g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    skill = g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    base = {"to": ["a@b.co"], "subject": "s", "text": "t"}
    for bad in (
        {"in_reply_to": "<a@b>\r\nBcc: evil@x.co"},
        {"in_reply_to": "no-brackets"},
        {"thread_id": "x\ny"},
    ):
        out = g.m.invoke(g.connection, g.agent, skill, SEND_TOOLS["gmail"], {**base, **bad})
        assert (
            out.execution.status.value == "failed" and out.execution.error_code == "invalid_input"
        )
    assert sends(g) == []


# ------------------------------------------------------------------ inbound recovery


def test_expired_history_is_caught_up_from_the_last_synced_time_without_a_gap() -> None:
    g = G()
    g.m.clock.advance(hours=3)
    g.api.listing = [["old1", "old2"]]
    g.api.message("old1"), g.api.message("old2")
    result = g.push("9000")  # no history page scripted for the stored cursor: Gmail says 404
    assert result.status == "resynced" and result.gap is None and len(result.event_ids) == 2
    assert g.cursor() == "9000" and META_GAP not in g.meta() and len(g.events()) == 2
    assert [r for r in g.api.requests if "after%3A" in str(r.url) or "after:" in str(r.url)]
    again = g.sync.resume(OWNER, g.connection.id, g.m.clock.now() - timedelta(hours=5))
    assert (
        again.event_ids == [] and len(g.events()) == 2
    )  # repeating the catch-up stores nothing twice


def test_an_unrecoverable_or_partial_catch_up_is_marked_as_a_gap_until_resumed() -> None:
    g = G()
    meta = g.meta()
    del meta[META_SYNCED_AT]  # an older connection that never recorded how far it had synced
    g.set_meta(meta)
    result = g.push("9000")
    assert result.gap is not None and result.gap.startswith("expired_unrecoverable@")
    assert g.sync.state(OWNER, g.connection.id)["gap"] == result.gap  # visible, not silent
    assert g.cursor() == "9000" and g.events() == []
    g.api.listing = [["r1"], ["r2"]]
    g.api.message("r1"), g.api.message("r2")
    with pytest.raises(ConflictError):  # no known starting point: the owner must say where to start
        g.sync.resume(OWNER, g.connection.id)
    with pytest.raises(PermissionDeniedError):
        g.sync.resume(MEMBER, g.connection.id, g.m.clock.now() - timedelta(days=1))
    done = g.sync.resume(OWNER, g.connection.id, g.m.clock.now() - timedelta(days=1))
    assert (done.status, len(done.event_ids), done.gap) == ("resumed", 2, None)
    assert META_GAP not in g.meta() and g.sync.state(OWNER, g.connection.id)["gap"] is None
    assert (
        len(g.sync.resume(OWNER, g.connection.id, g.m.clock.now() - timedelta(days=1)).event_ids)
        == 0
    )  # repeatable
    big = G()
    big.m.clock.advance(hours=1)
    big.api.listing = [[f"b{i}"] for i in range(6)]  # more pages than one catch-up reads
    for i in range(6):
        big.api.message(f"b{i}")
    partial = big.push("9000")
    assert (
        partial.gap is not None
        and partial.gap.startswith("expired_partial@")
        and len(partial.event_ids) == 5
    )
    assert META_SYNCED_AT in big.meta() and big.meta()[META_GAP] == partial.gap


def test_a_failing_catch_up_changes_nothing_and_a_retry_completes_it() -> None:
    g = G()
    g.m.clock.advance(hours=2)
    g.api.listing = [["c1"]]
    g.api.message("c1")
    g.api.fail_listing = True
    with pytest.raises(SyncFailed):
        g.push("9000")
    assert g.cursor() == "100" and META_GAP not in g.meta() and g.events() == []
    g.api.fail_listing = False
    assert len(g.push("9000").event_ids) == 1 and g.cursor() == "9000"


def test_a_lost_push_is_found_by_the_periodic_reconcile_only_when_the_mailbox_is_quiet_too_long() -> (
    None
):
    g = G()
    g.api.page("100", [g.api.message("lost")], "140", "140")
    assert g.sync.reconcile_due(g.service) == 0  # synced moments ago: no poll
    assert not g.calls("/history")
    g.m.clock.advance(minutes=11)
    assert g.sync.reconcile_due(g.service) == 1  # no notification ever came; the poll found it
    assert g.cursor() == "140" and len(g.events()) == 1
    g.m.clock.advance(minutes=5)
    g.api.fail_messages = True
    assert g.sync.reconcile_due(g.service) == 0  # too soon again: nothing is called
    g.m.clock.advance(minutes=11)
    g.api.page("140", [g.api.message("next")], "150", "150")
    assert (
        g.sync.reconcile_due(g.service) == 0 and g.cursor() == "140"
    )  # the failure is swallowed, nothing moved
    g.api.fail_messages = False
    assert g.sync.reconcile_due(g.service) == 1 and g.cursor() == "150"


def test_one_message_seen_by_push_catch_up_and_reconcile_makes_exactly_one_event_and_task() -> None:
    g = G()
    arrive(g, "dup")
    g.api.listing = [["dup"]]
    g.sync.resume(OWNER, g.connection.id, g.m.clock.now() - timedelta(hours=2))
    g.m.clock.advance(minutes=11)
    g.api.page("200", [g.api.message("dup")], "210", "210")  # history lists it again, too
    g.sync.reconcile_due(g.service)
    assert len(g.events()) == 1
    tasks = [t for t in g.m.tasks.list_tasks(MEMBER, limit=20) if "inbound" in t.input]
    assert len(tasks) == 1


# ------------------------------------------------------------------ outbound outcomes


def test_a_timeout_on_send_is_uncertain_never_resent_and_resolved_by_a_person() -> None:
    g = G()
    made = proposal(g)
    g.api.send_error = True
    approve_and_send(g, made)
    stuck = g.m.replies.get_proposal(OWNER, made.id)
    assert (stuck.status, stuck.error_code, stuck.message_id) == (
        ReplyStatus.FAILED,
        UNCERTAIN,
        None,
    )
    assert len(sends(g)) == 1  # one attempt; the provider may have delivered it
    g.api.send_error = False
    for _ in range(3):  # sweeps, runners and re-collection never send it again
        drain(run_reply(g))
        g.m.replies.sync(g.service)
        g.m.replies.collect(g.service)
    assert len(sends(g)) == 1 and [p.id for p in g.m.replies.list_uncertain(OWNER)] == [made.id]
    with pytest.raises(PermissionDeniedError):
        g.m.replies.resolve(MEMBER, made.id, delivered=True)
    with pytest.raises(TenantNotFoundError):
        g.m.replies.resolve(OWNER, UUID(int=9), delivered=True)
    done = g.m.replies.resolve(OWNER, made.id, delivered=True, message_id="found-in-sent-folder")
    assert (done.status, done.error_code, done.message_id) == (
        ReplyStatus.SENT,
        None,
        "found-in-sent-folder",
    )
    assert done.sent_at is not None and g.m.replies.list_uncertain(OWNER) == []
    with pytest.raises(ConflictError):  # resolving is final
        g.m.replies.resolve(OWNER, made.id, delivered=False)
    assert len(sends(g)) == 1


def test_a_person_can_confirm_an_uncertain_send_did_not_go_out() -> None:
    g = G()
    made = proposal(g)
    g.api.send_status, g.api.send_body = 200, "<html>not json</html>"  # accepted, but unreadable
    approve_and_send(g, made)
    assert g.m.replies.get_proposal(OWNER, made.id).error_code == UNCERTAIN
    done = g.m.replies.resolve(OWNER, made.id, delivered=False)
    assert (done.status, done.error_code, done.sent_at) == (ReplyStatus.FAILED, NOT_SENT, None)
    assert len(sends(g)) == 1 and g.m.replies.list_uncertain(OWNER) == []


def test_definite_refusals_are_plain_failures_and_5xx_is_uncertain() -> None:
    for status, expected in ((403, "forbidden"), (429, "rate_limited"), (400, "bad_request")):
        g = G()
        made = proposal(g)
        g.api.send_status, g.api.send_body = status, "{}"
        approve_and_send(g, made)
        done = g.m.replies.get_proposal(OWNER, made.id)
        assert (done.status, done.error_code) == (ReplyStatus.FAILED, expected)
        with pytest.raises(ConflictError):  # only an uncertain send can be resolved
            g.m.replies.resolve(OWNER, made.id, delivered=True)
        assert len(sends(g)) == 1
    g = G()
    made = proposal(g)
    g.api.send_status, g.api.send_body = 503, "{}"
    approve_and_send(g, made)
    assert g.m.replies.get_proposal(OWNER, made.id).error_code == UNCERTAIN


def test_only_codes_that_prove_nothing_was_sent_are_definite() -> None:
    assert (
        failure_code("rate_limited") == "rate_limited"
        and failure_code("approval_rejected") == "approval_rejected"
    )
    for ambiguous in (
        "provider_unavailable",
        "bad_response",
        "provider_bad_response",
        "invalid_output",
        "provider_error",
        "lease_expired",
        "sandbox_timeout",
        None,
        "something_new",
    ):
        assert failure_code(ambiguous) == UNCERTAIN


def test_a_send_task_is_never_retried_by_the_engine() -> None:
    g = G()
    made = proposal(g)
    assert (
        g.m.tasks.get(MEMBER, made.send_task_id).max_attempts == 1
    )  # a lost lease fails it, as uncertain


# ------------------------------------------------------------------ HTTP


def test_http_uncertain_list_resolve_and_sync_state_follow_the_roles() -> None:
    from tests.test_channels_identity import Http
    from tests.test_gmail_inbound import CONFIG, Keys

    g = G()
    made = proposal(g)
    g.api.send_error = True
    approve_and_send(g, made)
    h = Http(g.m)
    h.w.app.state.reply_repository = g.m.reply_repo
    h.w.app.state.gmail_push = (CONFIG, Keys())
    listed = h.send("GET", "/replies-uncertain", "member_a")
    assert listed.status_code == 200 and [r["id"] for r in listed.json()] == [str(made.id)]
    assert h.send("GET", "/replies-uncertain", "viewer_a").status_code == 403
    body = {"delivered": True, "message_id": "m-1"}
    assert h.send("POST", f"/replies/{made.id}/resolve", "member_a", body).status_code == 403
    assert (
        h.send("POST", f"/replies/{made.id}/resolve", "owner_a", {"delivered": "maybe"}).status_code
        == 422
    )
    resolved = h.send("POST", f"/replies/{made.id}/resolve", "owner_a", body)
    assert resolved.status_code == 200 and resolved.json()["status"] == "sent"
    assert h.send("POST", f"/replies/{made.id}/resolve", "owner_a", body).status_code == 409
    state = h.send("GET", f"/gmail/connections/{g.connection.id}/sync", "member_a")
    assert (
        state.status_code == 200
        and state.json()["gap"] is None
        and state.json()["history_cursor"] == g.cursor()
    )
    assert (
        h.send("GET", f"/gmail/connections/{g.connection.id}/sync", "viewer_a").status_code == 403
    )
    g.api.listing = [["z1"]]
    g.api.message("z1")
    assert (
        h.send("POST", f"/gmail/connections/{g.connection.id}/resume", "member_a", {}).status_code
        == 403
    )
    done = h.send("POST", f"/gmail/connections/{g.connection.id}/resume", "owner_a", {})
    assert done.status_code == 200 and done.json() == {
        "status": "resumed",
        "stored": 1,
        "gap": None,
    }
    assert META_HISTORY in g.meta()
