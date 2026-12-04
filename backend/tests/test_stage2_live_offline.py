# ruff: noqa: E501, F811
"""The Stage 2 live harness, run OFFLINE on a disposable PostgreSQL with a fake provider in place of NVIDIA.

It proves the harness and the real production path under it (``build_runtime``, the real gateway, the real
escalation policy, token reservations, the usage records and the production API): the exact three-call
sequence, the two injected nano failures, the call ceiling, the token cap, a failure stopping the sequence,
and evidence that is never overwritten. It proves NOTHING about real NVIDIA behaviour and never reaches a
network or a paid model."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.llm.contracts import ModelError, ModelRequest, ModelResponse, Usage
from tests.live import test_stage2_live as live
from tests.live.test_browser_agent_live import nim_ready
from tests.test_pg_integration import Stack, pg_cluster, stack  # noqa: F401 - the shared fixtures

pytestmark = pytest.mark.pgreal


class FakeNim:
    """Answers like a model that follows the prompt. ``fail_on`` makes that (1-based) request raise a real error."""

    name = "fake-nim"

    def __init__(self, fail_on: int | None = None, code: str = "provider_auth") -> None:
        self.requests: list[ModelRequest] = []
        self.fail_on, self.code = fail_on, code

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.fail_on == len(self.requests):
            raise ModelError(self.code)
        return ModelResponse(
            text="READY",
            stop_reason="end_turn",
            usage=Usage(input_tokens=150, output_tokens=12),
            model="fake-model-1",
        )


def run(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, provider: FakeNim, tmp: Path, **kw: int
) -> live.Result:
    return live.run_stage2(stack, monkeypatch, provider, model_id="fake-model-1", out_dir=tmp, **kw)


def failed(result: live.Result) -> list[str]:
    return [c.name for c in result.checks if not c.ok]


def test_the_planned_three_call_sequence_passes_every_check_and_writes_the_evidence(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    fake = FakeNim()
    result = run(stack, monkeypatch, fake, tmp_path)
    assert failed(result) == [] and len(result.checks) == 13
    assert len(fake.requests) == 3  # exactly the planned paid calls reached the provider
    data = result.data
    assert [c["route"] for c in data["calls"]] == [
        "s2-nano",
        "s2-boss",
        "s2-worker",
    ]  # nano, boss, then the escalated worker
    assert [c["max_tokens"] for c in data["calls"]] == [512, 512, 512] and data[
        "total_tokens_reported"
    ] == 3 * 162
    assert (
        len(data["injected_failures"]) == 2 and data["refused_by_ceilings"] == []
    )  # two failures, no provider call
    esc = data["escalation_record"]
    assert (esc["trigger"], esc["from_tier"], esc["to_tier"]) == ("failure", "nano", "worker")
    tasks = {str(t["id"]): t for t in data["persisted"]["tasks"]}
    parent = tasks[data["tasks"]["3-nano-escalation"]]
    child = tasks[data["tasks"]["3b-worker-child"]]
    assert (parent["attempts"], parent["status"]) == (
        2,
        "completed",
    )  # attempt 1 retried, attempt 2 escalated
    assert (child["parent_task_id"], child["depth"], child["origin"], child["status"]) == (
        child["parent_task_id"],
        1,
        "delegation",
        "completed",
    )
    assert str(child["agent_id"]) == data["configuration"]["agents"]["worker"]
    assert str(child["parent_task_id"]) == str(parent["id"])
    assert [r["status"] for r in data["persisted"]["reservations"]].count(
        "committed"
    ) == 3  # one per real call
    assert sorted(
        u["agent_tier"]
        for u in data["persisted"]["usage_records"]
        if u["category"] == "model_input_tokens"
    ) == ["boss", "nano", "worker"]
    assert result.markdown.exists() and result.json_path.exists()
    assert json.loads(result.json_path.read_text())["kind"] == "stage2-live"
    text = result.markdown.read_text()
    assert (
        "Not proven" in text and "recovery from a real NVIDIA outage" in text
    )  # the limitation is in the report
    assert os.environ.get("NVIDIA_API_KEY", "\x00") not in text


def test_the_provider_boundary_refuses_a_call_beyond_the_ceiling(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    fake = FakeNim()
    result = run(stack, monkeypatch, fake, tmp_path, max_calls=2)
    assert len(fake.requests) == 2  # the third paid request never left
    assert [r["reason"] for r in result.data["refused_by_ceilings"]] == ["call_ceiling"]
    assert "exactly the planned number of paid provider calls" in failed(
        result
    )  # and the session says so


def test_the_total_token_cap_stops_further_paid_calls(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    fake = FakeNim()
    result = run(stack, monkeypatch, fake, tmp_path, token_cap=200)  # one call is 162, two are 324
    assert len(fake.requests) == 2
    assert [r["reason"] for r in result.data["refused_by_ceilings"]] == ["token_cap"]
    assert "total reported tokens stayed within the cap" in failed(
        result
    )  # 324 > 200: the overrun is reported, not hidden


def test_the_tenant_budget_refuses_before_any_provider_contact(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    fake = FakeNim()
    result = run(
        stack, monkeypatch, fake, tmp_path, tenant_budget=100
    )  # less than one call reserves
    assert fake.requests == []  # the real reservation path denied the first call
    assert "exactly the planned number of paid provider calls" in failed(result)
    assert result.data["persisted"]["tasks"][0]["error_code"] == "token_budget_exhausted"


def test_a_real_failure_stops_the_whole_sequence_and_nothing_else_is_sent(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    fake = FakeNim(fail_on=1)  # the very first real call fails
    result = run(stack, monkeypatch, fake, tmp_path)
    assert len(fake.requests) == 1  # no retry, no second task, no second tier
    assert list(result.data["tasks"]) == ["1-nano"]  # tasks 2 and 3 were never created
    assert (
        result.data["calls"][0]["error_code"] == "provider_auth"
        and result.data["injected_failures"] == []
    )
    assert failed(result)  # the checks report it


def test_a_second_run_never_overwrites_earlier_evidence(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # noqa: F811
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    earlier = tmp_path / f"stage2-live-{day}.md"
    earlier.write_text("earlier evidence")
    result = run(stack, monkeypatch, FakeNim(), tmp_path)
    assert earlier.read_text() == "earlier evidence"  # untouched
    assert result.markdown != earlier and result.markdown.name.startswith(f"stage2-live-{day}-")


def test_the_paid_test_cannot_start_without_the_key_the_model_and_the_flag() -> None:
    marks = [
        m.name
        for m in getattr(
            live.test_the_stage2_session_runs_once_against_real_nvidia_on_a_disposable_postgres,
            "pytestmark",
            [],
        )
    ]
    assert "skipif" in marks and live.needs_nim.args == (not nim_ready(os.environ),)
    assert not nim_ready(
        {"NVIDIA_API_KEY": "k", "NEXORO_LIVE_MODEL": "m"}
    )  # the paid flag is required
