# ruff: noqa: E501
"""``browser.click`` / ``browser.type`` are a SEPARATE capability from ``computer.*``, so the computer-action
block does not apply to them. These tests hold that distinction: they cannot carry or reach a computer
action, and the computer block does not stop them. Offline: scripted browser and screen, in-memory stores.
That only GET and HEAD leave the browser is proven in ``test_browser_driver``."""

from typing import Any

import pytest

from app.connectors.browser import CLICK, TYPE
from app.connectors.browser import TOOLS as BROWSER_TOOLS
from app.connectors.computer import ACTIONS
from app.connectors.computer import TOOLS as COMPUTER_TOOLS
from app.connectors.executor import _unreviewable
from app.connectors.models import ToolRisk
from app.execution.runtime import build_connector_catalog
from app.sandbox.browser_driver import DriverRefusal
from tests.test_browser_driver import Env as Driver
from tests.test_browser_driver import mint
from tests.test_browser_environment import HOME, Rig


def test_the_two_families_share_no_tool_and_only_browser_is_registered() -> None:
    browser, computer = {t.id for t in BROWSER_TOOLS}, {t.id for t in COMPUTER_TOOLS}
    assert not browser & computer and not any(_unreviewable(t) for t in browser)
    assert {t.risk for t in BROWSER_TOOLS if t.id in (CLICK, TYPE)} == {ToolRisk.WRITE}
    _, catalog = build_connector_catalog({"NEXORO_SANDBOX_BACKEND": "e2b"})
    assert {catalog.tool(t).connector_id for t in browser} == {"browser"}
    assert all(catalog.tool(t) is None for t in computer)


@pytest.mark.parametrize("tool", ACTIONS)
def test_the_browser_environment_refuses_every_computer_action(tool: str) -> None:
    driver = Driver()
    driver.call("browser.navigate", url=HOME)
    sent = list(driver.engine.sent)
    action: dict[str, Any] = {"tool": tool, "x": 1, "y": 1, "text": "a"}
    with pytest.raises(DriverRefusal) as refused:
        driver.driver.handle(mint(driver, action), action)
    assert refused.value.code == "action_refused" and driver.engine.sent == sent


@pytest.mark.parametrize(
    ("tool", "args"), [(CLICK, {"ref": "e1"}), (TYPE, {"ref": "e1", "text": "a"})]
)
def test_a_browser_call_cannot_smuggle_a_computer_action(tool: str, args: dict[str, Any]) -> None:
    rig = Rig()
    smuggled = rig.call(tool, **args)
    smuggled["tool_call"]["input"]["tool"] = ACTIONS[0]
    steps = [rig.call("browser.navigate", url=HOME), smuggled]
    rig.task(steps, max_attempts=1)
    assert rig.run().outcome == "failed"
    assert [a["tool"] for a in rig.backend.executed] == ["browser.navigate"]
    assert rig.env.repo._executions[-1].error_code == "invalid_input"
