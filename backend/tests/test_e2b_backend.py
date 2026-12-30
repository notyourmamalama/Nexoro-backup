# ruff: noqa: E501, S104
"""The E2B backend (Stage 3 M2, S4), offline. Two kinds of test, neither a substitute for the adapter:

- the REAL ``E2BBackend`` and the REAL ``E2BSdk`` code paths, with the network-touching SDK entry points
  (``Sandbox.create`` / ``Sandbox.kill`` / a sandbox's ``commands``) replaced by recorders, checked
  against the installed SDK's own signatures and TypedDicts;
- the real backend over a recording ``Sdk`` port, including a double that behaves like the template
  (the real ``BrowserDriver`` over the scripted engine) so credentials are verified end to end.

No E2B account, key, network or provider is involved. Nothing here shows that the real service enforces
anything: that is live validation (S5)."""

import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import e2b
import pytest
from e2b.sandbox.sandbox_api import SandboxNetworkOpts
from pydantic import SecretStr

from app.sandbox import e2b_backend as eb
from app.sandbox.browser_driver import BrowserDriver, DriverRefusal
from app.sandbox.e2b_backend import (
    ACT_COMMAND,
    CONFIG_PATH,
    DRIVER_USER,
    START_COMMAND,
    E2BBackend,
    E2BConfigError,
    E2BSdk,
    E2BSettings,
    EnvironmentFault,
    RunResult,
    build_network,
    pin_hosts,
)
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import CredentialRejected, environment_key, issue
from app.sandbox.models import Limits, SandboxSpec
from tests.fake_browser import FakeBrowserEngine
from tests.test_browser_environment import HOME, SITE, Rig
from tests.test_connectors import OWNER

MASTER = bytes(range(32))
SETTINGS = E2BSettings(SecretStr("test-key-not-real"), "nexoro-browser-test")
PUBLIC = "93.184.216.34"
POLICY = EgressPolicy(("docs.example.com", "www.example.org"))


def spec(policy: EgressPolicy = POLICY, wall: int = 300, **over: Any) -> SandboxSpec:
    base: dict[str, Any] = dict(
        tenant_id=uuid4(), task_id=uuid4(), attempt=1, agent_id=uuid4(), agent_version=1,
        tools=("browser.navigate",), limits=Limits(wall_seconds=wall), isolation_required="microvm",
        egress_allow=policy.hosts, egress_digest=policy.digest if policy.hosts else "",
    )  # fmt: skip
    return SandboxSpec(**{**base, **over})


