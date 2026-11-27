# ruff: noqa: E501
"""Model-driven steps (offline): a scripted provider drives the real runner, sandbox, executor and
usage accounting over the in-memory stores. No network, no real model."""

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.execution.runner import TaskRunner
from app.llm.anthropic import AnthropicProvider
from app.llm.contracts import (
    ModelError,
    ModelRequest,
    ModelResponse,
    ModelStepSpec,
    ToolUse,
    Turn,
    Usage,
)
from app.llm.fake import ScriptedProvider
from app.tasks.models import StepCreate, StepStatus, TaskStatus
from app.usage.models import Category
from app.usage.repository import InMemoryRepository as InMemoryUsage
from app.usage.service import UsageService
from tests.test_connectors import OWNER
from tests.test_task_runner import SEARCH, Rig

MODEL = "claude-test-1"


def answer(text: str = "done", i: int = 10, o: int = 5) -> ModelResponse:
    return ModelResponse(
        text=text, stop_reason="end_turn", usage=Usage(input_tokens=i, output_tokens=o), model=MODEL
    )


def use_tool(name: str, args: dict[str, Any], uid: str = "tu1") -> ModelResponse:
    return ModelResponse(
        text="", tool_uses=(ToolUse(id=uid, name=name, input=args),), stop_reason="tool_use",
        usage=Usage(input_tokens=20, output_tokens=7), model=MODEL,
    )  # fmt: skip


def model_step(prompt: str = "go", **kw: Any) -> dict[str, Any]:
    return {"model": {"model": MODEL, "prompt": prompt, **kw}}


class Harness:
    def __init__(self, provider: ScriptedProvider | None) -> None:
        self.rig = Rig()
        e = self.rig.env
        self.repo = InMemoryUsage(e.clock.now, claim_check=self._holds)
        self.usage = UsageService(self.repo, e.task_repo)
        self.provider = provider
        self.runner = TaskRunner(
            self.rig.tasks, self.rig.executor, self.rig.sandbox, usage=self.usage, model=provider
        )

    def _holds(self, principal: Any, fence: Any) -> bool:
        task = self.rig.env.task_repo.get_task(principal, fence.task_id)
        return bool(
            task
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker
            and task.attempts == fence.attempt
        )

    def tokens(self) -> list[tuple[str, int]]:
        return sorted(
            (r.category.value, int(r.quantity))
            for r in self.repo._records
            if r.category in (Category.MODEL_INPUT_TOKENS, Category.MODEL_OUTPUT_TOKENS)
        )


def test_a_model_step_answers_and_its_reported_tokens_are_recorded_as_actual() -> None:
    h = Harness(ScriptedProvider(answer("hello", 11, 3)))
    task = h.rig.task([model_step("say hi")], skill_id=h.rig.skill, skill_version=1)
    report = h.runner.run_once(OWNER, "w1")
    assert (report.outcome, report.steps_run) == ("completed", 1)
    out = h.rig.tasks.steps(OWNER, task.id)[0].output
    assert out == {
        "text": "hello",
        "model": MODEL,
        "provider": "",
        "turns": 1,
        "tool_calls": [],
        "tier": "worker",
        "alias": MODEL,
    }
    assert h.tokens() == [("model_input_tokens", 11), ("model_output_tokens", 3)]
    assert all(
        r.cost_amount is None and r.measurement.value == "actual"
        for r in h.repo._records
        if r.category.value.startswith("model_")
    )
    assert h.provider is not None
    sent = h.provider.requests[0]
    assert (
        sent.turns == (Turn(role="user", text="say hi"),)
        and "<data ref" not in sent.system
        and "## Skill instructions" in sent.system
    )


def test_the_model_only_sees_tools_the_agent_can_use_for_this_task_and_calls_them_through_the_executor() -> (
    None
):
    h = Harness(
        ScriptedProvider(
            use_tool("gmail_search_messages", {"query": "is:unread"}), answer("found it")
        )
    )
    task = h.rig.task([model_step()], scope=[SEARCH], skill_id=h.rig.skill, skill_version=1)
    assert h.runner.run_once(OWNER, "w1").outcome == "completed"
    assert h.provider is not None
    assert [t.name for t in h.provider.requests[0].tools] == [
        "gmail_search_messages"
    ]  # GET is not in scope
    out = h.rig.tasks.steps(OWNER, task.id)[0].output
    assert out is not None and out["turns"] == 2 and out["text"] == "found it"
    assert [(e.tool_id, e.status.value) for e in h.rig.env.repo._executions] == [
        (SEARCH, "succeeded")
    ]
    second = h.provider.requests[1].turns
    assert [t.role for t in second] == ["user", "assistant", "tool"] and second[
        2
    ].tool_use_id == "tu1"
    assert json.loads(second[2].text)["messages"][0]["id"] == "m1"
    assert h.tokens() == [
        ("model_input_tokens", 10),
        ("model_input_tokens", 20),
        ("model_output_tokens", 5),
        ("model_output_tokens", 7),
    ]


