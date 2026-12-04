# ruff: noqa: E501, S101
"""S4-T12 live-run rails and verdict logic, offline: synthetic stored facts, a scripted provider transport and a
fake model. No database, no network, no paid model."""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from app.connectors import agentidentity
from app.connectors.http import HttpResponse
from app.connectors.provider import ProviderError
from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse, Usage
from tools import s4_t12_guard as guard_mod
from tools import s4_t12_live as live

EV, TASK, AGENT, CH, THREAD, MSG, DRAFT = "e1", "t1", "a1", "c1", "th", "msg_1", "draft_1"
BODY = "Hello Jane, thank you for ORCHID-4471. We will confirm the delivery date once the team has checked the order and we will write to you again soon."
SENDER = "jane@example.com"
SHA = hashlib.sha256(BODY.encode()).hexdigest()
BEFORE = {
    "tasks": 6,
    "events": 1,
    "drafts": 1,
    "usage": 24,
    "executions": 2,
    "uncertain": 0,
    "sends": 0,
}
AFTER = {**BEFORE, "tasks": 7, "events": 2, "drafts": 2, "usage": 28, "executions": 3}


def usage(cat: str, qty: int) -> dict[str, Any]:
    return {
        "category": cat,
        "quantity": qty,
        "tenant_id": live.TENANT,
        "task_id": TASK,
        "agent_id": AGENT,
        "provider": "nvidia",
        "resource_id": "nvidia/m",
        "provenance": {"alias": "nano"},
    }


def snap() -> dict[str, Any]:
    return {
        "event": {
            "id": EV,
            "channel_id": CH,
            "thread_id": THREAD,
            "sender": SENDER,
            "subject": "Order ORCHID-4471",
            "message_id": MSG,
        },
        "task": {
            "id": TASK,
            "idempotency_key": f"email-draft:{EV}",
            "agent_id": AGENT,
            "status": "completed",
            "attempts": 1,
            "error_code": None,
            "input": {
                "inbound": {"event_id": EV},
                "intended_agent_id": AGENT,
                "intended_tier": "nano",
            },
        },
        "agent_id": AGENT,
        "created_pending": True,
        "step_output": {"text": "drafted"},
        "executions": [
            {"tool_id": live.DRAFT_TOOL, "status": "succeeded", "task_id": TASK, "agent_id": AGENT}
        ],
        "usage": [usage("model_input_tokens", 900), usage("model_output_tokens", 190)],
        "ledger": {
            "state": "created",
            "provider_draft_id": DRAFT,
            "source": "task",
            "event_id": EV,
            "task_id": TASK,
            "channel_id": CH,
            "agent_id": AGENT,
            "thread_id": THREAD,
        },
        "ledger_rows_for_event": 1,
    }


def post() -> dict[str, Any]:
    return {
        "method": "POST",
        "path": "/identities/{inbox}/mail/drafts",
        "status": 201,
        "sent": {"to": [SENDER], "in_reply_to_message_id": MSG, "text_sha256": SHA},
    }


def guard() -> dict[str, Any]:
    return {
        "installed": True,
        "trips": [],
        "gets": 5,
        "list_states": [],
        "thread_states": [],
        "http": [{"method": "GET", "path": "/events", "status": 200}, post()],
        "posts": [post()],
        "models": [
            {"model": "nvidia/m", "input_tokens": 500, "output_tokens": 120},
            {"model": "nvidia/m", "input_tokens": 400, "output_tokens": 70},
        ],
    }


def thread() -> dict[str, Any]:
    return {
        "messages": [
            {"id": MSG, "thread_id": THREAD, "direction": "inbound", "status": "received"},
            {
                "id": DRAFT,
                "thread_id": THREAD,
                "direction": "outbound",
                "status": "draft",
                "to": [{"address": SENDER}],
                "subject": "Re: Order ORCHID-4471",
                "text_body": BODY,
            },
        ]
    }


def failed(
    s: dict[str, Any] | None = None,
    g: dict[str, Any] | None = None,
    t: dict[str, Any] | None = None,
    after: dict[str, int] = AFTER,
) -> list[str]:
    checks = live.evaluate(
        s or snap(), BEFORE, after, ["ORCHID-4471"], g or guard(), t if t is not None else thread()
    )
    return [c.name for c in checks if not c.ok]


