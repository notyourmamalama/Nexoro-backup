"""The ``computer`` connector (Stage 3 M1): screenshot, click and type inside the task's own sandbox
environment. It is an ordinary connector, so every existing control applies unchanged: the agent
must be granted the connection, the skill must require the tool, the task must declare it in scope,
the call is budgeted and audited, and ``ToolRisk`` decides about human approval: click and type are
SENSITIVE, and their approval also binds the screen (``approval_facts``).

It talks to no remote service and holds no credential. The executor hands it the live
``SandboxContext``; the environment inside it mints the per-action credential (see
``app.sandbox.environment``). The model supplies coordinates and text only, never an identity: the
input schemas forbid any other property.

shortcut: a connection is required by the executor and the connector has no secret, so a connection
holds a fixed placeholder key; add ``AuthType.NONE`` (a schema change) before real use.
Registered only when ``NEXORO_DESKTOPS=on`` (see ``app.execution.runtime``). Where a person cannot
review the screen (``app.sandbox.screen_view`` not set up) the executor lets only the screenshot
run."""

import base64
import binascii
import hashlib
import struct
from collections.abc import Sequence
from typing import Any

from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, TokenSet
from app.sandbox.browser_driver import MAX_TYPED, plain_text

CONNECTOR_ID = "computer"
SCREENSHOT = "computer.screenshot"
ACTIONS = ("computer.click", "computer.type")  # change something: a person approves each one
SCOPE = "computer.use"
PLACEHOLDER_KEY = "environment-managed"  # noqa: S105 - not a credential: the connector has none
_COORD: dict[str, Any] = {"type": "integer", "minimum": 0, "maximum": 10_000}
# larger images are rescaled by model providers, so the model's coordinates would no longer match
MAX_WIDTH, MAX_HEIGHT = 1280, 800
MAX_IMAGE_CHARS = 800_000  # base64: inside one tool result's output limit
_SCREEN: dict[str, Any] = {
    "type": "object",
    "properties": {
        "frame": {"type": "integer"},
        "width": {"type": "integer", "minimum": 1, "maximum": MAX_WIDTH},
        "height": {"type": "integer", "minimum": 1, "maximum": MAX_HEIGHT},
        "image": {"type": "string", "maxLength": MAX_IMAGE_CHARS},
    },
    "required": ["frame", "width", "height", "image"],
    "additionalProperties": False,
}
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
        output_schema=_SCREEN if name == "screenshot" else _OBSERVATION,
        untrusted_output=name == "screenshot",  # whatever is on the screen is external content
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
    _tool(
        "click",
        "Click at a screen position. A person approves it first.",
        ToolRisk.SENSITIVE,
        {"x": _COORD, "y": _COORD},
    ),
    _tool(
        "type",
        "Type text into the focused control. A person approves it first.",
        ToolRisk.SENSITIVE,
        {"text": {"type": "string", "maxLength": MAX_TYPED}},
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

    def approval_facts(
        self, context: Any, tool_id: str, args: dict[str, Any]
    ) -> tuple[dict[str, Any], bool] | None:
        """Before an action is approved or run: check it against the screen the model saw, then
        look again. Returns (the screen as it is NOW, whether it differs from what the model saw);
        None for a tool that needs no screen. Only a hash and the size leave this method."""
        if tool_id not in ACTIONS:
            return None
        if getattr(context, "screen", None) is None:  # act only on a screen that was observed
            raise ProviderError("screenshot_required")
        width, height, seen = context.screen
        if tool_id == "computer.click" and not (args["x"] < width and args["y"] < height):
            raise ProviderError("outside_screen")
        if tool_id == "computer.type" and not plain_text(args["text"]):
            raise ProviderError("text_refused")  # nobody is asked to approve what cannot be read
        width, height, now = _screen(_act(context, {"tool": SCREENSHOT}))
        changed = now != seen
        if changed:
            context.screen = None  # the model must look again
        screen = {"sha256": now, "width": width, "height": height}
        return {"session": str(context.session_id), "screen": screen}, changed

    def execute_in_environment(
        self, context: Any, tool_id: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_id != SCREENSHOT and getattr(context, "screen", None) is None:
            raise ProviderError("screenshot_required")
        result = _act(context, {"tool": tool_id, **args})
        if tool_id == SCREENSHOT:
            context.screen = _screen(result)
        return result


def _act(context: Any, action: dict[str, Any]) -> dict[str, Any]:
    environment = getattr(context, "environment", None)
    if environment is None:
        raise ProviderError("environment_unavailable")
    try:
        result: dict[str, Any] = environment.act(action)
    except Exception as error:  # the environment's refusal code is fixed; nothing else escapes
        code = getattr(error, "code", None)
        raise ProviderError(code if isinstance(code, str) else "environment_error") from None
    return result


def _screen(result: dict[str, Any]) -> tuple[int, int, str]:
    """(width, height, sha256), only for a PNG of exactly the size claimed and within bounds."""
    try:
        data = base64.b64decode(result["image"], validate=True)
        size = (int(result["width"]), int(result["height"]))
        real = struct.unpack(">II", data[16:24])
    except (KeyError, TypeError, ValueError, binascii.Error, struct.error):
        raise ProviderError("invalid_screenshot") from None
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or real != size:
        raise ProviderError("invalid_screenshot")
    if not (0 < size[0] <= MAX_WIDTH and 0 < size[1] <= MAX_HEIGHT):
        raise ProviderError("invalid_screenshot")
    return (*size, hashlib.sha256(data).hexdigest())
