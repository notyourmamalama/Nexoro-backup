# ruff: noqa: E501, F811
"""Execution telemetry (offline): redaction, replaceable backends, OpenTelemetry API use, trace
propagation across the real execution path, and instrumentation of tools, retries and approvals."""

import logging
import threading
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response

from app import telemetry
from app.connectors import gmail
from app.tasks.models import ApprovalDecision
from app.telemetry import (
    METRIC_KEYS,
    SPAN_KEYS,
    NullBackend,
    OtelBackend,
    RecordedSpan,
    RecordingBackend,
    safe_attributes,
)
from tests.rbac_support import TENANT_A
from tests.test_approvals import DRAFT, DRAFT_ARGS, OWNER2, Approvals
from tests.test_connectors import MEMBER, OWNER
from tests.test_task_runner import GET, HOOKS, SEARCH, TWO_STEPS, Rig


@pytest.fixture
def backend() -> Iterator[RecordingBackend]:
    recording = RecordingBackend()
    previous = telemetry.set_backend(recording)
    yield recording
    telemetry.set_backend(previous)


def names(backend: RecordingBackend) -> list[str]:
    return [s.name for s in backend.spans]


def span(backend: RecordingBackend, name: str) -> RecordedSpan:
    [found] = [s for s in backend.spans if s.name == name]
    return found


# ---------------------------------------------------------------------------- redaction


def test_only_allow_listed_keys_with_short_plain_values_survive() -> None:
    task = uuid4()
    safe = safe_attributes(
        {
            "task_id": task,  # a correlation id
            "outcome": "completed",
            "attempt": 2,
            "retryable": True,
            "body": "Dear customer, your password is hunter2",  # not a key anyone may use
            "access_token": "ya29.SECRET",
            "payload": {"to": "x@y.z"},
            "error_code": "free text with spaces and a body",  # not a plain value
            "tool_id": "x" * 200,  # too long
            "agent_id": None,
        }
    )
    assert safe == {"task_id": str(task), "outcome": "completed", "attempt": 2, "retryable": True}
    for forbidden in (
        "body",
        "payload",
        "access_token",
        "token",
        "message",
        "input",
        "output",
        "content",
        "subject",
        "email",
    ):
        assert forbidden not in SPAN_KEYS and forbidden not in METRIC_KEYS
    assert not {k for k in METRIC_KEYS if k.endswith("_id")} - {
        "tool_id"
    }  # ids are never metric labels


def test_the_facade_redacts_everything_it_emits(
    backend: RecordingBackend, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="nexoro.telemetry")
    with telemetry.span("x", task_id="t-1", body="SECRET-BODY", token="ya29.SECRET") as sp:
        sp.set("outcome", "ok")
        sp.set("message", "SECRET-BODY")
    telemetry.count("c", tool_id="gmail.get_message", body="SECRET-BODY", task_id="t-1")
    telemetry.observe("h", 5, outcome="ok", token="ya29.SECRET")
    telemetry.log("event", task_id="t-1", body="SECRET-BODY")
    emitted = (
        repr([(s.name, s.attrs) for s in backend.spans])
        + repr(backend.counters)
        + repr(backend.histograms)
        + caplog.text
    )
    assert "SECRET" not in emitted and "ya29" not in emitted
    assert backend.counters[0][2] == {
        "tool_id": "gmail.get_message"
    }  # task_id is not a metric label


# ---------------------------------------------------------------------------- backends are replaceable


def test_the_default_backend_is_the_opentelemetry_api_and_a_null_backend_is_a_valid_replacement() -> (
    None
):
    assert isinstance(telemetry._backend, OtelBackend | RecordingBackend | NullBackend)
    previous = telemetry.set_backend(NullBackend())
    try:
        with telemetry.span("anything", task_id=uuid4()) as sp:
            sp.set("outcome", "x")
            sp.error("boom")
        telemetry.count("c")
        telemetry.observe("h", 1)
    finally:
        telemetry.set_backend(previous)