def test_a_complete_real_run_passes_every_check() -> None:
    assert failed() == []


def test_each_wrong_outcome_is_reported_not_hidden() -> None:
    s = snap()
    s["task"]["status"] = "failed"
    assert any("completed" in n for n in failed(s))
    s = snap()
    s["ledger"]["source"] = "reconciled"
    assert any(
        "ledger row created by this task" in n for n in failed(s)
    )  # a historic row cannot prove this run
    s = snap()
    s["usage"][0]["provider"] = "scripted"
    assert any("real NIM route" in n for n in failed(s))
    s = snap()
    s["executions"].append(
        {"tool_id": live.SEND_TOOL, "status": "succeeded", "task_id": TASK, "agent_id": AGENT}
    )
    assert any("other tool" in n for n in failed(s))
    assert any("zero send" in n for n in failed(after={**AFTER, "sends": 1}))
    s = snap()
    s["ledger_rows_for_event"] = 2
    assert any("exactly one ledger row" in n for n in failed(s))


def test_the_draft_is_judged_on_what_the_provider_returned_not_on_the_models_summary() -> None:
    t = thread()
    t["messages"][1]["text_body"] = "Thanks for your email. We will reply."
    names = failed(t=t)
    assert any("real reply" in n for n in names) and any(
        "equals the body that was sent" in n for n in names
    )
    assert any(
        "body read back" in n for n in failed(t={"messages": []})
    )  # an unreadable body is unproven, never a pass
    t = thread()
    t["messages"][1]["to"] = [{"address": "someone@else.com"}]
    assert any("recipient" in n for n in failed(t=t))
    t = thread()
    t["messages"][1]["thread_id"] = "other"
    assert any("inbound thread" in n for n in failed(t=t))
    t = thread()
    t["messages"].append(
        {"id": "x", "direction": "outbound", "status": "sent", "thread_id": THREAD}
    )
    assert any("nothing was sent" in n for n in failed(t=t))
    t = thread()
    t["messages"].append(
        {"id": "d2", "direction": "outbound", "status": "draft", "thread_id": THREAD}
    )
    assert any("exactly one draft" in n for n in failed(t=t))
    g = guard()
    g["posts"][0]["sent"]["in_reply_to_message_id"] = "wrong"
    assert any("reply target" in n for n in failed(g=g))


def test_the_request_and_token_evidence_must_agree_and_stay_inside_the_ceilings() -> None:
    g = guard()
    g["trips"] = ["get_limit: GET messages"]
    assert any("never tripped" in n for n in failed(g=g))
    g = guard()
    g["gets"] = 15
    assert any("within 14" in n for n in failed(g=g))
    g = guard()
    g["models"][1]["output_tokens"] = 3000
    assert any("3,000 ceiling" in n for n in failed(g=g)) and any(
        "equal the usage rows" in n for n in failed(g=g)
    )
    g = guard()
    g["models"].append({"model": "nvidia/m", "error": "provider_unavailable"})
    assert any("none failed" in n for n in failed(g=g))
    g = guard()
    g["http"].append({"method": "DELETE", "path": "/x", "status": 200})
    assert any("only allowed requests" in n for n in failed(g=g))


def test_read_state_uses_the_listing_as_baseline_and_says_when_it_cannot_see_it() -> None:
    def g(listing: list[dict[str, Any]], sync: list[dict[str, Any]]) -> dict[str, Any]:
        return {"list_states": [{"messages": listing}], "thread_states": [{"messages": sync}]}

    base = [{"id": MSG, "read": False}]
    same = live.read_state(g(base, base), {"messages": base}, MSG)
    assert same["listing_effect_observable"] and same["observable"] and not same["changed"]
    flipped_by_listing = live.read_state(
        g(base, [{"id": MSG, "read": True}]), {"messages": [{"id": MSG, "read": True}]}, MSG
    )
    assert flipped_by_listing[
        "changed"
    ]  # the listing baseline differs from what the thread read then showed
    flipped_by_verify = live.read_state(
        g(base, base), {"messages": [{"id": MSG, "read": True}]}, MSG
    )
    assert flipped_by_verify["changed"]
    bare = live.read_state(g([{"id": MSG}], [{"id": MSG}]), {"messages": [{"id": MSG}]}, MSG)
    assert (
        not bare["listing_effect_observable"] and not bare["observable"]
    )  # the listing's effect is unobservable
    assert not live.read_state(g([], []), {}, MSG)["listing_effect_observable"]


