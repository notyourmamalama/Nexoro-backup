# ruff: noqa: E501, S101
"""LIVE two-call NVIDIA NIM smoke test. SKIPPED by default. It makes EXACTLY TWO model calls (a hard
cap enforces it) through Nexoro's own adapter, to check the one thing mocks cannot: that the hosted
model really returns a valid tool call and then accepts the tool result as a ``tool`` message.

It runs only when ALL of these are set in your own shell (nothing prints a credential):

    NVIDIA_API_KEY
    NEXORO_LIVE_MODEL           e.g. nvidia/nemotron-3.5-lightning-30b-a3b
    NEXORO_LIVE_ALLOW_PAID=1    you accept the two calls (output capped at 512 tokens each)
    NEXORO_NVIDIA_OPTIONS       optional JSON, e.g. {"chat_template_kwargs":{"enable_thinking":false}}
                                (also accepts "reasoning_budget" and "tool_choice"; see openai_compat.py)

Call 1: the user asks for a price and a ``lookup_price`` tool is offered -> expect a valid tool call.
Call 2: the tool result is returned as a ``tool`` message -> expect a final text answer, no tool call.
Anything else fails the test with the fixed error code (never a response body) and stops: a failure
of call 1 means call 2 is never made.

Run: pytest tests/live/test_nvidia_smoke_live.py -s"""

import os

import pytest
from pydantic import SecretStr

from app.llm.contracts import ModelRequest, ModelResponse, ToolSpec, Turn
from app.llm.openai_compat import OpenAICompatibleProvider, request_options

KEY = os.environ.get("NVIDIA_API_KEY", "")
MODEL = os.environ.get("NEXORO_LIVE_MODEL", "").strip()
pytestmark = pytest.mark.skipif(
    not (KEY and MODEL and os.environ.get("NEXORO_LIVE_ALLOW_PAID") == "1"),
    reason="live NVIDIA smoke test makes two external calls: needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1",
)
TOOL = ToolSpec(
    name="lookup_price",
    description="Look up the current price of a bakery item.",
    input_schema={
        "type": "object",
        "properties": {"item": {"type": "string"}},
        "required": ["item"],
        "additionalProperties": False,
    },
)
SYSTEM = "You are a helpful bakery assistant. Use the tool when you need a price."


def test_two_calls_a_valid_tool_call_and_a_final_answer_from_the_tool_result() -> None:
    provider = OpenAICompatibleProvider(SecretStr(KEY), options=request_options(os.environ))
    calls = {"n": 0}

    def ask(turns: tuple[Turn, ...]) -> ModelResponse:
        calls["n"] += 1
        assert calls["n"] <= 2, "the smoke test is capped at two external calls"
        return provider.complete(
            ModelRequest(model=MODEL, system=SYSTEM, turns=turns, tools=(TOOL,), max_tokens=512)
        )

    question = Turn(
        role="user",
        text="What does a sourdough loaf cost? Look the price up with the tool, then tell me.",
    )
    first = ask((question,))
    print(
        f"\ncall 1: stop_reason={first.stop_reason} tool_uses={[(u.name, u.input) for u in first.tool_uses]} tokens={first.usage.input_tokens}+{first.usage.output_tokens}"
    )
    assert first.tool_uses, (
        f"call 1 returned no tool call (stop_reason={first.stop_reason}, text={first.text[:200]!r})"
    )
    use = first.tool_uses[0]
    assert (
        use.name == "lookup_price"
        and isinstance(use.input, dict)
        and isinstance(use.input.get("item"), str)
    )

    second = ask(
        (
            question,
            Turn(role="assistant", text=first.text, tool_uses=first.tool_uses),
            Turn(
                role="tool",
                tool_use_id=use.id,
                text='{"item": "sourdough loaf", "price": "4.50 EUR"}',
            ),
        )
    )
    print(
        f"call 2: stop_reason={second.stop_reason} tokens={second.usage.input_tokens}+{second.usage.output_tokens}\nANSWER: {second.text}"
    )
    assert not second.tool_uses and second.stop_reason == "end_turn" and second.text.strip()
    assert "4.5" in second.text, "the final answer does not use the tool result"
    assert calls["n"] == 2
