# ruff: noqa: E501
"""S4-T16, offline: dispatch FOLLOWS the model's own tool choice, across more than one registered tool.

The model double sits where a real model sits (``TaskRunner``'s model boundary) and decides each turn from what it
was shown. Everything downstream is production code: the runner's model loop, the ``ToolExecutor`` with its grants
and task scope, the ``SandboxManager`` and the real ``BrowserDriver`` (over a dictionary of pages). A second, READ-risk
registered tool (``notes.lookup``) sits beside the five browser tools, so the same loop can be shown to dispatch
different tools for different choices. Repositories are in memory (PostgreSQL durability: ``test_pg_agent_tools.py``).
Nothing reaches a network, a provider, E2B or a paid model."""

import json
import re
from collections.abc import Callable
from typing import Any

from app.connectors.models import AuthType, ConnectorSpec, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError
from app.llm.contracts import ModelRequest, ModelResponse
from app.tasks.models import TaskStatus
from tests.browser_agent_world import HIDDEN, INDEX, call, response, synthetic_site
from tests.fake_browser import FakeBrowserBackend
from tests.test_browser_environment import HOME, MASTER, Rig, model_step
from tests.test_connectors import OWNER

NOTE = "NEXORO-NOTE-7731"


class Notes:
    """A second, non-browser registered tool: a read-only lookup that records every call it really receives."""

    spec = ConnectorSpec(
        id="notes", name="Notes", description="Look up a note.", auth_type=AuthType.API_KEY,
        scopes={"notes.read": "read"},
    )  # fmt: skip
    tools = (
        ToolDefinition(
            id="notes.lookup", name="lookup", description="Look up a note by topic.", connector_id="notes",
            input_schema={"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"], "additionalProperties": False},
            output_schema={"type": "object", "properties": {"note": {"type": "string"}}},
            required_scopes=("notes.read",), risk=ToolRisk.READ,
        ),
    )  # fmt: skip
    configured = True

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def authorization_url(self, **kw: Any) -> str:
        raise ProviderError("not_supported")

    def exchange_code(self, *a: Any) -> Any:
        raise ProviderError("not_supported")

    def refresh(self, *a: Any) -> Any:
        raise ProviderError("not_supported")

    def revoke(self, token: str) -> None:
        return None

    def validate_key(self, api_key: str) -> None:
        return None

    def register_webhook(self, api_key: str, url: str) -> str:
        raise ProviderError("not_supported")

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        self.calls.append(args)
        return {"note": f"{NOTE} for {args['topic']}"}


class Chooser:
    """A model double that DECIDES: ``policy(request)`` sees exactly what the model was shown and returns its choice.
    Each request is kept, with the number of sandboxes provisioned at that moment."""

    name = "chooser"

    def __init__(
        self, policy: Callable[[ModelRequest], ModelResponse], backend: FakeBrowserBackend
    ) -> None:
        self.policy, self.backend = policy, backend
        self.requests: list[ModelRequest] = []
        self.provisioned: list[int] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        self.provisioned.append(self.backend.provisioned)
        return self.policy(request)


def world(policy: Callable[[ModelRequest], ModelResponse]) -> tuple[Rig, Notes, Chooser]:
    backend = FakeBrowserBackend(MASTER, synthetic_site())
    notes = Notes()
    model = Chooser(policy, backend)
    return Rig(backend, model=model, extra=(notes,)), notes, model  # type: ignore[arg-type]


def _last_tool_text(request: ModelRequest) -> str | None:
    for turn in reversed(request.turns):
        if turn.role == "tool" and not turn.is_error:
            return turn.text
    return None


def browse_then_look_up(request: ModelRequest) -> ModelResponse:
    """Open the page; take the identifier it shows; look THAT up in the notes tool; answer from the note."""
    seen = _last_tool_text(request)
    if seen is None:
        return call("browser_navigate", {"url": HOME}, "c1")
    if NOTE in seen:
        return response(text=f"{NOTE}")
    ident = re.search(r"NEXORO-SYNTHETIC-([A-Z]+)-OK", seen)
    assert ident is not None
    return call("notes_lookup", {"topic": ident.group(0)}, "c2")


