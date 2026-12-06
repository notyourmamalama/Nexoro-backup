# ruff: noqa: E501
"""S4-T17 (offline): a screen image reaches a SCRIPTED model through the real runner, executor and
sandbox, and clicks are bounded by the screen it was shown. The environment is scripted; no real
desktop, model or isolation boundary is exercised."""

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.execution.runner import TaskRunner
from app.llm.anthropic import AnthropicProvider
from app.llm.contracts import Image, ModelRequest, ModelResponse, ToolUse, Turn, Usage
from app.llm.fake import ScriptedProvider
from app.llm.openai_compat import OpenAICompatibleProvider
from app.tasks.models import TaskCreate
from tests.fake_environment import FakeEnvironmentBackend, screen_png
from tests.test_computer_environment import CLICK, MASTER, SHOT, TOOL_IDS, Rig
from tests.test_connectors import OWNER


def said(text: str = "", *uses: tuple[str, dict[str, Any]]) -> ModelResponse:
    return ModelResponse(
        text=text,
        tool_uses=tuple(ToolUse(id=f"u{i}-{n}", name=n, input=a) for i, (n, a) in enumerate(uses)),
        stop_reason="tool_use" if uses else "end_turn",
        usage=Usage(input_tokens=1, output_tokens=1),
        model="scripted",
    )


SEE = ("computer_screenshot", {})


def click(x: int, y: int) -> tuple[str, dict[str, Any]]:
    return ("computer_click", {"x": x, "y": y})


def run(
    backend: FakeEnvironmentBackend, *script: ModelResponse
) -> tuple[Any, Rig, ScriptedProvider, Any]:
    rig = Rig(backend)
    model = ScriptedProvider(*script)
    rig.runner = TaskRunner(rig.tasks, rig.executor, rig.sandbox, model=model)
    step = {
        "model": {
            "model": "vision",
            "prompt": "press the button",
            "max_turns": 6,
            "max_tokens": 100,
        }
    }
    task = rig.tasks.create(
        OWNER,
        TaskCreate(
            title="t",
            agent_id=rig.agent,
            tool_scope=TOOL_IDS,
            steps=[{"title": "s", "input": step}],
            max_attempts=1,
        ),
    )
    return rig.run(), rig, model, task


def test_the_model_receives_the_screen_as_an_image() -> None:
    backend = FakeEnvironmentBackend(MASTER)
    report, rig, model, task = run(backend, said("", SEE), said("done"))
    assert report.outcome == "completed"
    seen = model.requests[1].turns[-1]
    png = screen_png(640, 480)
    assert seen.image == Image(data=png, width=640, height=480)
    assert png not in seen.text and "untrusted_content" in seen.text
    assert [a["tool"] for a in backend.executed] == [SHOT]
    [step] = rig.tasks.steps(OWNER, task.id)
    stored = json.dumps(step.output)
    assert png not in stored
    [shot] = step.output["tool_calls"]
    assert len(shot["result"]["image_sha256"]) == 64


def test_only_the_latest_screen_stays_in_the_conversation() -> None:
    report, _, model, _ = run(
        FakeEnvironmentBackend(MASTER), said("", SEE), said("", SEE), said("done")
    )
    assert report.outcome == "completed"
    assert [t.image is not None for t in model.requests[2].turns if t.role == "tool"] == [
        False,
        True,
    ]


@pytest.mark.parametrize(
    ("moves", "code"),
    [
        ([click(1, 1)], "screenshot_required"),
        ([SEE, click(640, 0)], "outside_screen"),
        ([SEE, click(0, 480)], "outside_screen"),
    ],
)
def test_a_click_the_screen_does_not_support_is_refused(moves: list[Any], code: str) -> None:
    backend = FakeEnvironmentBackend(MASTER)
    report, _, model, _ = run(backend, *[said("", m) for m in moves], said("gave up"))
    assert report.outcome == "completed"
    refusal = model.requests[-1].turns[-1]
    assert (refusal.is_error, refusal.text) == (True, code)
    assert CLICK not in [a["tool"] for a in backend.executed]


@pytest.mark.parametrize(
    "bad",
    [
        {"image": "bm90IGEgcG5n"},  # not a PNG
        {"image": "!!!"},  # not base64
        {"width": 641},  # claims a size the image does not have
        {
            "width": 4000,
            "image": screen_png(4000, 480),
        },  # a provider would rescale it: coordinates would drift
    ],
)
def test_an_unusable_screenshot_never_reaches_the_model(bad: dict[str, Any]) -> None:
    report, _, model, _ = run(
        FakeEnvironmentBackend(MASTER, screen_override=bad), said("", SEE), said("done")
    )
    assert report.outcome == "failed" and len(model.requests) == 1


def _request() -> ModelRequest:
    return ModelRequest(
        model="m",
        system="s",
        max_tokens=10,
        turns=(
            Turn(role="user", text="go"),
            Turn(
                role="assistant",
                tool_uses=(
                    ToolUse(id="a", name="x", input={}),
                    ToolUse(id="b", name="y", input={}),
                ),
            ),
            Turn(
                role="tool",
                tool_use_id="a",
                text="shot",
                image=Image(data="QUJD", width=100, height=50),
            ),
            Turn(role="tool", tool_use_id="b", text="other"),
        ),
    )


def _sent(provider: type, answer: dict[str, Any]) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=answer)

    provider(SecretStr("test-key"), httpx.Client(transport=httpx.MockTransport(handle))).complete(
        _request()
    )
    return bodies[0]["messages"]


def test_anthropic_sends_the_image_inside_its_tool_result() -> None:
    answer = {
        "content": [],
        "stop_reason": "end_turn",
        "model": "m",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    first, second = _sent(AnthropicProvider, answer)[-1]["content"]
    assert first["content"] == [
        {"type": "text", "text": "shot"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}},
    ]
    assert second["content"] == "other"


def test_openai_compatible_sends_the_image_after_the_tool_results() -> None:
    answer = {
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "model": "m",
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    messages = _sent(OpenAICompatibleProvider, answer)
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert messages[-1]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,QUJD"},
    }


def test_the_token_reservation_counts_the_image() -> None:
    plain = _request().model_copy(
        update={"turns": tuple(t.model_copy(update={"image": None}) for t in _request().turns)}
    )
    extra = TaskRunner._estimate_input_tokens(_request()) - TaskRunner._estimate_input_tokens(plain)
    assert extra >= 100 * 50 // 500