# ---------------------------------------------------------------- the rails, against a scripted provider


class Scripted:
    """The mailbox as the provider would answer; records every request that actually reached it."""

    def __init__(self, threads: int = 0, pages: int = 1) -> None:
        self.sent: list[tuple[str, str]] = []
        self.threads, self.pages = threads, pages

    def request(
        self, method: str, url: str, *, params: Mapping[str, Any] | None = None, **_: Any
    ) -> HttpResponse:
        self.sent.append((method, url))
        if url.endswith("/events"):
            page = int((params or {}).get("cursor") or 1)
            items = [
                {
                    "type": "mail.received",
                    "identity_id": "id1",
                    "payload": {"messageId": f"m{page}-{n}", "threadId": f"t{page}-{n}"},
                }
                for n in range(self.threads)
            ]
            return HttpResponse(
                200,
                json.dumps(
                    {"items": items, "next_cursor": str(page + 1) if page < self.pages else None}
                ).encode(),
            )
        if "/threads/" in url:
            return HttpResponse(
                200,
                json.dumps(
                    {"messages": [{"id": "x", "read": False, "direction": "inbound"}]}
                ).encode(),
            )
        if url.endswith("/drafts"):
            return HttpResponse(201, json.dumps({"id": "d1", "thread_id": "t"}).encode())
        return HttpResponse(200, json.dumps({"items": []}).encode())


def rails(tmp_path: Path, inner: Scripted) -> tuple[guard_mod.GuardedTransport, guard_mod.Guard]:
    g = guard_mod.Guard(tmp_path / "g.jsonl")
    return guard_mod.GuardedTransport(inner, g), g  # type: ignore[arg-type]


def test_a_sync_over_many_pages_and_threads_cannot_exceed_fourteen_reads(tmp_path: Path) -> None:
    inner = Scripted(threads=20, pages=9)  # far more than the sync's own plan
    transport, g = rails(tmp_path, inner)
    agentidentity.AgentIdentityProvider(transport).list_inbound("k", "id1", "me@x.dev")  # type: ignore[arg-type]
    reads = [m for m, _ in inner.sent]
    assert (
        reads and set(reads) == {"GET"} and len(reads) <= guard_mod.MAX_GETS
    )  # 1 list + 3 pages + 10 threads at most
    assert g.tripped is None  # the code's own plan already fits; the guard is the second line


def test_the_guard_trips_and_then_refuses_everything(tmp_path: Path) -> None:
    inner = Scripted()
    transport, g = rails(tmp_path, inner)
    base = f"{guard_mod.HOST}/identities/id1/mail"
    for _ in range(guard_mod.MAX_GETS):
        transport.request("GET", f"{base}/messages")
    with pytest.raises(ProviderError):
        transport.request("GET", f"{base}/messages")  # the 15th read
    assert g.tripped and "get_limit" in g.tripped
    with pytest.raises(ProviderError):
        transport.request(
            "POST", f"{base}/drafts"
        )  # a tripped guard refuses even the one allowed draft
    assert len(inner.sent) == guard_mod.MAX_GETS  # nothing reached the provider after the trip


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/mail/send"),
        ("DELETE", "/mail/messages/m1"),
        ("PATCH", "/mail/messages/m1"),
        ("PUT", "/mail/drafts"),
        ("GET", "/mail/threads/t1"),
    ],
)
def test_send_delete_patch_and_a_marking_thread_read_never_leave_the_process(
    tmp_path: Path, method: str, path: str
) -> None:
    inner = Scripted()
    transport, g = rails(tmp_path, inner)
    with pytest.raises(ProviderError):
        transport.request(
            method, f"{guard_mod.HOST}/identities/id1{path}", params={}
        )  # the thread read has no mark_read=false
    assert inner.sent == [] and g.tripped


