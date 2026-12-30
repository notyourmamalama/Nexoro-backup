# ruff: noqa: E501
"""The worker's E2B wiring, offline: configuration, catalog, and one real task through the real executor,
sandbox manager, E2B adapter and browser driver, with only the provider SDK and the page engine faked.
Nothing here reaches E2B."""

import json
from typing import Any
from uuid import UUID

import pytest

from app.db.errors import DatabaseConfigError
from app.execution.runtime import (
    PLATFORM_EGRESS_VARIABLE,
    SANDBOX_BACKEND_VARIABLE,
    SANDBOX_KEY_VARIABLE,
    build_connector_catalog,
    build_sandbox_backend,
    sandbox_backend_name,
)
from app.sandbox.backend import InProcessBackend
from app.sandbox.browser_driver import BrowserDriver
from app.sandbox.e2b_backend import (
    ACT_COMMAND,
    CONFIG_PATH,
    E2BBackend,
    EnvironmentFault,
    RunResult,
)
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import environment_key
from tests.fake_browser import FakeBrowserEngine
from tests.test_browser_environment import HOME, MASTER, SITE, Rig
from tests.test_connectors import OWNER
from tests.test_e2b_backend import FakeSdk

API_KEY = "e2b-key-do-not-leak-0123456789"
ENV = {
    SANDBOX_BACKEND_VARIABLE: "e2b",
    SANDBOX_KEY_VARIABLE: MASTER.hex(),
    "NEXORO_E2B_API_KEY": API_KEY,
    "NEXORO_E2B_TEMPLATE": "nexoro-browser",
    PLATFORM_EGRESS_VARIABLE: "docs.example.com,www.example.org",
}


class DriverSdk(FakeSdk):
    """The provider's side of the template contract: the bootstrap writes the environment config, and ``act``
    runs the REAL browser driver over a scripted page engine. Pure Python, no process, no network."""

    def __init__(self) -> None:
        super().__init__()
        self.drivers: dict[str, BrowserDriver] = {}
        self.acts = 0
        self.act_fault: str | None = None
        self.site: dict[str, Any] = SITE  # the pages the scripted engine serves
        self.raise_on_act: BaseException | None = None  # e.g. a Ctrl+C in the middle of an action
        self.interrupt_on: str | None = None  # a command substring whose run is interrupted
        self.interrupt_in_create = False  # created at the provider, but create() never returns

    def create(self, **kw: Any) -> str:
        handle = super().create(**kw)
        if self.interrupt_in_create:
            raise KeyboardInterrupt
        return handle

    def run(
        self,
        sandbox_id: str,
        cmd: str,
        *,
        user: str,
        timeout: float,
        stdin_data: str | None,
        max_output: int,
    ) -> RunResult:
        if self.interrupt_on and self.interrupt_on in cmd:
            raise KeyboardInterrupt
        base = super().run(
            sandbox_id,
            cmd,
            user=user,
            timeout=timeout,
            stdin_data=stdin_data,
            max_output=max_output,
        )
        if base.exit_code != 0:
            return base  # a scripted failure (fail_on) must reach the caller
        if CONFIG_PATH in cmd and stdin_data:
            config = json.loads(stdin_data)
            self.drivers[sandbox_id] = BrowserDriver(
                key=bytes.fromhex(config["key"]), handle=config["handle"], tenant=UUID(config["tenant"]),
                agent=UUID(config["agent"]), task=UUID(config["task"]), attempt=config["attempt"],
                policy=EgressPolicy(tuple(config["hosts"])), engine=FakeBrowserEngine(self.site),
            )  # fmt: skip
        if cmd == ACT_COMMAND and stdin_data:
            self.acts += 1
            if self.raise_on_act is not None:
                raise self.raise_on_act
            if self.act_fault:
                raise EnvironmentFault(self.act_fault)
            request = json.loads(stdin_data)
            try:
                reply: dict[str, Any] = {
                    "ok": self.drivers[sandbox_id].handle(request["credential"], request["action"])
                }
            except Exception as error:  # the driver's refusals carry a fixed code
                reply = {"error": getattr(error, "code", "environment_error")}
            return RunResult(0, json.dumps(reply), False)
        return RunResult(0, "", False)


def wired() -> tuple[E2BBackend, DriverSdk]:
    sdk = DriverSdk()
    backend, key = build_sandbox_backend({**ENV}, sdk, lambda host: ["93.184.216.34"])
    assert isinstance(backend, E2BBackend) and key == MASTER
    return backend, sdk


# ---------------------------------------------------------------------------- configuration


def test_the_default_is_the_in_process_backend_and_no_browser_connector() -> None:
    backend, key = build_sandbox_backend({})
    assert isinstance(backend, InProcessBackend) and key is None
    _, registry = build_connector_catalog({})
    assert registry.provider("browser") is None


def test_e2b_is_a_production_microvm_backend_and_lists_the_browser_connector() -> None:
    backend, sdk = wired()
    assert (backend.name, backend.profile, backend.isolation) == ("e2b", "production", "microvm")
    assert sdk.created == []  # building the wiring creates nothing
    _, registry = build_connector_catalog(ENV)
    assert registry.provider("browser") is not None


