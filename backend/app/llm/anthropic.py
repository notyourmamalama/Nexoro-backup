"""Anthropic Messages API adapter over httpx (already a dependency: no vendor SDK is added).

The API key is handed in as a ``SecretStr`` by whoever wires the runtime; this module never reads
the environment or a file, never logs a request or response and never puts a provider body into an
error: every failure becomes a fixed ``ModelError`` code."""

from typing import Any

import httpx
from pydantic import SecretStr, ValidationError

from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse, Turn, Usage

API_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
_STOP = {"end_turn": "end_turn", "stop_sequence": "end_turn", "tool_use": "tool_use"}


def _messages(turns: tuple[Turn, ...]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for turn in turns:
        if turn.role == "tool":  # consecutive results travel in ONE user message
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": turn.tool_use_id,
                "content": turn.text,
                "is_error": turn.is_error,
            }
            if turn.image is not None:
                source = {
                    "type": "base64",
                    "media_type": turn.image.media_type,
                    "data": turn.image.data,
                }
                block["content"] = [
                    {"type": "text", "text": turn.text},
                    {"type": "image", "source": source},
                ]
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        blocks: list[dict[str, Any]] = [{"type": "text", "text": turn.text}] if turn.text else []
        blocks += [
            {"type": "tool_use", "id": u.id, "name": u.name, "input": u.input}
            for u in turn.tool_uses
        ]
        out.append({"role": turn.role, "content": blocks or [{"type": "text", "text": " "}]})
    return out


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: SecretStr,
        client: httpx.Client | None = None,
        base_url: str = API_URL,
    ) -> None:
        if not base_url.startswith("https://") or not api_key.get_secret_value():
            raise ValueError("an https endpoint and an API key are required")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))

    def __repr__(self) -> str:  # the key is never shown
        return "<AnthropicProvider>"

    def complete(self, request: ModelRequest) -> ModelResponse:
        body: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": _messages(request.turns),
        }
        if request.tools:
            body["tools"] = [t.model_dump() for t in request.tools]
        try:
            http = self._client.post(
                f"{self._base}/v1/messages",
                json=body,
                headers={
                    "x-api-key": self._key.get_secret_value(),
                    "anthropic-version": API_VERSION,
                },
            )
        except httpx.HTTPError:
            raise ModelError("provider_unavailable", retryable=True) from None
        if http.status_code == 429 or http.status_code == 529:
            raise ModelError("rate_limited", retryable=True)
        if http.status_code >= 500:
            raise ModelError("provider_unavailable", retryable=True)
        if http.status_code in (401, 403):
            raise ModelError("provider_auth")
        if http.status_code != 200:
            raise ModelError("provider_rejected")
        try:
            data = http.json()
            blocks = data["content"]
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            uses = tuple(
                ToolUse(id=b["id"], name=b["name"], input=b["input"])
                for b in blocks
                if b["type"] == "tool_use"
            )
            usage = Usage(
                input_tokens=data["usage"]["input_tokens"],
                output_tokens=data["usage"]["output_tokens"],
            )
            stop = (
                "max_tokens" if data["stop_reason"] == "max_tokens" else _STOP[data["stop_reason"]]
            )
            return ModelResponse(
                text=text, tool_uses=uses, stop_reason=stop, usage=usage, model=str(data["model"])
            )
        except (ValueError, KeyError, TypeError, ValidationError):
            raise ModelError("provider_bad_response") from None