def test_exactly_one_draft_request_is_allowed_and_its_content_is_fingerprinted(
    tmp_path: Path,
) -> None:
    inner = Scripted()
    transport, _ = rails(tmp_path, inner)
    url = f"{guard_mod.HOST}/identities/id1/mail/drafts"
    payload = {"to": [SENDER], "subject": "s", "text": BODY, "in_reply_to_message_id": MSG}
    transport.request("POST", url, body=json.dumps(payload).encode())
    [sent] = live.guard_summary(tmp_path / "g.jsonl")["posts"]
    assert sent["sent"]["in_reply_to_message_id"] == MSG and sent["sent"]["text_sha256"] == SHA
    with pytest.raises(ProviderError):
        transport.request("POST", url, body=json.dumps(payload).encode())  # a second draft
    assert len(inner.sent) == 1


class Nim:
    name = "nim"

    def __init__(self, out: int = 100, fail: bool = False) -> None:
        self.out, self.fail, self.calls = out, fail, 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.fail:
            raise ModelError("provider_unavailable", retryable=True)
        return ModelResponse(
            text="",
            tool_uses=(ToolUse(id="u", name="t", input={}),),
            stop_reason="tool_use",
            usage=Usage(input_tokens=700, output_tokens=self.out),
            model="nvidia/m",
        )


def ask(max_tokens: int = 1024) -> ModelRequest:
    return ModelRequest(
        model="nano", system="s", turns=(), tools=(), max_tokens=max_tokens, tenant_id=live.TENANT
    )  # type: ignore[arg-type]


def test_the_output_ceiling_stops_the_run_before_an_inference_that_could_pass_it(
    tmp_path: Path,
) -> None:
    g = guard_mod.Guard(tmp_path / "g.jsonl")
    inner = Nim(out=1000)
    wrapped = guard_mod.TokenGuard(inner, g)  # type: ignore[arg-type]
    wrapped.complete(ask())
    wrapped.complete(ask())  # 2000 used: 1000 left < 1024, so the third must not start
    with pytest.raises(ModelError) as stopped:
        wrapped.complete(ask())
    assert inner.calls == 2 and not stopped.value.retryable and g.output_tokens == 2000


def test_the_first_provider_failure_ends_the_run_with_no_retry(tmp_path: Path) -> None:
    g = guard_mod.Guard(tmp_path / "g.jsonl")
    inner = Nim(fail=True)
    wrapped = guard_mod.TokenGuard(inner, g)  # type: ignore[arg-type]
    with pytest.raises(ModelError):
        wrapped.complete(ask())
    with pytest.raises(ModelError):
        wrapped.complete(ask())  # whatever retries: the provider is not contacted again
    assert inner.calls == 1


def test_never_more_than_three_inferences(tmp_path: Path) -> None:
    g = guard_mod.Guard(tmp_path / "g.jsonl")
    inner = Nim(out=10)
    wrapped = guard_mod.TokenGuard(inner, g)  # type: ignore[arg-type]
    for _ in range(3):
        wrapped.complete(ask())
    with pytest.raises(ModelError):
        wrapped.complete(ask())
    assert inner.calls == 3


def test_install_wraps_both_construction_points_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    from app.llm import config

    monkeypatch.setattr(
        agentidentity, "UrllibTransport", agentidentity.UrllibTransport
    )  # restored after the test
    monkeypatch.setitem(config.SUPPORTED_PROVIDERS, "nvidia", config.SUPPORTED_PROVIDERS["nvidia"])
    g = guard_mod.install(tmp_path / "g.jsonl")
    assert isinstance(agentidentity.AgentIdentityProvider()._transport, guard_mod.GuardedTransport)  # noqa: SLF001
    assert isinstance(config.SUPPORTED_PROVIDERS["nvidia"](SecretStr("k")), guard_mod.TokenGuard)
    assert live.guard_summary(tmp_path / "g.jsonl")["installed"] and g.tripped is None