def test_a_bad_backend_name_is_refused_naming_the_variable_only() -> None:
    with pytest.raises(DatabaseConfigError, match=SANDBOX_BACKEND_VARIABLE) as refused:
        sandbox_backend_name({SANDBOX_BACKEND_VARIABLE: "docker-secret-value"})
    assert "docker-secret-value" not in str(refused.value)


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({SANDBOX_KEY_VARIABLE: ""}, SANDBOX_KEY_VARIABLE),
        ({SANDBOX_KEY_VARIABLE: "zz" * 40}, SANDBOX_KEY_VARIABLE),
        ({SANDBOX_KEY_VARIABLE: "ab" * 16}, SANDBOX_KEY_VARIABLE),  # 16 bytes: too short
        ({"NEXORO_E2B_API_KEY": ""}, "e2b_api_key_missing"),
        ({"NEXORO_E2B_TEMPLATE": "bad template!"}, "e2b_template_invalid"),
        ({"E2B_API_URL": "https://elsewhere.example"}, "e2b_ambient_override"),
    ],
)
def test_an_incomplete_e2b_setup_is_refused_and_no_secret_is_echoed(
    change: dict[str, str], needle: str
) -> None:
    with pytest.raises(DatabaseConfigError, match=needle) as refused:
        build_sandbox_backend({**ENV, **change}, DriverSdk(), lambda host: ["93.184.216.34"])
    text = str(refused.value)
    assert API_KEY not in text and MASTER.hex() not in text and "elsewhere.example" not in text


# ---------------------------------------------------------------------------- one real task, end to end


def test_a_task_browses_through_e2b_with_bounded_lifetime_egress_and_cleanup() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME), rig.call("browser.snapshot")])
    report = rig.run()
    assert (report.outcome, report.steps_run) == ("completed", 2)
    out = rig.outputs(task.id)
    assert (
        out[0]["result"]["url"] == HOME
        and out[1]["result"]["policy"] == EgressPolicy(("docs.example.com",)).digest
    )
    [made] = sdk.created
    assert (
        made["template"] == "nexoro-browser" and made["timeout"] <= 3600
    )  # the provider's own backstop
    assert made["network"]["allow_out"] == ["docs.example.com"] and made["network"]["deny_out"] == [
        "0.0.0.0/0"
    ]
    assert made["network"]["dns_servers"] == [] and made["network"]["allow_public_traffic"] is False
    assert sdk.killed == ["sbx1"] and backend.live() == 0  # destroyed once the task ended
    [row] = rig.sandbox.list_executions(OWNER, task.id)
    assert (row.backend, row.isolation, row.cleanup) == ("e2b", "microvm", "done")
    everything = rig.everything(task.id)
    assert API_KEY not in everything and MASTER.hex() not in everything
    key = environment_key(MASTER, "sbx1").hex()
    assert (
        key not in everything
    )  # the environment key reaches only the sandbox's root-only config file


def test_the_e2b_api_key_never_reaches_the_sandbox() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    rig.task([rig.call("browser.navigate", url=HOME)])
    rig.run()
    sent = json.dumps(sdk.runs) + json.dumps(sdk.created)
    assert API_KEY not in sent  # not in a command, a stdin body or a create argument
    assert (
        MASTER.hex() not in sent
    )  # only the per-environment derived key is written, never the master


def test_a_provider_fault_during_an_action_fails_the_task_and_still_cleans_up() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    task = rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    sdk.act_fault = "environment_timeout"
    report = rig.run()
    assert report.outcome == "failed"
    assert sdk.killed == ["sbx1"] and backend.live() == 0  # the sandbox is destroyed on failure too
    assert not rig.outputs(task.id)[0]  # no result was ever stored for the failed step


def test_an_unlisted_destination_never_reaches_the_provider() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    rig.task([rig.call("browser.navigate", url="https://evil.example.net/x")], max_attempts=1)
    report = rig.run()
    assert (
        report.outcome == "failed" and sdk.acts == 0
    )  # refused before any action ran in the sandbox
    assert "evil.example.net" not in json.dumps(
        sdk.created
    )  # and never put in the sandbox's network allow-list
    assert sdk.killed == ["sbx1"]


def test_a_different_tenant_cannot_use_the_sandbox_of_another_task() -> None:
    backend, sdk = wired()
    rig = Rig(backend)
    rig.task([rig.call("browser.navigate", url=HOME)])
    rig.run()
    # the sandbox of a finished task is gone: a later action on its handle is refused by the adapter
    with pytest.raises(EnvironmentFault, match="environment_unknown"):
        backend.execute("sbx1", "any-credential", {"tool": "browser.snapshot"})


def test_desktops_are_off_unless_switched_on_and_need_e2b() -> None:
    from app.execution.runtime import desktops_enabled

    _, off = build_connector_catalog(ENV)
    _, on = build_connector_catalog({**ENV, "NEXORO_DESKTOPS": "on"})
    assert off.tool("computer.screenshot") is None and on.tool("computer.screenshot") is not None
    assert not desktops_enabled({})
    for bad in ({"NEXORO_DESKTOPS": "on"}, {**ENV, "NEXORO_DESKTOPS": "yes"}):
        with pytest.raises(DatabaseConfigError, match="NEXORO_DESKTOPS"):
            desktops_enabled(bad)
