# ruff: noqa: E501 - prose docstrings
"""OpenAI-compatible Chat Completions adapter over httpx. It serves NVIDIA's hosted NIM endpoint
(``https://integrate.api.nvidia.com/v1``) today and any provider that speaks the same
protocol later; a vendor is just a ``(name, base_url)`` pair.

Same rules as the Anthropic adapter: the key is handed in as a ``SecretStr`` by whoever wires the
runtime, travels only in the ``Authorization`` header, and never appears in a log, a ``repr``, a
request body or an error. Every failure becomes a fixed ``ModelError`` code; a provider's response
body is never echoed."""

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx
from pydantic import SecretStr, ValidationError

from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse, Turn, Usage

NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
_FINISH = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
}
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)

OPTIONS_VARIABLE = "NEXORO_NVIDIA_OPTIONS"
_TOOL_CHOICES = frozenset({"auto", "none", "required"})


def request_options(environ: Mapping[str, str]) -> dict[str, Any]:
    """Optional extra request fields from ``NEXORO_NVIDIA_OPTIONS`` (a JSON object), limited to the
    ones NVIDIA documents for its reasoning models: ``chat_template_kwargs`` (for example
    ``{"enable_thinking": false}``), ``reasoning_budget`` (-1 to 32768) and ``tool_choice``. Anything
    else is refused at startup, so no arbitrary field can reach the provider and nothing is sent
    unless it is configured. Never holds a credential."""
    raw = environ.get(OPTIONS_VARIABLE, "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError(f"{OPTIONS_VARIABLE} must be a JSON object") from None
    if not isinstance(data, dict) or not set(data) <= {
        "chat_template_kwargs",
        "reasoning_budget",
        "tool_choice",
    }:
        raise ValueError(
            f"{OPTIONS_VARIABLE} may only set chat_template_kwargs, reasoning_budget, tool_choice"
        )
    kwargs = data.get("chat_template_kwargs")
    if kwargs is not None and not (
        isinstance(kwargs, dict)
        and all(isinstance(k, str) and isinstance(v, bool | int | str) for k, v in kwargs.items())
    ):
        raise ValueError("chat_template_kwargs must be a flat object of simple values")
    budget = data.get("reasoning_budget")
    if budget is not None and not (
        isinstance(budget, int) and not isinstance(budget, bool) and -1 <= budget <= 32768
    ):
        raise ValueError("reasoning_budget must be an integer from -1 to 32768")
    if "tool_choice" in data and data["tool_choice"] not in _TOOL_CHOICES:
        raise ValueError("tool_choice must be auto, none or required")
    return dict(data)


def _messages(request: ModelRequest) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": request.system}]
    for turn in request.turns:
        out.append(_message(turn))
    return out


def _message(turn: Turn) -> dict[str, Any]:
    if turn.role == "tool":
        return {"role": "tool", "tool_call_id": turn.tool_use_id, "content": turn.text or " "}
    if turn.role == "assistant":
        message: dict[str, Any] = {"role": "assistant", "content": turn.text or None}
        if turn.tool_uses:
            message["tool_calls"] = [
                {
                    "id": u.id,
                    "type": "function",
                    "function": {"name": u.name, "arguments": json.dumps(u.input)},
                }
                for u in turn.tool_uses
            ]
        return message
    return {"role": "user", "content": turn.text}


class OpenAICompatibleProvider:
    def __init__(
        self,
        api_key: SecretStr,
        client: httpx.Client | None = None,
        base_url: str = NVIDIA_URL,
        name: str = "nvidia",
        options: Mapping[str, Any] | None = None,
    ) -> None:
        if not base_url.startswith("https://") or not api_key.get_secret_value():
            raise ValueError("an https endpoint and an API key are required")
        self.name = name
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._options = dict(options or {})
        self._client = client or httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0))

    def __repr__(self) -> str:  # the key is never shown
        return f"<OpenAICompatibleProvider {self.name}>"

    def complete(self, request: ModelRequest) -> ModelResponse:
        body: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "messages": _messages(request),
            "stream": False,  # one JSON body: NVIDIA's reasoning models document stream=true as the default
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in request.tools
            ]
        for key, value in self._options.items():
            if key != "tool_choice" or request.tools:  # tool_choice only makes sense with tools
                body[key] = value
        try:
            http = self._client.post(
                f"{self._base}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
            )
        except httpx.HTTPError:
            raise ModelError("provider_unavailable", retryable=True) from None
        if http.status_code == 429:
            raise ModelError("rate_limited", retryable=True)
        if http.status_code >= 500:
            raise ModelError("provider_unavailable", retryable=True)
        if http.status_code in (401, 403):
            raise ModelError("provider_auth")
        if http.status_code == 404:
            raise ModelError("model_not_found")  # an unknown model id or endpoint: never retried
        if http.status_code != 200:
            raise ModelError("provider_rejected")
        try:
            data = http.json()
            choice = data["choices"][0]
            message = choice["message"]
            text = _THINK.sub("", message.get("content") or "").strip()
            uses = tuple(
                ToolUse(
                    id=call["id"],
                    name=call["function"]["name"],
                    input=json.loads(call["function"].get("arguments") or "{}"),
                )
                for call in message.get("tool_calls") or []
            )
            finish = _FINISH.get(choice.get("finish_reason") or "stop", "end_turn")
            if uses:
                finish = "tool_use"
            usage = Usage(
                input_tokens=data["usage"]["prompt_tokens"],
                output_tokens=data["usage"]["completion_tokens"],
            )
            return ModelResponse(
                text=text,
                tool_uses=uses,
                stop_reason=finish,
                usage=usage,
                model=str(data.get("model") or request.model),
            )
        except (ValueError, KeyError, IndexError, TypeError, ValidationError):
            raise ModelError("provider_bad_response") from None