def test_a_listing_response_is_recorded_as_the_read_state_baseline(tmp_path: Path) -> None:
    class Listing(Scripted):
        def request(self, method: str, url: str, **kw: Any) -> HttpResponse:
            if url.endswith("/mail/messages"):
                return HttpResponse(
                    200,
                    json.dumps(
                        {"items": [{"id": MSG, "read": False, "subject": "secret"}]}
                    ).encode(),
                )
            return super().request(method, url, **kw)

    transport, _ = rails(tmp_path, Listing())
    transport.request("GET", f"{guard_mod.HOST}/identities/id1/mail/messages", params={"limit": 50})
    [row] = live.guard_summary(tmp_path / "g.jsonl")["list_states"]
    assert row["messages"] == [
        {"id": MSG, "read": False}
    ]  # state fields only, never the subject or body


def test_the_ceiling_is_checked_before_every_inference_and_a_refusal_never_reaches_the_provider(
    tmp_path: Path,
) -> None:
    g = guard_mod.Guard(tmp_path / "g.jsonl")
    inner = Nim(out=1500)
    wrapped = guard_mod.TokenGuard(inner, g)  # type: ignore[arg-type]
    wrapped.complete(ask())  # 3000 left >= 1024: allowed
    wrapped.complete(ask())  # 1500 used, 1500 left >= 1024: allowed; 3000 used now
    with pytest.raises(ModelError):
        wrapped.complete(ask(1))  # nothing left: even a 1-token request is refused
    assert inner.calls == 2  # the refused request never reached the provider
    g2 = guard_mod.Guard(tmp_path / "g2.jsonl")
    inner2 = Nim(out=1000)
    w2 = guard_mod.TokenGuard(inner2, g2)  # type: ignore[arg-type]
    w2.complete(ask())
    w2.complete(ask())  # 2000 used, 1000 left
    with pytest.raises(ModelError):
        w2.complete(ask())  # the possible third call: 2000 + 1024 > 3000, refused first
    assert (
        inner2.calls == 2
        and g2.output_tokens == 2000
        and "output_allowance_insufficient" in (g2.tripped or "")
    )


def test_the_fresh_task_copy_is_a_valid_pending_unassigned_single_attempt_task_under_a_new_key() -> (
    None
):
    from app.tasks.models import TaskCreate

    old = {
        "title": "Draft a reply: Project enquiry",
        "description": "Prepare an unsent reply draft",
        "priority": 50,
        "input": {
            "inbound": {"event_id": EV, "message_id": MSG},
            "intended_agent_id": AGENT,
            "intended_tier": "nano",
            "untrusted_content": True,
        },
        "tool_scope": [live.DRAFT_TOOL],
    }
    steps = [
        {
            "title": "prepare reply draft",
            "input": {
                "model": {"model": "nano", "prompt": "p", "max_turns": 3, "max_tokens": 1024}
            },
        }
    ]
    spec = live.fresh_spec(old, steps, EV, "r2")
    task = TaskCreate(**spec)  # the real API model accepts it
    assert (task.agent_id, task.skill_id, task.max_attempts, task.idempotency_key) == (
        None,
        None,
        1,
        f"email-draft:{EV}:r2",
    )
    assert (
        task.tool_scope == [live.DRAFT_TOOL]
        and task.input == old["input"]
        and task.steps[0].input["model"]["model"] == "nano"
    )


def test_usage_is_summed_over_every_model_call_of_the_task_and_the_task_count_is_its_own() -> None:
    s = snap()
    s["usage"] = [
        usage("model_input_tokens", 500),
        usage("model_input_tokens", 400),
        usage("model_output_tokens", 120),
        usage("model_output_tokens", 70),
    ]
    assert failed(s) == []  # 500 + 400 in, 120 + 70 out = what the two calls reported
    s["usage"][1]["quantity"] = 399
    assert any("equal the usage rows" in n for n in failed(s))
    names = [
        c.name
        for c in live.evaluate(
            snap(),
            BEFORE,
            {**AFTER, "events": 1},
            ["ORCHID-4471"],
            guard(),
            thread(),
            new=0,
            new_tasks=1,
        )
        if not c.ok
    ]
    assert names == []  # a fresh task for an already-stored event: no new event, one new task


