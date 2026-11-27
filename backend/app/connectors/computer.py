"""The ``computer`` connector (Stage 3 M1): screenshot, click and type inside the task's own sandbox
environment. It is an ordinary connector, so every existing control applies unchanged: the agent
must be granted the connection, the skill must require the tool, the task must declare it in scope,
the call is budgeted and audited, and ``ToolRisk`` decides about human approval.

It talks to no remote service and holds no credential. The executor hands it the live
``SandboxContext``; the environment inside it mints the per-action credential (see
``app.sandbox.environment``). The model supplies coordinates and text only, never an identity: the
input schemas forbid any other property.

shortcut: a connection is required by the executor and the connector has no secret, so a connection
holds a fixed placeholder key; add ``AuthType.NONE`` (a schema change) before real use.
Not registered in the production registry: no real environment backend exists yet."""

from collections.abc import Sequence
from typing import Any

from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, TokenSet

CONNECTOR_ID = "computer"
SCOPE = "computer.use"
PLACEHOLDER_KEY = "environment-managed"  # noqa: S105 - not a credential: the connector has none
_COORD: dict[str, Any] = {"type": "integer", "minimum": 0, "maximum": 10_000}
_OBSERVATION: dict[str, Any] = {
    "type": "object",
    "properties": {
        "frame": {"type": "integer"},
        "clicked": {"type": "array", "items": {"type": "integer"}},
        "typed": {"type": "integer"},
    },
}


def _tool(
    name: str, description: str, risk: ToolRisk, properties: dict[str, Any]
) -> ToolDefinition:
    return ToolDefinition(
        id=f"computer.{name}",
        name=name,
        description=description,
        connector_id=CONNECTOR_ID,
        input_schema={
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
        output_schema=_OBSERVATION,
        required_scopes=(SCOPE,),
        risk=risk,
        isolation="microvm",  # model-driven GUI actions never run behind a weaker boundary
    )


SPEC = ConnectorSpec(
    id=CONNECTOR_ID,
    name="Computer",
    description="The agent's own isolated desktop environment for this task.",
    auth_type=AuthType.API_KEY,
    scopes={SCOPE: "Observe and act inside this task's isolated environment"},
)
TOOLS = (
    _tool("screenshot", "Observe the screen.", ToolRisk.READ, {}),
    _tool("click", "Click at a screen position.", ToolRisk.WRITE, {"x": _COORD, "y": _COORD}),
    _tool(
        "type",
        "Type text into the focused control.",
        ToolRisk.WRITE,
        {"text": {"type": "string", "maxLength": 2000}},
    ),
)


class ComputerProvider:
    spec = SPEC
    tools: tuple[ToolDefinition, ...] = TOOLS
    configured = True

    def authorization_url(self, *, state: str, code_challenge: str, scopes: Sequence[str]) -> str:
        raise ProviderError("not_supported")

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        raise ProviderError("not_supported")

    def refresh(self, refresh_token: str) -> TokenSet:
        raise ProviderError("not_supported")

    def revoke(self, token: str) -> None:
        return None

    def validate_key(self, api_key: str) -> None:
        if api_key != PLACEHOLDER_KEY:
            raise ProviderError("invalid_key")

    def register_webhook(self, api_key: str, url: str) -> str:
        raise ProviderError("not_supported")

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        raise ProviderError("environment_required")  # only ever runs inside an environment

    def execute_in_environment(
        self, context: Any, tool_id: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        environment = getattr(context, "environment", None)
        if environment is None:
            raise ProviderError("environment_unavailable")
        try:
            result: dict[str, Any] = environment.act({"tool": tool_id, **args})
        except Exception as error:  # the environment's refusal code is fixed; nothing else escapes
            code = getattr(error, "code", None)
            raise ProviderError(code if isinstance(code, str) else "environment_error") from None
        return result
