# ruff: noqa: E501
"""The OpenAI-compatible (NVIDIA NIM) adapter and its wiring: mocked HTTP only, no network and no
real key. A live smoke test needs NVIDIA_API_KEY and NEXORO_LIVE_MODEL."""

import json
import logging
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelError, ModelRequest, ToolSpec, ToolUse, Turn
from app.llm.openai_compat import NVIDIA_URL, OpenAICompatibleProvider
from tests.orchestration_world import OrchestrationWorld
from tests.test_delegation import agent_messages, chat, drain

SECRET = "nvapi-super-secret-key"
MODEL = "vendor/some-model"
REQUEST = ModelRequest(
    model=MODEL, system="sys", turns=(Turn(role="user", text="hi"),), max_tokens=64
)


def ok(content: str | None = "hello", **message: Any) -> dict[str, Any]:
    return {
        "model": MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content, **message},
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
    }


def provider(handler: Any) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        SecretStr(SECRET), httpx.Client(transport=httpx.MockTransport(handler))
    )


def test_a_text_reply_is_mapped_and_the_key_travels_only_in_the_header() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"], seen["body"] = (
            str(request.url),
            dict(request.headers),
            json.loads(request.content),
        )
        return httpx.Response(200, json=ok("Hello Aarav"))

    out = provider(handler).complete(REQUEST)
    assert (
        out.text,
        out.stop_reason,
        out.usage.input_tokens,
        out.usage.output_tokens,
        out.model,
    ) == ("Hello Aarav", "end_turn", 12, 5, MODEL)
    assert (
        seen["url"] == f"{NVIDIA_URL}/chat/completions"
        and seen["headers"]["authorization"] == f"Bearer {SECRET}"
    )
    assert seen["body"]["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    assert (
        seen["body"]["model"] == MODEL
        and seen["body"]["max_tokens"] == 64
        and "tools" not in seen["body"]
    )
    assert SECRET not in json.dumps(seen["body"]) and SECRET not in repr(provider(handler))


def test_tool_calls_round_trip_in_the_openai_shape() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "t", "arguments": '{"x": 1}'},
        }
        return httpx.Response(
            200,
            json={
                **ok(None, tool_calls=[call]),
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                    }
                ],
            },
        )

    spec = ToolSpec(name="t", description="d", input_schema={"type": "object"})
    turns = (
        Turn(role="user", text="q"),
        Turn(role="assistant", tool_uses=(ToolUse(id="a", name="t", input={"y": 2}),)),
        Turn(role="tool", tool_use_id="a", text="result"),
    )
    out = provider(handler).complete(REQUEST.model_copy(update={"turns": turns, "tools": (spec,)}))
    assert (
        out.stop_reason == "tool_use"
        and out.tool_uses[0].input == {"x": 1}
        and out.tool_uses[0].name == "t"
    )
    sent = bodies[0]
    assert sent["tools"] == [
        {
            "type": "function",
            "function": {"name": "t", "description": "d", "parameters": {"type": "object"}},
        }
    ]
    assert sent["messages"][2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "t", "arguments": '{"y": 2}'}}
        ],
    }
    assert sent["messages"][3] == {"role": "tool", "tool_call_id": "a", "content": "result"}


def test_reasoning_blocks_are_not_shown_as_the_answer_and_truncation_is_reported() -> None:
    body = {
        **ok("<think>private chain of thought</think>The answer."),
        "choices": [
            {
                "finish_reason": "length",
                "message": {"role": "assistant", "content": "<think>x</think>cut off"},
            }
        ],
    }
    out = provider(lambda r: httpx.Response(200, json=body)).complete(REQUEST)
    assert (out.text, out.stop_reason) == ("cut off", "max_tokens")
    assert (
        provider(lambda r: httpx.Response(200, json=ok("<think>x</think>The answer.")))
        .complete(REQUEST)
        .text
        == "The answer."
    )


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (429, "rate_limited", True),
        (503, "provider_unavailable", True),
        (500, "provider_unavailable", True),
        (401, "provider_auth", False),
        (403, "provider_auth", False),
        (404, "model_not_found", False),
        (400, "provider_rejected", False),
    ],
)
def test_http_failures_become_fixed_codes_and_never_echo_the_body(
    status: int, code: str, retryable: bool
) -> None:
    with pytest.raises(ModelError) as raised:
        provider(lambda r: httpx.Response(status, text=f"LEAKY {SECRET}")).complete(REQUEST)
    assert (
        (raised.value.code, raised.value.retryable) == (code, retryable)
        and "LEAKY" not in str(raised.value)
        and SECRET not in str(raised.value)
    )


