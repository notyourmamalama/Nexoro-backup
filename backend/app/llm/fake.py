"""A scripted provider for tests and offline development: no network, no randomness."""

from collections import deque

from app.llm.contracts import ModelError, ModelRequest, ModelResponse


class ScriptedProvider:
    name = "scripted"

    def __init__(self, *script: ModelResponse | ModelError) -> None:
        self._script = deque(script)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._script:
            raise ModelError("script_exhausted")
        item = self._script.popleft()
        if isinstance(item, ModelError):
            raise item
        return item