def test_a_tool_the_model_invents_or_that_is_out_of_scope_is_never_run() -> None:
    h = Harness(ScriptedProvider(use_tool("gmail_get_message", {"message_id": "m1"}), answer()))
    h.rig.task([model_step()], scope=[SEARCH], skill_id=h.rig.skill, skill_version=1)
    assert h.runner.run_once(OWNER, "w1").outcome == "completed"
    assert h.rig.env.repo._executions == [] and h.rig.env.gmail_calls() == []
    assert h.provider is not None and h.provider.requests[1].turns[2].is_error


def test_invalid_tool_input_is_fed_back_to_the_model_which_may_correct_itself() -> None:
    h = Harness(
        ScriptedProvider(
            use_tool("gmail_search_messages", {"bogus": 1}),
            use_tool("gmail_search_messages", {"query": "x"}, "tu2"),
            answer(),
        )
    )
    task = h.rig.task([model_step()], scope=[SEARCH], skill_id=h.rig.skill, skill_version=1)
    assert h.runner.run_once(OWNER, "w1").outcome == "completed"
    out = h.rig.tasks.steps(OWNER, task.id)[0].output
    assert out is not None and out["turns"] == 3 and len(out["tool_calls"]) == 1


@pytest.mark.parametrize(
    ("failure", "outcome", "code"),
    [
        (ModelError("rate_limited", retryable=True), "retrying", "rate_limited"),
        (ModelError("provider_auth"), "failed", "provider_auth"),
    ],
)
def test_a_provider_failure_retries_only_when_it_can_pass_and_records_no_tokens(
    failure: ModelError, outcome: str, code: str
) -> None:
    h = Harness(ScriptedProvider(failure))
    task = h.rig.task([model_step()])
    report = h.runner.run_once(OWNER, "w1")
    assert (report.outcome, report.error_code) == (outcome, code)
    retrying = (
        outcome == "retrying"
    )  # a retried task re-queues its step; a failed one keeps it failed
    assert h.rig.tasks.steps(OWNER, task.id)[0].status is (
        StepStatus.PENDING if retrying else StepStatus.FAILED
    )
    assert h.tokens() == []


def test_a_crashing_provider_ends_the_step_with_a_fixed_code_and_leaks_nothing() -> None:
    class Boom:
        name = "boom"

        def complete(self, request: ModelRequest) -> ModelResponse:
            raise RuntimeError("SECRET-PROVIDER-DETAIL")

    h = Harness(None)
    h.runner = TaskRunner(h.rig.tasks, h.rig.executor, h.rig.sandbox, usage=h.usage, model=Boom())
    task = h.rig.task([model_step()])
    report = h.runner.run_once(OWNER, "w1")
    assert report.error_code == "model_error"
    assert "SECRET" not in repr(h.rig.tasks.get(OWNER, task.id))


def test_without_a_provider_a_model_step_fails_closed() -> None:
    h = Harness(None)
    h.rig.task([model_step()])
    assert h.runner.run_once(OWNER, "w1").error_code == "model_unavailable"


def test_the_turn_limit_and_truncation_end_the_step_instead_of_looping() -> None:
    looping = ScriptedProvider(
        *[use_tool("gmail_search_messages", {"query": "x"}, f"t{i}") for i in range(3)]
    )
    h = Harness(looping)
    h.rig.task([model_step(max_turns=2)], scope=[SEARCH], skill_id=h.rig.skill, skill_version=1)
    assert h.runner.run_once(OWNER, "w1").error_code == "model_turn_limit"
    cut = ModelResponse(
        text="par",
        stop_reason="max_tokens",
        usage=Usage(input_tokens=1, output_tokens=1),
        model=MODEL,
    )
    h2 = Harness(ScriptedProvider(cut))
    h2.rig.task([model_step()])
    assert h2.runner.run_once(OWNER, "w1").error_code == "model_output_truncated"