def test_a_timeout_or_network_error_is_retryable_and_a_malformed_success_is_a_bad_response() -> (
    None
):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ModelError) as slow:
        provider(down).complete(REQUEST)
    assert (slow.value.code, slow.value.retryable) == ("provider_unavailable", True)
    bodies: list[dict[str, Any]] = [{"choices": []}, {"nope": 1}, ok("x") | {"usage": {}}]
    for body in bodies:
        with pytest.raises(ModelError) as bad:
            provider(lambda r, b=body: httpx.Response(200, json=b)).complete(REQUEST)
        assert bad.value.code == "provider_bad_response"
    with pytest.raises(ModelError):
        provider(lambda r: httpx.Response(200, text="not json")).complete(REQUEST)


def test_an_https_endpoint_and_a_key_are_required_and_the_provider_is_registered() -> None:
    with pytest.raises(ValueError, match="https"):
        OpenAICompatibleProvider(SecretStr("k"), base_url="http://example.test")
    with pytest.raises(ValueError, match="https"):
        OpenAICompatibleProvider(SecretStr(""))
    assert "nvidia" in SUPPORTED_PROVIDERS and "anthropic" in SUPPORTED_PROVIDERS


# ---------------------------------------------------------------------------- the Lead Agent flow


def world_over(monkeypatch: pytest.MonkeyPatch, handler: Any) -> OrchestrationWorld:
    """The in-memory services with the REAL adapter over a mocked HTTP transport."""
    monkeypatch.setitem(
        SUPPORTED_PROVIDERS,
        "nvidia",
        lambda key: OpenAICompatibleProvider(
            key, httpx.Client(transport=httpx.MockTransport(handler))
        ),
    )
    return OrchestrationWorld({"NVIDIA_API_KEY": SECRET, "NEXORO_LIVE_MODEL": MODEL})


def test_the_lead_agent_answers_through_the_gateway_and_the_real_adapter_and_the_reply_is_persisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            {
                "url": str(request.url),
                "auth": request.headers["authorization"],
                "body": json.loads(request.content),
            }
        )
        return httpx.Response(200, json=ok("Hello Aarav, I am your Lead Agent."))

    world = world_over(monkeypatch, handler)
    assert world.gateway is not None and SECRET not in json.dumps(world.model_name)
    principal, cid = chat(world, "Hi Lead Agent")
    drain(world, principal)
    assert agent_messages(world, principal, cid) == ["Hello Aarav, I am your Lead Agent."]
    task = next(iter(world.tasks.list_tasks(principal, limit=50)))
    assert task.status.value == "completed"
    sent = calls[0]
    assert (
        sent["url"].endswith("/chat/completions")
        and sent["auth"] == f"Bearer {SECRET}"
        and sent["body"]["model"] == MODEL
    )
    assert (
        "Lead Agent" in sent["body"]["messages"][0]["content"]
    )  # the agent's own instructions travelled as the system prompt
    stored = [m.content for m in world.memory.messages(principal, cid, 100, None)]
    assert SECRET not in json.dumps(stored) + task.model_dump_json()  # the key is never stored


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "provider_auth"), (429, "rate_limited"), (404, "model_not_found")],
)
def test_provider_failures_surface_honestly_and_never_become_a_fake_reply(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    world = world_over(monkeypatch, lambda r: httpx.Response(status, text="PROVIDER-BODY"))
    principal, cid = chat(world, "hello")
    drain(world, principal)
    assert agent_messages(world, principal, cid) == []  # no agent message was invented
    tasks = world.tasks.list_tasks(principal, limit=50)
    assert expected in {t.error_code for t in tasks}  # the fixed code, not the provider's body
    shown = json.dumps([m.content for m in world.memory.messages(principal, cid, 100, None)])
    shown += "".join(t.model_dump_json() for t in tasks)
    assert "PROVIDER-BODY" not in shown and SECRET not in caplog.text + shown


# ------------------------------------------------------------------ NVIDIA reasoning models: stream, options, two-call tool loop

OPTIONS = {"chat_template_kwargs": {"enable_thinking": False}, "tool_choice": "auto"}
LOOKUP = ToolSpec(
    name="lookup_price",
    description="Price of an item",
    input_schema={
        "type": "object",
        "properties": {"item": {"type": "string"}},
        "required": ["item"],
    },
)


def test_streaming_is_always_disabled_and_nothing_extra_is_sent_unless_configured() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=ok())

    provider(handler).complete(REQUEST)
    assert seen[0]["stream"] is False
    assert set(seen[0]) == {
        "model",
        "max_tokens",
        "messages",
        "stream",
    }  # no tools, no options, no temperature