class FakeSdk:
    """Records every call. Behaviour is whatever the test installs; it never touches a network."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self.killed: list[str] = []
        self.fail_on: str | None = None  # a command substring whose run exits non-zero
        self.raise_on: str | None = None  # a command substring whose run raises a fault
        self.kill_error: str | None = None
        self.list_error: str | None = None
        self.reply: RunResult | None = None

    def create(self, **kw: Any) -> str:
        self.created.append(kw)
        return f"sbx{len(self.created)}"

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
        self.runs.append(
            dict(
                sandbox_id=sandbox_id,
                cmd=cmd,
                user=user,
                timeout=timeout,
                stdin=stdin_data,
                max_output=max_output,
            )
        )
        if self.raise_on and self.raise_on in cmd:
            raise EnvironmentFault("environment_timeout")
        if self.fail_on and self.fail_on in cmd:
            return RunResult(1, "", False)
        return self.reply or RunResult(0, "", False)

    def list_running(self, task_id: str) -> list[tuple[str, dict[str, str]]]:
        if self.list_error:
            raise EnvironmentFault(self.list_error)
        return [
            (f"sbx{i}", made["metadata"])
            for i, made in enumerate(self.created, 1)
            if f"sbx{i}" not in self.killed and made["metadata"].get("task") == task_id
        ]

    def kill(self, sandbox_id: str) -> bool:
        if self.kill_error:
            raise EnvironmentFault(self.kill_error)
        self.killed.append(sandbox_id)
        return sandbox_id not in self.killed[:-1]


def backend(sdk: FakeSdk, resolver: Any = lambda host: [PUBLIC], **kw: Any) -> E2BBackend:
    return E2BBackend(SETTINGS, MASTER, sdk=sdk, resolver=resolver, environ={}, **kw)


# ---------------------------------------------------------------------------- configuration and ambient state


def test_settings_come_only_from_nexoro_variables_and_never_print_the_key() -> None:
    s = E2BSettings.from_environ({"NEXORO_E2B_API_KEY": " k-123 ", "NEXORO_E2B_TEMPLATE": "tmpl-1"})
    assert s.api_key.get_secret_value() == "k-123" and s.template == "tmpl-1"
    assert "k-123" not in repr(s) and "k-123" not in repr(backend(FakeSdk()))
    for env, code in [
        ({"NEXORO_E2B_TEMPLATE": "t"}, "e2b_api_key_missing"),
        ({"NEXORO_E2B_API_KEY": "k"}, "e2b_template_invalid"),
        (
            {"NEXORO_E2B_API_KEY": "k", "NEXORO_E2B_TEMPLATE": "bad template!"},
            "e2b_template_invalid",
        ),
        (
            {"E2B_API_KEY": "ambient", "NEXORO_E2B_TEMPLATE": "t"},
            "e2b_api_key_missing",
        ),  # the ambient key is not ours
    ]:
        with pytest.raises(E2BConfigError) as refused:
            E2BSettings.from_environ(env)
        assert refused.value.code == code


@pytest.mark.parametrize("name", ["E2B_DEBUG", "E2B_API_URL", "E2B_SANDBOX_URL", "E2B_DOMAIN"])
def test_an_ambient_sdk_override_stops_the_backend_from_starting(name: str) -> None:
    value = "true" if name == "E2B_DEBUG" else "https://elsewhere.example"
    with pytest.raises(E2BConfigError) as refused:
        E2BSettings.from_environ(
            {"NEXORO_E2B_API_KEY": "k", "NEXORO_E2B_TEMPLATE": "t", name: value}
        )
    assert refused.value.code == "e2b_ambient_override"
    with pytest.raises(E2BConfigError):
        E2BBackend(SETTINGS, MASTER, sdk=FakeSdk(), environ={name: value})
    E2BBackend(
        SETTINGS, MASTER, sdk=FakeSdk(), environ={"E2B_DEBUG": "false"}
    )  # explicitly off is fine


def test_a_short_master_key_stops_the_backend_and_the_default_is_not_production() -> None:
    with pytest.raises(ValueError):
        E2BBackend(SETTINGS, b"short", sdk=FakeSdk(), environ={})
    b = backend(FakeSdk())
    assert (b.name, b.isolation, b.profile) == (
        "e2b",
        "microvm",
        "local",
    )  # never production by default


def test_only_the_worker_composition_root_imports_the_backend_and_only_for_an_explicit_selection() -> (
    None
):
    import ast

    app = Path(eb.__file__).resolve().parents[1]
    offenders = []
    for p in app.rglob("*.py"):  # real imports only: a docstring may mention the backend
        if p.name == "e2b_backend.py":
            continue
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            names += [a.name for a in node.names] if isinstance(node, ast.Import) else []
            imported = [a.name for a in node.names] if isinstance(node, ast.ImportFrom) else []
            if any(n.endswith("e2b_backend") for n in names) or "E2BBackend" in imported:
                offenders.append(p.relative_to(app).as_posix())
    # one place builds it, and only when NEXORO_SANDBOX_BACKEND=e2b is set (tests/test_e2b_wiring.py)
    assert offenders == ["execution/runtime.py"]


# ---------------------------------------------------------------------------- egress pinning


def test_no_hosts_means_deny_everything_by_the_documented_switch() -> None:
    network, internet = build_network(EgressPolicy())
    assert internet is False and network == {"dns_servers": [], "allow_public_traffic": False}
    assert "allow_out" not in network


def test_hosts_are_allowed_by_name_with_everything_else_and_all_dns_denied() -> None:
    network, internet = build_network(POLICY)
    assert internet is None
    assert network == {
        "dns_servers": [], "allow_public_traffic": False,
        "allow_out": ["docs.example.com", "www.example.org"], "deny_out": ["0.0.0.0/0"],
    }  # fmt: skip


@pytest.mark.parametrize(
    "address",
    [
        "10.1.2.3",
        "127.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "192.168.0.9",
        "172.16.5.5",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "2001:db8::1",
        "not-an-ip",
        "",
    ],
)
def test_a_non_public_address_fails_the_whole_pin_even_beside_a_public_one(address: str) -> None:
    resolver = lambda host: [PUBLIC, address]  # noqa: E731
    with pytest.raises(EnvironmentFault) as refused:
        pin_hosts(POLICY, resolver)
    assert refused.value.code == "egress_destination_not_public"


def test_a_host_that_does_not_resolve_fails_closed_and_public_addresses_are_pinned_sorted() -> None:
    with pytest.raises(EnvironmentFault) as refused:
        pin_hosts(POLICY, lambda host: [])
    assert refused.value.code == "egress_unresolvable"
    pinned = pin_hosts(
        POLICY,
        lambda host: ["93.184.216.35", PUBLIC] if host == "docs.example.com" else ["1.1.1.1"],
    )
    assert pinned == {"docs.example.com": [PUBLIC, "93.184.216.35"], "www.example.org": ["1.1.1.1"]}


def test_a_hostile_resolution_creates_nothing() -> None:
    sdk = FakeSdk()
    for answer in (["10.0.0.5"], [], ["169.254.169.254"]):
        with pytest.raises(EnvironmentFault):
            backend(sdk, lambda host, a=answer: a).provision(spec())
    assert sdk.created == [] and sdk.runs == []


# ---------------------------------------------------------------------------- provision


def test_the_default_provision_is_deny_all_with_exact_arguments_and_minimal_metadata() -> None:
    sdk, s = FakeSdk(), spec(EgressPolicy(), wall=120)
    handle = backend(sdk).provision(s)
    [created] = sdk.created
    assert handle == "sbx1"
    assert (
        created["template"] == "nexoro-browser-test" and created["timeout"] == 180
    )  # wall + 60: the provider's own kill
    assert created["allow_internet_access"] is False
    assert created["network"] == {"dns_servers": [], "allow_public_traffic": False}
    assert created["metadata"] == {
        "task": str(s.task_id),
        "attempt": "1",
        "policy": EgressPolicy().digest,
    }  # no tenant, no agent
    assert set(created) == {
        "template",
        "timeout",
        "metadata",
        "network",
        "allow_internet_access",
        "idempotency_key",
    }  # no envs, no secrets
    assert re.fullmatch(r"[0-9a-f-]{36}", created["idempotency_key"])
    assert [r["cmd"] == START_COMMAND for r in sdk.runs][-1] and len(
        sdk.runs
    ) == 2  # config, start: no hosts file


def test_a_networked_provision_pins_the_hosts_in_the_environment_before_anything_starts() -> None:
    sdk, s = FakeSdk(), spec()
    backend(sdk, lambda host: [PUBLIC] if host == "docs.example.com" else ["1.1.1.1"]).provision(s)
    [created] = sdk.created
    assert (
        created["network"]["allow_out"] == ["docs.example.com", "www.example.org"]
        and created["network"]["dns_servers"] == []
    )
    assert created["allow_internet_access"] is None and created["network"]["deny_out"] == [
        "0.0.0.0/0"
    ]
    assert created["metadata"]["policy"] == s.egress_digest
    hosts, config, start = sdk.runs
    assert (hosts["user"], "/etc/hosts" in hosts["cmd"]) == ("root", True)
    assert hosts["stdin"] == f"{PUBLIC} docs.example.com\n1.1.1.1 www.example.org\n"
    assert (
        config["user"] == "root"
        and CONFIG_PATH in config["cmd"]
        and "umask 277" in config["cmd"]
        and DRIVER_USER in config["cmd"]
    )
    assert start["cmd"] == START_COMMAND
    cfg = json.loads(config["stdin"])
    assert (
        cfg["tenant"],
        cfg["agent"],
        cfg["task"],
        cfg["attempt"],
        cfg["policy"],
        cfg["hosts"],
        cfg["handle"],
    ) == (
        str(s.tenant_id),
        str(s.agent_id),
        str(s.task_id),
        1,
        s.egress_digest,
        list(POLICY.hosts),
        "sbx1",
    )


def test_a_weaker_requirement_or_a_mismatched_policy_digest_is_refused_before_anything_exists() -> (
    None
):
    sdk = FakeSdk()
    with pytest.raises(EnvironmentFault) as mismatch:
        backend(sdk).provision(spec(egress_digest="0" * 64))
    assert mismatch.value.code == "egress_policy_mismatch" and sdk.created == []


def test_secrets_appear_only_where_they_must_and_never_in_arguments_commands_or_metadata() -> None:
    sdk = FakeSdk()
    b = backend(sdk)
    handle = b.provision(spec())
    key_hex = environment_key(MASTER, handle).hex()
    credential = issue(
        environment_key(MASTER, handle),
        tenant=uuid4(),
        agent=uuid4(),
        task=uuid4(),
        attempt=1,
        env=handle,
        action={"tool": "browser.snapshot"},
        now=1e9,
        policy=POLICY.digest,
    )
    sdk.reply = RunResult(0, json.dumps({"ok": {"url": HOME}}), False)
    b.execute(handle, credential, {"tool": "browser.snapshot"})
    everything_but_stdin = json.dumps(
        [sdk.created] + [{k: v for k, v in r.items() if k != "stdin"} for r in sdk.runs],
        default=str,
    )
    assert (
        key_hex not in everything_but_stdin
        and MASTER.hex() not in everything_but_stdin
        and credential not in everything_but_stdin
    )
    assert [r for r in sdk.runs if key_hex in (r["stdin"] or "")] == [
        sdk.runs[1]
    ]  # the key goes to ONE command's stdin
    assert [r for r in sdk.runs if credential in (r["stdin"] or "")] == [sdk.runs[-1]]
    assert all(
        MASTER.hex() not in (r["stdin"] or "") for r in sdk.runs
    )  # the master never leaves the worker


@pytest.mark.parametrize("step", ["/etc/hosts", "cat > /etc/nexoro/env.json", START_COMMAND])
def test_a_failed_bootstrap_step_kills_the_sandbox_and_reports_a_fixed_code(step: str) -> None:
    sdk = FakeSdk()
    sdk.fail_on = step
    b = backend(sdk)
    with pytest.raises(EnvironmentFault) as failed:
        b.provision(spec())
    assert failed.value.code == "environment_bootstrap_failed"
    assert sdk.killed == ["sbx1"] and b.live() == 0


def test_a_provider_fault_during_bootstrap_still_kills_and_a_failing_kill_does_not_mask_it() -> (
    None
):
    sdk = FakeSdk()
    sdk.raise_on, sdk.kill_error = START_COMMAND, "environment_cleanup_failed"
    b = backend(sdk)
    with pytest.raises(EnvironmentFault) as failed:
        b.provision(spec())
    assert failed.value.code == "environment_timeout"  # the original fault, not the cleanup one
    assert b.live() == 0


# ---------------------------------------------------------------------------- execute and destroy


def acting(sdk: FakeSdk, reply: RunResult) -> tuple[E2BBackend, str]:
    b = backend(sdk)
    handle = b.provision(spec())
    sdk.reply = reply
    return b, handle


def test_an_action_runs_as_the_driver_user_with_the_credential_on_stdin_only() -> None:
    sdk = FakeSdk()
    b, handle = acting(sdk, RunResult(0, json.dumps({"ok": {"url": HOME, "text": "x"}}), False))
    assert b.execute(handle, "CRED", {"tool": "browser.snapshot"}) == {"url": HOME, "text": "x"}
    last = sdk.runs[-1]
    assert (last["cmd"], last["user"], last["timeout"], last["max_output"]) == (
        ACT_COMMAND,
        DRIVER_USER,
        40,
        1_000_000,
    )
    assert (
        json.loads(last["stdin"]) == {"credential": "CRED", "action": {"tool": "browser.snapshot"}}
        and "CRED" not in last["cmd"]
    )


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (
            RunResult(1, json.dumps({"error": "credential_expired"}), False),
            "credential_expired",
        ),  # the driver's own code
        (
            RunResult(1, json.dumps({"error": "password_field_refused"}), False),
            "password_field_refused",
        ),
        (
            RunResult(1, json.dumps({"error": "Bad Code; rm -rf"}), False),
            "environment_reply_invalid",
        ),  # not a code: never passed through
        (RunResult(0, "not json", False), "environment_reply_invalid"),
        (RunResult(1, "Traceback: secret detail", False), "environment_error"),
        (RunResult(0, json.dumps([1, 2]), False), "environment_reply_invalid"),
        (RunResult(0, json.dumps({"ok": "string"}), False), "environment_reply_invalid"),
        (RunResult(0, "x" * 10, True), "environment_reply_too_large"),
    ],
)
def test_replies_are_parsed_strictly_and_only_fixed_codes_come_back(
    reply: RunResult, code: str
) -> None:
    b, handle = acting(FakeSdk(), reply)
    with pytest.raises(EnvironmentFault) as refused:
        b.execute(handle, "CRED", {"tool": "browser.snapshot"})
    assert refused.value.code == code and "secret detail" not in str(refused.value)


def test_an_unknown_or_destroyed_handle_is_refused_without_calling_the_provider() -> None:
    sdk = FakeSdk()
    b = backend(sdk)
    handle = b.provision(spec())
    runs = len(sdk.runs)
    b.destroy(handle)
    for h in (handle, "never-provisioned"):
        with pytest.raises(EnvironmentFault) as refused:
            b.execute(h, "CRED", {"tool": "browser.snapshot"})
        assert refused.value.code == "environment_unknown"
    assert len(sdk.runs) == runs


def test_destroy_is_idempotent_and_surfaces_a_provider_failure_as_a_fixed_code() -> None:
    sdk = FakeSdk()
    b = backend(sdk)
    handle = b.provision(spec())
    b.destroy(handle)
    b.destroy(handle)  # "not found" on the second kill is success
    assert sdk.killed == [handle, handle] and b.live() == 0
    sdk.kill_error = "environment_cleanup_failed"
    with pytest.raises(EnvironmentFault) as failed:
        b.destroy("sbx9")
    assert failed.value.code == "environment_cleanup_failed"


# ---------------------------------------------------------------------------- the REAL SDK adapter, offline


class StubBox:
    sandbox_id = "sbx-real-1"

    def __init__(self) -> None:
        self.commands = StubCommands()


class StubHandle:
    pid = 77

    def __init__(self, owner: "StubCommands") -> None:
        self.owner = owner

    def close_stdin(self) -> None:
        self.owner.closed = True

    def wait(
        self,
        on_stdout: Callable[[str], None] | None = None,
        on_stderr: Callable[[str], None] | None = None,
    ) -> Any:
        """Like the real SDK (2.64.0): output reaches callbacks ONLY through ``wait``."""
        for chunk in self.owner.background_output:
            if on_stdout:
                on_stdout(chunk)
        for chunk in self.owner.background_stderr:
            if on_stderr:
                on_stderr(chunk)
        if self.owner.raise_on_wait is not None:
            raise self.owner.raise_on_wait
        return type("R", (), {"exit_code": 0})()


class StubCommands:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stdin: list[tuple[int, str]] = []
        self.closed = False
        self.raise_on_wait: Exception | None = None
        self.foreground_output: list[str] = []
        self.background_output: list[str] = []
        self.background_stderr: list[str] = []
        self.raise_on_run: Exception | None = None

    def run(self, cmd: str, **kw: Any) -> Any:
        self.calls.append({"cmd": cmd, **kw})
        if self.raise_on_run is not None:
            raise self.raise_on_run
        if kw.get("background"):
            return StubHandle(self)  # the real SDK ignores on_stdout/on_stderr here
        for chunk in self.foreground_output:
            kw["on_stdout"](chunk)
        return type("R", (), {"exit_code": 0})()

    def send_stdin(self, pid: int, data: str) -> None:
        self.stdin.append((pid, data))


def test_a_command_started_with_stdin_returns_its_stdout_and_stderr_through_wait() -> None:
    """Seen live: the SDK ignores callbacks on a background run, so output must be collected in ``wait``."""
    box = StubBox()
    box.commands.background_output = ['{"ok": {"ready": true}}', "\n"]
    box.commands.background_stderr = ["warning text"]
    got = sdk_with(box).run(
        box.sandbox_id,
        "act",
        user="nexoro-driver",
        timeout=5,
        stdin_data='{"ping": true}',
        max_output=1000,
    )
    assert (got.exit_code, got.stdout, got.stderr) == (
        0,
        '{"ok": {"ready": true}}\n',
        "warning text",
    )
    assert not any(
        "on_stdout" in c or "on_stderr" in c for c in box.commands.calls
    )  # none passed to a background run


def test_execute_round_trips_a_real_shaped_reply_over_the_stdin_path() -> None:
    box = StubBox()
    box.commands.background_output = [json.dumps({"ok": {"url": HOME, "text": "hello"}})]
    b = E2BBackend(
        SETTINGS, MASTER, sdk=sdk_with(box), environ={}
    )  # the real adapter over a stub SDK object
    b._live.add(box.sandbox_id)
    assert b.execute(box.sandbox_id, "credential", {"tool": "browser.snapshot"})["text"] == "hello"


def test_the_real_sdk_is_called_with_explicit_safe_arguments_the_installed_signature_accepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_signature = inspect.signature(e2b.Sandbox.create)
    seen: dict[str, Any] = {}

    def fake_create(**kw: Any) -> StubBox:
        real_signature.bind(**kw)  # the installed SDK itself accepts exactly these arguments
        seen.update(kw)
        return StubBox()

    monkeypatch.setenv("E2B_API_KEY", "ambient-key-must-not-be-used")
    monkeypatch.setattr(e2b.Sandbox, "create", staticmethod(fake_create))
    sdk = E2BSdk(SecretStr("our-key"))
    network, internet = build_network(POLICY)
    sdk.create(
        template="t",
        timeout=180,
        metadata={"task": "x"},
        network=network,
        allow_internet_access=internet,
        idempotency_key="abc-123",
    )
    assert seen["api_key"] == "our-key" and seen["debug"] is False  # explicit key, debug forced off
    assert (
        seen["api_url"] == "https://api.e2b.app" and seen["domain"] == "e2b.app"
    )  # pinned: no ambient redirect
    assert seen["lifecycle"] == {"on_timeout": "kill"} and seen["idempotency_key"] == "abc-123"
    assert "envs" not in seen and "secure" not in seen and "mcp" not in seen and "iam" not in seen
    assert set(seen["network"]) <= set(
        SandboxNetworkOpts.__annotations__
    )  # the SDK's own option names


def test_the_real_sdk_kill_uses_the_same_explicit_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_kill(sandbox_id: str, **kw: Any) -> bool:
        calls.append((sandbox_id, kw))
        return True

    monkeypatch.setattr(e2b.Sandbox, "kill", staticmethod(fake_kill))
    assert E2BSdk(SecretStr("our-key")).kill("sbx-1") is True
    [(sandbox_id, kw)] = calls
    assert (
        sandbox_id == "sbx-1"
        and kw["api_key"] == "our-key"
        and kw["debug"] is False
        and kw["api_url"] == "https://api.e2b.app"
    )


def sdk_with(box: StubBox) -> E2BSdk:
    sdk = E2BSdk(SecretStr("our-key"))
    sdk._boxes[box.sandbox_id] = cast("e2b.Sandbox", box)  # a stub standing in for the SDK object
    return sdk


def test_the_real_sdk_sends_a_payload_on_stdin_never_in_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = StubBox()
    result = sdk_with(box).run(
        box.sandbox_id,
        ACT_COMMAND,
        user=DRIVER_USER,
        timeout=30,
        stdin_data="SECRET-PAYLOAD",
        max_output=1000,
    )
    [call] = box.commands.calls
    assert (result.exit_code, result.overflow) == (0, False)
    assert (
        call["background"] is True
        and call["stdin"] is True
        and call["user"] == DRIVER_USER
        and call["retain_output"] is False
    )
    assert box.commands.stdin == [(77, "SECRET-PAYLOAD")] and box.commands.closed is True
    assert "SECRET-PAYLOAD" not in json.dumps(call, default=str) and "envs" not in call


def test_the_real_sdk_bounds_what_a_command_can_return() -> None:
    box = StubBox()
    box.commands.foreground_output = ["a" * 600, "b" * 600, "c" * 600]
    result = sdk_with(box).run(
        box.sandbox_id, "cmd", user="root", timeout=5, stdin_data=None, max_output=1000
    )
    assert result.overflow is True and len(result.stdout) <= 1000


def test_sdk_failures_become_fixed_codes_and_never_carry_the_sdk_text() -> None:
    secret = "sk-live-SECRET-body: Authorization Bearer abc"
    cases: list[tuple[Exception, str]] = [
        (e2b.AuthenticationException(secret), "provider_auth"),
        (e2b.RateLimitException(secret), "provider_busy"),  # type: ignore[no-untyped-call]
        (e2b.ServiceBusyException(secret), "provider_busy"),
        (e2b.SandboxNotFoundException(secret), "environment_unknown"),
        (e2b.SandboxNotRunningException(secret), "environment_unavailable"),
        (e2b.SandboxUnreachableException(secret), "environment_unavailable"),
        (e2b.TimeoutException(secret), "environment_timeout"),
        (e2b.SandboxException(secret), "environment_error"),
        (RuntimeError(secret), "environment_error"),
    ]
    for error, code in cases:
        box = StubBox()
        box.commands.raise_on_run = error
        with pytest.raises(EnvironmentFault) as fault:
            sdk_with(box).run(
                box.sandbox_id, "cmd", user="root", timeout=5, stdin_data=None, max_output=100
            )
        assert (
            fault.value.code == code
            and secret not in str(fault.value)
            and fault.value.__cause__ is None
            and fault.value.__suppress_context__
        )


def test_a_nonzero_command_exit_returns_its_code_without_the_stderr() -> None:
    box = StubBox()
    failure = e2b.CommandExitException.__new__(e2b.CommandExitException)
    failure.exit_code, failure.stderr, failure.stdout = 3, "stderr with a secret", ""
    box.commands.raise_on_wait = failure
    result = sdk_with(box).run(
        box.sandbox_id, "cmd", user="root", timeout=5, stdin_data="x", max_output=100
    )
    assert result.exit_code == 3 and "secret" not in result.stdout


def test_an_unknown_sandbox_is_refused_by_the_real_sdk_adapter() -> None:
    with pytest.raises(EnvironmentFault) as fault:
        E2BSdk(SecretStr("k")).run(
            "nope", "cmd", user="root", timeout=1, stdin_data=None, max_output=10
        )
    assert fault.value.code == "environment_unknown"


# ---------------------------------------------------------------------------- the backend through the real runner


class TemplateDouble(FakeSdk):
    """Behaves like the template: reads the config the backend writes, builds the REAL driver from it,
    and answers ACT commands by running that driver. Credentials are verified for real."""

    def __init__(self) -> None:
        super().__init__()
        self.drivers: dict[str, BrowserDriver] = {}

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
        result = super().run(
            sandbox_id,
            cmd,
            user=user,
            timeout=timeout,
            stdin_data=stdin_data,
            max_output=max_output,
        )
        if CONFIG_PATH in cmd:
            cfg = json.loads(stdin_data or "{}")
            self.drivers[sandbox_id] = BrowserDriver(
                key=bytes.fromhex(cfg["key"]), handle=cfg["handle"], tenant=cfg["tenant"], agent=cfg["agent"],
                task=cfg["task"], attempt=cfg["attempt"], policy=EgressPolicy(tuple(cfg["hosts"])),
                engine=FakeBrowserEngine(SITE),
            )  # fmt: skip
            assert (
                EgressPolicy(tuple(cfg["hosts"])).digest == cfg["policy"]
            )  # the driver checks it too
        if cmd == ACT_COMMAND:
            body = json.loads(stdin_data or "{}")
            try:
                return RunResult(
                    0,
                    json.dumps(
                        {"ok": self.drivers[sandbox_id].handle(body["credential"], body["action"])}
                    ),
                    False,
                )
            except (CredentialRejected, DriverRefusal) as refused:
                return RunResult(1, json.dumps({"error": refused.code}), False)
        return result

    def kill(self, sandbox_id: str) -> bool:
        driver = self.drivers.pop(sandbox_id, None)
        if driver is not None:
            driver.revoke()
        return super().kill(sandbox_id)


def e2b_rig(sdk: TemplateDouble, **kw: Any) -> Rig:
    return Rig(
        E2BBackend(SETTINGS, MASTER, sdk=sdk, resolver=lambda host: [PUBLIC], environ={}), **kw
    )


def test_a_task_browses_through_the_real_backend_runner_and_a_driver_that_verifies_every_credential() -> (
    None
):
    sdk = TemplateDouble()
    rig = e2b_rig(sdk)
    task = rig.task([rig.call("browser.navigate", url=HOME), rig.call("browser.snapshot")])
    report = rig.run()
    assert (report.outcome, report.steps_run) == ("completed", 2)
    [created] = sdk.created
    assert (
        created["network"]["allow_out"] == ["docs.example.com"]
        and created["network"]["dns_servers"] == []
    )
    assert set(created["metadata"]) == {"task", "attempt", "policy"} and created["metadata"][
        "task"
    ] == str(task.id)
    [row] = rig.sandbox.list_executions(OWNER, task.id)
    assert (row.backend, row.isolation, row.cleanup) == ("e2b", "microvm", "done")
    assert sdk.killed == ["sbx1"] and sdk.drivers == {}  # destroyed, and the driver revoked
    acts = [r for r in sdk.runs if r["cmd"] == ACT_COMMAND]
    assert len(acts) == 2 and all(r["user"] == DRIVER_USER for r in acts)
    leak = json.dumps(
        [sdk.created] + [{k: v for k, v in r.items() if k != "stdin"} for r in sdk.runs],
        default=str,
    )
    creds = [json.loads(r["stdin"])["credential"] for r in acts]
    assert creds and all(c not in leak and c not in rig.everything(task.id) for c in creds)


def test_a_driver_refusal_comes_back_through_the_backend_as_its_fixed_code_and_the_sandbox_is_killed() -> (
    None
):
    sdk = TemplateDouble()
    rig = e2b_rig(sdk)
    rig.task(
        [rig.call("browser.navigate", url=HOME), rig.call("browser.click", ref="e9")],
        max_attempts=1,
    )
    report = rig.run()
    assert (report.outcome, report.error_code) == ("failed", "unknown_reference")
    assert sdk.killed == ["sbx1"]


def test_a_failed_bootstrap_ends_the_task_attempt_as_unavailable_and_leaves_nothing_running() -> (
    None
):
    sdk = TemplateDouble()
    sdk.fail_on = START_COMMAND
    rig = e2b_rig(sdk)
    rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    report = rig.run()
    assert (report.outcome, report.error_code) == ("failed", "sandbox_unavailable")
    assert sdk.killed == ["sbx1"] and rig.backend.live() == 0


def test_a_weaker_declared_isolation_is_refused_by_the_manager_before_this_backend_is_called() -> (
    None
):
    sdk = TemplateDouble()
    backend_ = E2BBackend(SETTINGS, MASTER, sdk=sdk, resolver=lambda host: [PUBLIC], environ={})
    backend_.isolation = "container"
    rig = Rig(backend_)
    rig.task([rig.call("browser.navigate", url=HOME)], max_attempts=1)
    assert rig.run().error_code == "isolation_unavailable" and sdk.created == []


def test_the_start_step_outlives_its_own_worst_case_so_its_report_is_never_cut_off() -> None:
    """``start`` may wait browser + daemon + ping; the command timeout that applies to it must exceed that sum
    with a margin, and stay bounded. (Before: 30 + 30 + 5 = 65 s against a 60 s limit.)"""
    from app.sandbox.driver_runtime import start

    worst_case = start.BROWSER_WAIT + start.DAEMON_WAIT + start.PING_WAIT
    assert worst_case == 65
    limit = SETTINGS.start_timeout
    assert limit >= worst_case + 15  # a real margin, for process start and one slow poll
    assert limit <= 120  # and still bounded: a stuck start never holds a provision for long
    assert (
        SETTINGS.setup_timeout < worst_case
    )  # which is why the other steps keep their own, shorter limit


def test_only_the_start_command_gets_the_longer_timeout() -> None:
    sdk = FakeSdk()
    backend(sdk).provision(spec())
    timeouts = {run["cmd"].split(" ")[0]: run["timeout"] for run in sdk.runs}
    assert timeouts[START_COMMAND] == SETTINGS.start_timeout
    others = [run["timeout"] for run in sdk.runs if run["cmd"] != START_COMMAND]
    assert others and set(others) == {SETTINGS.setup_timeout}


# ---------------------------------------------------------------------------- the API key never enters a sandbox


def test_nothing_the_backend_sends_to_a_sandbox_contains_the_api_key() -> None:
    """The boundary the live inspector cannot prove from inside: through the SDK port, a whole provision,
    action and destroy carry no API key in a command, an input, metadata, the network config or an id."""
    sdk = FakeSdk()
    b = backend(sdk)
    handle = b.provision(spec())
    sdk.reply = RunResult(0, json.dumps({"ok": {"url": HOME}}), False)
    b.execute(handle, "credential", {"tool": "browser.snapshot"})
    b.destroy(handle)
    key = SETTINGS.api_key.get_secret_value()
    everything = json.dumps(
        {"created": sdk.created, "runs": sdk.runs, "killed": sdk.killed}, default=str
    )
    assert key not in everything and "api_key" not in everything.lower()


def test_the_real_adapter_passes_the_key_only_to_the_provider_control_plane_never_to_a_command() -> (
    None
):
    box = StubBox()
    sdk = sdk_with(box)
    sdk.run(
        box.sandbox_id,
        "act",
        user="nexoro-driver",
        timeout=5,
        stdin_data='{"ping": true}',
        max_output=100,
    )
    sdk.run(box.sandbox_id, "start", user="root", timeout=5, stdin_data=None, max_output=100)
    assert "our-key" not in repr(box.commands.calls) and "our-key" not in repr(box.commands.stdin)
    assert all(
        "api_key" not in call for call in box.commands.calls
    )  # no key argument on any command call


def test_a_desktop_is_asked_for_by_name_lives_long_enough_and_answers_a_ping() -> None:
    sdk = FakeSdk()
    box = backend(sdk)
    plain, desk = box.provision(spec()), box.provision(spec().model_copy(update={"desktop": True}))
    configs = [json.loads(r["stdin"]) for r in sdk.runs if r["stdin"] and '"key"' in r["stdin"]]
    assert ["desktop" in c for c in configs] == [False, True]  # an old template never sees the word
    short, long = (made["timeout"] for made in sdk.created)
    assert short < 900 < long <= SETTINGS.max_timeout  # it outlives the wait for a person
    assert "agent" not in sdk.created[1]["metadata"]
    sdk.reply = RunResult(0, '{"ok": {"ready": true}}', False)
    assert box.ping(desk) and plain != desk
    sdk.reply = RunResult(1, '{"error": "driver_unavailable"}', False)
    assert not box.ping(desk)
    sdk.raise_on = ACT_COMMAND
    assert not box.ping(desk)