def test_the_opentelemetry_backend_works_without_an_sdk_and_passes_only_redacted_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = OtelBackend()  # the API alone: nothing is exported, nothing fails
    with backend.span("x", {"task_id": "t"}) as sp:
        sp.set("outcome", "ok")
        sp.error("code")
    backend.counter("c", 1, {"outcome": "ok"})
    backend.histogram("h", 3.0, {"outcome": "ok"})

    seen: dict[str, Any] = {"spans": [], "counters": [], "hist": []}

    class FakeSpan:
        def __enter__(self) -> "FakeSpan":
            return self

        def __exit__(self, *rest: object) -> None:
            return None

        def set_attribute(self, key: str, value: Any) -> None:
            seen["spans"].append((key, value))

        def set_status(self, status: Any) -> None:
            seen["spans"].append(("status", "error"))

    class FakeTracer:
        def start_as_current_span(self, name: str, attributes: dict[str, Any]) -> FakeSpan:
            seen["spans"].append((name, attributes))
            return FakeSpan()

    class Instrument:
        def __init__(self, bucket: list[Any]) -> None:
            self.bucket = bucket

        def add(self, value: float, attrs: dict[str, Any]) -> None:
            self.bucket.append((value, attrs))

        record = add

    class FakeMeter:
        def create_counter(self, name: str) -> Instrument:
            return Instrument(seen["counters"])

        def create_histogram(self, name: str, unit: str) -> Instrument:
            return Instrument(seen["hist"])

    backend._tracer = FakeTracer()  # type: ignore[assignment]
    backend._meter = FakeMeter()  # type: ignore[assignment]
    monkeypatch.setattr(telemetry, "_backend", backend)
    with telemetry.span("nexoro.step.run", task_id="t-1", body="SECRET") as sp:
        sp.set("outcome", "failed")
        sp.error("forbidden")
    telemetry.count("nexoro.tool.invocations", outcome="failed", body="SECRET")
    telemetry.observe("nexoro.tool.duration_ms", 12, outcome="failed")
    assert ("nexoro.step.run", {"task_id": "t-1"}) in seen["spans"] and ("status", "error") in seen[
        "spans"
    ]
    assert seen["counters"] == [(1, {"outcome": "failed"})] and seen["hist"] == [
        (12, {"outcome": "failed"})
    ]
    assert "SECRET" not in repr(seen)


# ---------------------------------------------------------------------------- the execution path


def test_a_run_is_one_trace_task_then_resolve_step_and_tool_with_correlation_ids(
    backend: RecordingBackend,
) -> None:
    HOOKS.clear()
    rig = Rig()
    task = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    assert rig.run().outcome == "completed"
    root = span(backend, "nexoro.task.run")
    assert (
        root.parent is None
        and root.attrs["task_id"] == str(task.id)
        and root.attrs["tenant_id"] == str(TENANT_A)
    )
    assert (
        root.attrs["agent_id"] == str(rig.agent)
        and root.attrs["outcome"] == "completed"
        and root.attrs["attempt"] == 1
    )
    resolve = span(backend, "nexoro.task.resolve")
    assert (
        resolve.parent is root
        and resolve.attrs["skill_id"] == str(rig.skill)
        and resolve.attrs["skill_version"] == 1
    )
    steps = [s for s in backend.spans if s.name == "nexoro.step.run"]
    tools = [s for s in backend.spans if s.name == "nexoro.tool.invoke"]
    assert len(steps) == len(tools) == 2 and all(s.parent is root for s in steps)
    assert [t.parent for t in tools] == steps  # each tool call is a child of its own step
    assert {s.attrs["step_order"] for s in steps} == {1, 2} and all(
        s.attrs["outcome"] == "completed" for s in steps
    )
    for call, step in zip(tools, steps, strict=True):
        assert (
            call.attrs["task_id"] == str(task.id) and call.attrs["step_id"] == step.attrs["step_id"]
        )
        assert call.attrs["tool_id"] in {SEARCH, GET} and call.attrs["status"] == "succeeded"
        assert call.attrs["execution_id"] in {
            str(e.id) for e in rig.env.repo._executions
        }  # the durable record's id
        assert call.attrs["tenant_id"] == str(TENANT_A) and call.attrs["agent_id"] == str(rig.agent)


def test_metrics_count_successes_durations_and_stay_low_cardinality(
    backend: RecordingBackend,
) -> None:
    HOOKS.clear()
    rig = Rig()
    rig.task(TWO_STEPS(rig))
    rig.env.clock.advance(seconds=0)
    rig.run()
    counters: dict[Any, float] = {}
    for n, v, a in backend.counters:
        key = (n, tuple(sorted(a.items())))
        counters[key] = counters.get(key, 0) + v
    assert counters[("nexoro.tasks.created", (("origin", "api"),))] == 1
    assert counters[("nexoro.tasks.claimed", ())] == 1
    assert counters[("nexoro.tasks.finished", (("outcome", "completed"),))] == 1
    assert counters[("nexoro.steps.finished", (("outcome", "completed"),))] == 2
    assert sum(v for (n, a), v in counters.items() if n == "nexoro.tool.invocations") == 2
    hist = {n for n, _, _ in backend.histograms}
    assert {"nexoro.task.duration_ms", "nexoro.step.duration_ms", "nexoro.tool.duration_ms"} <= hist
    for _, _, labels in backend.counters + backend.histograms:
        assert set(labels) <= METRIC_KEYS and not any(
            v.count("-") == 4 for v in labels.values() if isinstance(v, str)
        )  # no uuids