def test_documented_options_are_serialised_and_tool_choice_only_travels_with_tools() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=ok())

    configured = OpenAICompatibleProvider(
        SecretStr(SECRET),
        httpx.Client(transport=httpx.MockTransport(handler)),
        options={**OPTIONS, "reasoning_budget": 256},
    )
    configured.complete(REQUEST)  # no tools
    configured.complete(REQUEST.model_copy(update={"tools": (LOOKUP,)}))
    assert "tool_choice" not in seen[0] and seen[0]["chat_template_kwargs"] == {
        "enable_thinking": False
    }
    assert (
        seen[1]["tool_choice"] == "auto"
        and seen[1]["reasoning_budget"] == 256
        and seen[1]["stream"] is False
    )
    assert SECRET not in json.dumps(seen)  # the key is never in a body


def test_the_two_call_tool_loop_round_trips_and_reasoning_text_never_becomes_the_answer() -> None:
    bodies: list[dict[str, Any]] = []
    call = {
        "id": "call_9",
        "type": "function",
        "function": {"name": "lookup_price", "arguments": '{"item": "sourdough"}'},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:  # call 1: a tool call, with reasoning in its own field
            message = {
                "role": "assistant",
                "content": None,
                "reasoning_content": "I should look it up",
                "tool_calls": [call],
            }
            return httpx.Response(
                200, json={**ok(), "choices": [{"finish_reason": "tool_calls", "message": message}]}
            )
        message = {
            "role": "assistant",
            "content": "Sourdough costs 4.50 EUR.",
            "reasoning_content": "The tool said 4.50",
        }
        return httpx.Response(
            200, json={**ok(), "choices": [{"finish_reason": "stop", "message": message}]}
        )

    configured = OpenAICompatibleProvider(
        SecretStr(SECRET), httpx.Client(transport=httpx.MockTransport(handler)), options=OPTIONS
    )
    first = configured.complete(
        REQUEST.model_copy(
            update={"turns": (Turn(role="user", text="price of sourdough?"),), "tools": (LOOKUP,)}
        )
    )
    assert (
        first.stop_reason == "tool_use"
        and first.text == ""
        and first.tool_uses[0].input == {"item": "sourdough"}
    )
    turns = (
        Turn(role="user", text="price of sourdough?"),
        Turn(role="assistant", text=first.text, tool_uses=first.tool_uses),
        Turn(role="tool", tool_use_id=first.tool_uses[0].id, text='{"price": "4.50 EUR"}'),
    )
    second = configured.complete(REQUEST.model_copy(update={"turns": turns, "tools": (LOOKUP,)}))
    assert (
        second.stop_reason == "end_turn"
        and second.text == "Sourdough costs 4.50 EUR."
        and not second.tool_uses
    )
    messages = bodies[1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool"]
    assert messages[2]["tool_calls"][0]["id"] == "call_9" and messages[3] == {
        "role": "tool",
        "tool_call_id": "call_9",
        "content": '{"price": "4.50 EUR"}',
    }
    assert all(b["stream"] is False and b["tool_choice"] == "auto" for b in bodies)


def test_a_reasoning_model_that_runs_out_of_tokens_is_reported_as_truncated_not_as_an_answer() -> (
    None
):
    message = {
        "role": "assistant",
        "content": "",
        "reasoning_content": "thinking about it for a long time",
    }
    out = provider(
        lambda r: httpx.Response(
            200, json={**ok(), "choices": [{"finish_reason": "length", "message": message}]}
        )
    ).complete(REQUEST)
    assert (
        out.stop_reason == "max_tokens" and out.text == ""
    )  # the runner turns this into model_output_truncated


def test_tool_arguments_that_are_not_json_are_a_bad_response() -> None:
    call = {
        "id": "c",
        "type": "function",
        "function": {"name": "lookup_price", "arguments": "{not json"},
    }
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    with pytest.raises(ModelError) as raised:
        provider(
            lambda r: httpx.Response(
                200, json={**ok(), "choices": [{"finish_reason": "tool_calls", "message": message}]}
            )
        ).complete(REQUEST)
    assert raised.value.code == "provider_bad_response"


def test_nvidia_options_are_limited_to_the_documented_fields_and_validated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm.openai_compat import OPTIONS_VARIABLE, request_options

    assert request_options({}) == {} and request_options({OPTIONS_VARIABLE: " "}) == {}
    good = '{"chat_template_kwargs": {"enable_thinking": false}, "reasoning_budget": -1, "tool_choice": "auto"}'
    assert request_options({OPTIONS_VARIABLE: good})["chat_template_kwargs"] == {
        "enable_thinking": False
    }
    for bad in (
        "not json",
        "[]",
        '{"temperature": 0.2}',
        '{"stream": true}',
        '{"tools": []}',
        '{"tool_choice": "weird"}',
        '{"reasoning_budget": 99999}',
        '{"reasoning_budget": true}',
        '{"chat_template_kwargs": {"a": {"b": 1}}}',
        '{"chat_template_kwargs": []}',
    ):
        with pytest.raises(ValueError):
            request_options({OPTIONS_VARIABLE: bad})
    monkeypatch.setenv(OPTIONS_VARIABLE, good)  # the registered nvidia factory picks the options up
    built = SUPPORTED_PROVIDERS["nvidia"](SecretStr(SECRET))
    assert isinstance(built, OpenAICompatibleProvider) and built._options["reasoning_budget"] == -1


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "auth_failed"),
        (403, "auth_failed"),
        (404, "model_not_found"),
        (429, "rate_limited"),
        (500, "provider_outage"),
        (503, "provider_outage"),
        (504, "gateway_timeout"),
        (400, "provider_rejected"),
    ],
)
def test_a_failed_request_is_logged_with_a_sanitized_category_status_and_duration(
    status: int, category: str, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.WARNING, logger="nexoro.llm.openai_compat"),
        pytest.raises(ModelError),
    ):
        provider(lambda r: httpx.Response(status, text=f"LEAKY {SECRET}")).complete(REQUEST)
    [line] = [r.getMessage() for r in caplog.records]
    assert f"category={category}" in line and f"status={status}" in line and "elapsed_ms=" in line
    assert "LEAKY" not in line and SECRET not in line and "Bearer" not in line


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (httpx.ReadTimeout("slow"), "gateway_timeout"),
        (httpx.ConnectTimeout("slow"), "gateway_timeout"),
        (httpx.ConnectError("refused"), "provider_unavailable"),
    ],
)
def test_a_transport_failure_is_told_apart_in_the_log_and_keeps_its_retryable_code(
    error: httpx.HTTPError, category: str, caplog: pytest.LogCaptureFixture
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise error

    with (
        caplog.at_level(logging.WARNING, logger="nexoro.llm.openai_compat"),
        pytest.raises(ModelError) as raised,
    ):
        provider(down).complete(REQUEST)
    [line] = [r.getMessage() for r in caplog.records]
    assert (raised.value.code, raised.value.retryable) == (
        "provider_unavailable",
        True,
    )  # escalation still sees the same code
    assert (
        f"category={category}" in line
        and f"exception={type(error).__name__}" in line
        and "status=-" in line
    )
    assert (
        SECRET not in line and "slow" not in line and "refused" not in line
    )  # the exception CLASS only, never its text


def test_a_successful_request_logs_nothing_at_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="nexoro.llm.openai_compat"):
        provider(lambda r: httpx.Response(200, json=ok())).complete(REQUEST)
    assert caplog.records == []