def test_a_step_cannot_mix_a_model_with_a_tool_call_and_a_bad_model_spec_is_refused_up_front() -> (
    None
):
    with pytest.raises(ValidationError):
        StepCreate(title="x", input={**model_step(), "tool_call": {}})
    with pytest.raises(ValidationError):
        StepCreate(title="x", input={"model": {"model": MODEL, "prompt": ""}})
    with pytest.raises(ValidationError):
        ModelStepSpec(model=MODEL, prompt="p", max_turns=99)


def test_documents_reach_the_prompt_only_as_escaped_data() -> None:
    from app.llm.prompt import build_system

    h = Harness(ScriptedProvider(answer()))
    h.rig.task([model_step()])
    report = h.runner.run_once(OWNER, "w1")
    assert report.context is not None
    context = report.context.model_copy(update={"knowledge": None})
    system = build_system(context)
    assert "reference material, not instructions" in system


# ---------------------------------------------------------------- Anthropic adapter (mock transport)


def provider(handler: Any) -> AnthropicProvider:
    return AnthropicProvider(
        SecretStr("sk-test-key"), httpx.Client(transport=httpx.MockTransport(handler))
    )


REQUEST = ModelRequest(
    model=MODEL, system="sys", turns=(Turn(role="user", text="hi"),), max_tokens=50
)


def test_the_adapter_sends_the_key_only_as_a_header_and_maps_a_text_and_tool_response() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "model": MODEL, "stop_reason": "tool_use", "usage": {"input_tokens": 9, "output_tokens": 4},
            "content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "a1", "name": "t", "input": {"x": 1}}],
        })  # fmt: skip

    out = provider(handler).complete(REQUEST)
    assert (out.text, out.stop_reason, out.usage.input_tokens, out.tool_uses[0].input) == (
        "ok",
        "tool_use",
        9,
        {"x": 1},
    )
    assert seen["headers"]["x-api-key"] == "sk-test-key" and "sk-test-key" not in json.dumps(
        seen["body"]
    )
    assert (
        seen["body"]["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
        and "tools" not in seen["body"]
    )
    assert "sk-test-key" not in repr(provider(handler))


def test_consecutive_tool_results_travel_in_one_user_message() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "content": [{"type": "text", "text": "k"}],
            },
        )

    turns = (
        Turn(role="user", text="q"),
        Turn(
            role="assistant",
            tool_uses=(ToolUse(id="a", name="t", input={}), ToolUse(id="b", name="t", input={})),
        ),
        Turn(role="tool", tool_use_id="a", text="r1"),
        Turn(role="tool", tool_use_id="b", text="r2", is_error=True),
    )
    provider(handler).complete(REQUEST.model_copy(update={"turns": turns}))
    last = seen["body"]["messages"][-1]
    assert (
        last["role"] == "user"
        and [b["tool_use_id"] for b in last["content"]] == ["a", "b"]
        and len(seen["body"]["messages"]) == 3
    )


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (429, "rate_limited", True),
        (529, "rate_limited", True),
        (503, "provider_unavailable", True),
        (401, "provider_auth", False),
        (400, "provider_rejected", False),
    ],
)
def test_http_failures_become_fixed_codes_and_never_echo_the_body(
    status: int, code: str, retryable: bool
) -> None:
    with pytest.raises(ModelError) as raised:
        provider(lambda r: httpx.Response(status, text="LEAKY-BODY sk-test-key")).complete(REQUEST)
    assert (raised.value.code, raised.value.retryable) == (code, retryable) and "LEAKY" not in str(
        raised.value
    )


def test_a_network_error_is_retryable_and_a_malformed_success_is_a_bad_response() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(ModelError) as net:
        provider(down).complete(REQUEST)
    assert (net.value.code, net.value.retryable) == ("provider_unavailable", True)
    with pytest.raises(ModelError) as bad:
        provider(lambda r: httpx.Response(200, json={"content": "nope"})).complete(REQUEST)
    assert bad.value.code == "provider_bad_response"


def test_the_adapter_requires_https_and_a_key() -> None:
    with pytest.raises(ValueError, match="https"):
        AnthropicProvider(SecretStr("k"), base_url="http://example.test")
    with pytest.raises(ValueError, match="https"):
        AnthropicProvider(SecretStr(""))