def test_provider_failures_retries_and_permanent_errors_are_visible(
    backend: RecordingBackend,
) -> None:
    HOOKS.clear()
    rig = Rig()
    rig.task(TWO_STEPS(rig))
    rig.env.google.responses[f"{gmail.API}/messages"] = Response(503, text="SECRET-BODY")
    assert rig.run().outcome == "retrying"
    tool = [s for s in backend.spans if s.name == "nexoro.tool.invoke"][0]
    assert tool.error_code == "provider_unavailable" and tool.attrs["status"] == "failed"
    root = span(backend, "nexoro.task.run")
    assert root.error_code == "provider_unavailable" and root.attrs["outcome"] == "retrying"
    names_ = [(n, tuple(sorted(a.items()))) for n, _, a in backend.counters]
    assert ("nexoro.tasks.retries", (("error_code", "provider_unavailable"),)) in names_
    assert (
        "nexoro.tool.invocations",
        (
            ("error_code", "provider_unavailable"),
            ("outcome", "failed"),
            ("risk", "read"),
            ("tool_id", SEARCH),
        ),
    ) in names_
    rig.env.google.responses[f"{gmail.API}/messages"] = Response(403)
    rig.env.clock.advance(seconds=60)
    assert rig.run().outcome == "failed"
    assert backend.counters[-1][0] == "nexoro.tasks.finished" or any(
        n == "nexoro.tasks.finished" and a.get("outcome") == "failed"
        for n, _, a in backend.counters
    )
    assert "SECRET-BODY" not in repr([(s.name, s.attrs) for s in backend.spans]) + repr(
        backend.counters
    )


def test_a_denied_tool_call_is_a_span_with_its_code_not_an_error_in_the_provider(
    backend: RecordingBackend,
) -> None:
    HOOKS.clear()
    rig = Rig()
    rig.task(TWO_STEPS(rig), scope=[SEARCH])  # the second step is outside the declared scope
    assert rig.run().outcome == "failed"
    denied = [
        s for s in backend.spans if s.name == "nexoro.tool.invoke" and s.attrs["status"] == "denied"
    ]
    assert [d.attrs["error_code"] for d in denied] == ["tool_outside_task_scope"] and denied[
        0
    ].error_code is None
    assert any(
        n == "nexoro.tool.invocations"
        and a.get("outcome") == "denied"
        and a.get("error_code") == "tool_outside_task_scope"
        for n, _, a in backend.counters
    )


def test_approvals_are_instrumented_from_request_to_decision_with_the_waiting_time(
    backend: RecordingBackend, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="nexoro.telemetry")
    HOOKS.clear()
    ap = Approvals()
    task = ap.task()
    assert ap.run(MEMBER).outcome == "awaiting_approval"
    pause = [s for s in backend.spans if s.name == "nexoro.step.run"][0]
    assert pause.attrs["outcome"] == "paused"
    assert (
        "nexoro.approvals.requested",
        1,
        {"tool_id": DRAFT, "risk": "sensitive"},
    ) in backend.counters
    ap.rig.env.clock.advance(seconds=90)  # a human takes their time
    approval = ap.pending(task.id)
    ap.tasks.approve(OWNER2, approval.id, ApprovalDecision(payload_digest=approval.payload_digest))
    assert (
        "nexoro.approvals.decided",
        1,
        {"decision": "approved", "tool_id": DRAFT},
    ) in backend.counters
    waits = [v for n, v, a in backend.histograms if n == "nexoro.approval.wait_ms"]
    assert waits == [90_000.0]
    assert ap.run(MEMBER, worker="w2").outcome == "completed"
    invoke = [s for s in backend.spans if s.name == "nexoro.tool.invoke"]
    assert [s.attrs["status"] for s in invoke] == ["denied", "succeeded"] and invoke[0].attrs[
        "approval_id"
    ] == str(approval.id)
    assert (
        "SENSITIVE-BODY"
        not in repr([(s.name, s.attrs) for s in backend.spans])
        + repr(backend.counters)
        + caplog.text
    )
    assert DRAFT_ARGS["to"][0] not in caplog.text  # nor the recipient


def test_the_task_and_claim_lifecycle_is_counted_including_cancellation(
    backend: RecordingBackend,
) -> None:
    HOOKS.clear()
    rig = Rig()
    queued = rig.task(TWO_STEPS(rig))
    from app.tasks.models import TaskCancel

    rig.tasks.cancel(OWNER, queued.id, TaskCancel())
    assert ("nexoro.tasks.finished", 1, {"outcome": "cancelled"}) in backend.counters
    assert any(n == "nexoro.tasks.created" for n, _, _ in backend.counters)


def test_concurrent_runs_keep_their_own_parent_child_structure(backend: RecordingBackend) -> None:
    HOOKS.clear()
    rig = Rig()
    for _ in range(6):
        rig.task(TWO_STEPS(rig))
    barrier = threading.Barrier(3)

    def work(name: str) -> None:
        barrier.wait()
        while rig.runner.run_once(OWNER, name).outcome != "idle":
            pass

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    roots = [s for s in backend.spans if s.name == "nexoro.task.run"]
    assert len(roots) == 6 and all(r.parent is None for r in roots)
    for step in (s for s in backend.spans if s.name == "nexoro.step.run"):
        assert step.parent in roots and step.parent.attrs["task_id"] == step.attrs["task_id"]
    for call in (s for s in backend.spans if s.name == "nexoro.tool.invoke"):
        assert (
            call.parent is not None
            and call.parent.name == "nexoro.step.run"
            and call.parent.attrs["task_id"] == call.attrs["task_id"]
        )