# ---------------------------------------------------------------- S4-T12a: the replay check


def test_the_zero_limits_refuse_the_first_read_and_the_first_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXORO_S4T12_MAX_GETS", "0")
    monkeypatch.setenv("NEXORO_S4T12_MAX_DRAFT_POSTS", "0")
    monkeypatch.setattr(guard_mod, "MAX_GETS", guard_mod.MAX_GETS)  # restored afterwards
    monkeypatch.setattr(guard_mod, "MAX_DRAFT_POSTS", guard_mod.MAX_DRAFT_POSTS)
    monkeypatch.setattr(agentidentity, "UrllibTransport", agentidentity.UrllibTransport)
    guard_mod.install(tmp_path / "g.jsonl")
    inner = Scripted()
    transport, g = rails(tmp_path, inner)
    with pytest.raises(ProviderError):
        transport.request("GET", f"{guard_mod.HOST}/identities/id1/mail/messages")
    with pytest.raises(ProviderError):
        transport.request("POST", f"{guard_mod.HOST}/identities/id1/mail/drafts", body=b"{}")
    assert inner.sent == [] and g.tripped  # nothing left the process


def replay_facts() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    from tools import s4_t12a_replay as replay

    ledger = {
        "id": replay.LEDGER_ID,
        "state": "created",
        "provider_draft_id": replay.DRAFT_ID,
        "task_id": replay.SOURCE_TASK,
        "source": "created",
        "updated_at": "t0",
    }
    base = {
        "counts": {
            "tasks": 9,
            "events": 3,
            "drafts": 2,
            "usage": 32,
            "executions": 3,
            "uncertain": 0,
            "sends": 0,
        },
        "ledger": ledger,
        "nvidia_usage_rows": 4,
        "source_task": {"id": replay.SOURCE_TASK, "status": "completed", "attempts": 1},
        "stray_task": {"id": "s", "status": "pending", "agent_id": None},
    }
    after = {**base, "counts": {**base["counts"], "tasks": 10, "usage": 38, "executions": 4}}
    new = {
        "task": {
            "idempotency_key": f"email-draft:{replay.EVENT_ID}:r3",
            "status": "completed",
            "attempts": 1,
            "error_code": None,
            "agent_id": AGENT,
        },
        "executions": [{"tool_id": live.DRAFT_TOOL, "status": "succeeded", "output_bytes": 120}],
        "usage": [
            {"category": "model_input_tokens", "provider": "scripted"},
            {"category": "tool_execution", "provider": "agentidentity"},
        ],
        "agent_id": AGENT,
    }
    guard_clean = {"installed": True, "http": [], "trips": [], "gets": 0, "posts": []}
    return base, after, new, guard_clean


def test_the_replay_verdict_passes_only_when_nothing_changed_and_nothing_left_the_process() -> None:
    from tools import s4_t12a_replay as replay

    before, after, new, g = replay_facts()
    assert [c.name for c in replay.evaluate(before, after, new, g) if not c.ok] == []
    bad = deepcopy_ledger(after, "updated_at", "t1")  # the ledger row was touched
    assert any("byte-for-byte" in c.name for c in replay.evaluate(before, bad, new, g) if not c.ok)
    assert any(
        "zero provider" in c.name
        for c in replay.evaluate(before, after, new, {**g, "http": [{"method": "GET"}]})
        if not c.ok
    )
    assert any(
        "new draft row" in c.name
        for c in replay.evaluate(
            before, {**after, "counts": {**after["counts"], "drafts": 3}}, new, g
        )
        if not c.ok
    )
    assert any(
        "zero NVIDIA" in c.name
        for c in replay.evaluate(before, {**after, "nvidia_usage_rows": 5}, new, g)
        if not c.ok
    )


def deepcopy_ledger(after: dict[str, Any], key: str, value: Any) -> dict[str, Any]:
    return {**after, "ledger": {**after["ledger"], key: value}}