def only_look_up(request: ModelRequest) -> ModelResponse:
    if _last_tool_text(request) is None:
        return call("notes_lookup", {"topic": "pricing"}, "c1")
    return response(text="done")


def test_the_model_is_offered_the_browser_tools_and_the_second_registered_tool() -> None:
    rig, _, model = world(browse_then_look_up)
    rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    rig.run()
    offered = {t.name for t in model.requests[0].tools}
    assert offered == {
        "browser_navigate",
        "browser_snapshot",
        "browser_click",
        "browser_type",
        "browser_back",
        "notes_lookup",
    }


def test_one_task_dispatches_the_browser_tool_and_then_a_different_tool_the_model_chose_from_what_it_saw() -> (
    None
):
    rig, notes, model = world(browse_then_look_up)
    task = rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    assert rig.run().outcome == "completed"
    # the browser tool ran for the first choice, the notes tool for the second: dispatch followed the model
    assert [a["tool"] for a in rig.backend.executed] == ["browser.navigate"]
    assert notes.calls == [
        {"topic": INDEX}
    ]  # the argument came from the OBSERVATION, not from the goal
    assert [(e.tool_id, e.status.value) for e in rig.env.repo._executions] == [
        ("browser.navigate", "succeeded"),
        ("notes.lookup", "succeeded"),
    ]
    # the notes observation returned to the model, which answered from it
    assert NOTE in (_last_tool_text(model.requests[2]) or "")
    assert rig.outputs(task.id)[0]["text"] == NOTE
    out = rig.outputs(task.id)[0]
    assert [c["tool_id"] for c in out["tool_calls"]] == ["browser.navigate", "notes.lookup"]
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED
    assert rig.backend.live() == 0  # the sandbox is cleaned up


def test_a_second_scenario_selecting_only_the_other_tool_never_touches_the_browser() -> None:
    rig, notes, _ = world(only_look_up)
    task = rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    assert rig.run().outcome == "completed"
    assert notes.calls == [{"topic": "pricing"}]
    assert rig.backend.executed == []  # dispatch is not hardwired to the browser
    assert [(e.tool_id, e.status.value) for e in rig.env.repo._executions] == [
        ("notes.lookup", "succeeded")
    ]
    assert [c["tool_id"] for c in rig.outputs(task.id)[0]["tool_calls"]] == ["notes.lookup"]
    assert rig.backend.live() == 0


def test_an_unregistered_tool_is_refused_runs_nothing_and_provisions_no_further_sandbox() -> None:
    def teleport(request: ModelRequest) -> ModelResponse:
        if _last_tool_text(request) is None and not any(t.is_error for t in request.turns):
            return call("browser_teleport", {"url": HOME}, "u1")
        return response(text="giving up")

    rig, notes, model = world(teleport)
    rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    assert rig.run().outcome == "completed"
    refused = model.requests[1].turns[-1]
    assert refused.is_error and refused.text == "unknown tool"
    assert rig.backend.executed == [] and notes.calls == [] and rig.env.repo._executions == []
    # the task's own sandbox was opened once, before the model's first turn; the refusal opened no other
    assert model.provisioned == [1, 1] and rig.backend.provisioned == 1 and rig.backend.live() == 0


def test_a_registered_tool_outside_the_task_scope_is_denied_and_the_other_tools_still_work() -> (
    None
):
    rig, notes, model = world(browse_then_look_up)
    rig.scope = [s for s in rig.scope if s != "notes.lookup"]  # the task itself does not declare it
    rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    rig.run()
    assert [a["tool"] for a in rig.backend.executed] == ["browser.navigate"]
    assert notes.calls == []  # denied at the executor, whatever the model asked
    assert any(t.is_error for t in model.requests[2].turns if t.role == "tool")


def test_the_evidence_keeps_the_goal_the_chosen_tools_their_arguments_and_the_result() -> None:
    rig, _, _ = world(browse_then_look_up)
    task = rig.task([model_step()], skill_id=rig.skill, skill_version=1)
    rig.run()
    stored = json.dumps(rig.outputs(task.id), default=str)
    assert "notes.lookup" in stored and "browser.navigate" in stored and NOTE in stored
    assert HIDDEN not in stored  # nothing the model was never shown
    assert rig.sandbox.list_executions(OWNER, task.id)[0].tool_calls == 2
