# ruff: noqa: E501, S603, S404
"""The template side of S5, offline: the browser launcher and policy, the ``start`` sequencing and every
failure path, the template bundle (complete, importable on its own, matching the backend's contract),
the template definition, and the whole loop backend -> command -> client -> daemon -> driver."""

import json
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from app.sandbox import e2b_backend as backend_contract
from app.sandbox import template
from app.sandbox.driver_runtime import client, config, launcher, server, start
from app.sandbox.driver_runtime.config import parse_config
from app.sandbox.e2b_backend import ACT_COMMAND, START_COMMAND, E2BBackend, RunResult
from app.sandbox.egress import EgressPolicy
from app.sandbox.live_gate import LiveGateError
from tests.fake_browser import FakeBrowserEngine
from tests.test_browser_driver import HOME, SITE
from tests.test_e2b_backend import MASTER, SETTINGS, FakeSdk, spec

HOSTS = ("docs.example.com", "www.example.org")


# ---------------------------------------------------------------------------- launcher and policy


def test_the_browser_runs_without_the_back_forward_cache_so_go_back_always_fires_its_events() -> (
    None
):
    """Live: ``browser.back`` timed out (navigation_timeout). Playwright launches its own browsers with this
    flag; ours is started by ``start`` and only attached over CDP, so it must carry the flag itself."""
    args = launcher.chromium_args("/opt/chrome", HOSTS)
    assert "--disable-back-forward-cache" in args
    assert not any(
        "no-sandbox" in a or "disable-web-security" in a for a in args
    )  # nothing was loosened


def test_the_browser_is_started_headless_unproxied_and_with_every_unlisted_name_unresolvable() -> (
    None
):
    args = launcher.chromium_args("/opt/chrome", HOSTS)
    assert args[0] == "/opt/chrome" and "--headless=new" in args and "--no-proxy-server" in args
    assert "--no-sandbox" not in args and not any(
        "no-sandbox" in a or "disable-web-security" in a for a in args
    )  # its own sandbox is never switched off
    assert "--remote-debugging-address=127.0.0.1" in args and "--remote-debugging-port=9222" in args
    rules = next(a for a in args if a.startswith("--host-resolver-rules="))
    assert (
        rules
        == "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE docs.example.com, EXCLUDE www.example.org"
    )
    assert (
        "--disable-background-networking" in args
        and "--disable-sync" in args
        and "--disable-extensions" in args
    )


def test_with_no_hosts_every_name_is_unresolvable() -> None:
    assert launcher.resolver_rules([]) == "MAP * ~NOTFOUND"


def test_the_managed_policy_forbids_downloads_file_dialogs_popups_dns_over_https_and_secret_stores() -> (
    None
):
    p = launcher.managed_policy()
    assert (
        p["DownloadRestrictions"] == 3
        and p["AllowFileSelectionDialogs"] is False
        and p["DefaultPopupsSetting"] == 2
    )
    assert (
        p["DnsOverHttpsMode"] == "off"
        and p["PasswordManagerEnabled"] is False
        and p["SyncDisabled"] is True
    )
    assert "file://*" in p["URLBlocklist"] and "devtools://*" in p["URLBlocklist"]  # type: ignore[operator]
    assert (
        p["CommandLineFlagSecurityWarningsEnabled"] is False
    )  # else a bar covers a desktop's page
    assert json.loads(launcher.policy_json()) == p
    # where Chrome for Testing, the shipped build, looks: it ignores the folder of a plain Chromium
    assert launcher.POLICY_DIRS[0] == "/etc/opt/chrome_for_testing/policies/managed"


def test_the_browser_binary_is_found_inside_the_templates_browser_directory(tmp_path: Path) -> None:
    assert launcher.find_chromium(str(tmp_path)) is None
    binary = tmp_path / "chromium-1234" / "chrome-linux" / "chrome"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    assert launcher.find_chromium(str(tmp_path)) == str(binary)


# ---------------------------------------------------------------------------- start: sequencing and failure paths


class Proc:
    def __init__(self, exits: int | None = None) -> None:
        self.exits, self.killed = exits, False

    def poll(self) -> int | None:
        return self.exits

    def kill(self) -> None:
        self.killed = True


class Harness:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(launcher, "POLICY_DIRS", (str(tmp / "policies"), str(tmp / "other")))
        self.tmp = tmp
        self.cfg = tmp / "env.json"
        self.status = tmp / "status"
        self.cfg.write_text(json.dumps(valid()))
        self.spawned: list[tuple[list[str], str, dict[str, str]]] = []
        self.procs: list[Proc] = []
        self.browser_ok = True
        self.daemon_status: str | None = "ready"
        self.browser_exit: int | None = None
        self.daemon_exit: int | None = None
        self.spawn_error: dict[int, Exception] = {}
        self.binary: str | None = "/opt/chrome"
        self.ping_ok = True
        self.on_ready: Any = None  # called when the daemon's status is polled as ready
        self.on_ping: Any = None  # called when the ping is answered

    def spawn(self, args: list[str], user: str, env: dict[str, str]) -> Proc:
        n = len(self.spawned)
        self.spawned.append((args, user, env))
        if n in self.spawn_error:
            raise self.spawn_error[n]
        proc = Proc(self.browser_exit if n == 0 else self.daemon_exit)
        self.procs.append(proc)
        if n == 1 and self.daemon_status is not None:
            self.status.write_text(
                self.daemon_status
            )  # the daemon has loaded its configuration by now
            if self.on_ready:
                self.on_ready()
        return proc

    def ping(self) -> bool:
        if self.on_ping:
            self.on_ping()
        return self.ping_ok

    def run(self) -> int:
        return start.main(
            spawn=self.spawn, browser_ready=lambda: self.browser_ok, ping=self.ping, config_path=str(self.cfg), run_dir=str(self.tmp / "run"),
            status_path=str(self.status), find_browser=lambda: self.binary, sleep=lambda s: None, chown=lambda p, u: None,
        )  # fmt: skip


def valid() -> dict[str, Any]:
    from tests.test_driver_runtime import valid_config

    return valid_config()


@pytest.fixture
def h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    monkeypatch.setattr(start, "BROWSER_WAIT", 0.05)
    monkeypatch.setattr(start, "DAEMON_WAIT", 0.05)
    monkeypatch.setattr(start, "PING_WAIT", 0.05)
    monkeypatch.setattr(start, "LOG_DIR", str(tmp_path / "logs"))
    return Harness(tmp_path, monkeypatch)


def test_start_launches_the_browser_then_the_daemon_as_the_right_users_with_clean_environments(
    h: Harness,
) -> None:
    assert h.run() == 0
    (b_args, b_user, b_env), (d_args, d_user, d_env) = h.spawned
    assert (b_user, d_user) == (config.BROWSER_USER, config.DRIVER_USER)
    assert (
        b_args[0] == "/opt/chrome"
        and "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE docs.example.com, EXCLUDE www.example.org"
        in b_args
    )
    assert d_args == [start.PYTHON, "-m", "app.sandbox.driver_runtime.server"]
    assert set(b_env) == {"HOME", "PATH"} and set(d_env) == {
        "PYTHONPATH",
        "PATH",
        "HOME",
    }  # nothing ambient is inherited
    for folder in ("policies", "other"):
        assert json.loads((h.tmp / folder / "nexoro.json").read_text())["DownloadRestrictions"] == 3
    assert (h.tmp / "run").is_dir() and not any(p.killed for p in h.procs)


def test_start_never_puts_the_key_or_the_configuration_on_any_command_line_or_environment(
    h: Harness,
) -> None:
    key = json.loads(h.cfg.read_text())["key"]
    assert h.run() == 0
    assert key not in json.dumps(h.spawned) and str(h.cfg) not in json.dumps(
        [a for a, _, _ in h.spawned]
    )


@pytest.mark.parametrize(
    ("setup", "code", "killed"),
    [
        ("no_config", 2, 0),
        ("bad_config", 2, 0),
        ("no_browser", 3, 0),
        ("browser_spawn_fails", 4, 0),
        ("browser_never_ready", 6, 1),
        ("browser_exits_early", 6, 1),
        ("daemon_spawn_fails", 7, 1),
        ("daemon_never_ready", 8, 2),
        ("daemon_exits_early", 8, 2),
        ("daemon_reports_failure", 8, 2),
    ],
)
def test_every_failure_path_stops_with_a_distinct_code_and_kills_what_it_started(
    h: Harness, setup: str, code: int, killed: int
) -> None:
    if setup == "no_config":
        h.cfg.unlink()
    elif setup == "bad_config":
        h.cfg.write_text('{"key": "zz"}')
    elif setup == "no_browser":
        h.binary = None
    elif setup == "browser_spawn_fails":
        h.spawn_error[0] = OSError("no such user")
    elif setup == "browser_never_ready":
        h.browser_ok = False
    elif setup == "browser_exits_early":
        h.browser_exit = 1
    elif setup == "daemon_spawn_fails":
        h.spawn_error[1] = OSError("boom")
    elif setup == "daemon_never_ready":
        h.daemon_status = None
    elif setup == "daemon_exits_early":
        h.daemon_exit = 1
    elif setup == "daemon_reports_failure":
        h.daemon_status = "browser_unavailable"
    assert h.run() == code
    assert sum(p.killed for p in h.procs) == killed


def test_a_daemon_that_says_ready_but_does_not_answer_fails_start_and_is_killed(h: Harness) -> None:
    """Readiness is functional: the status word alone (a process that started) is not enough."""
    h.ping_ok = False
    assert h.run() == 9
    assert sum(p.killed for p in h.procs) == 2  # the browser and the daemon


def test_a_failed_start_reports_one_fixed_reason_and_the_bounded_log_tails_on_stderr(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    logs = h.tmp / "logs"
    logs.mkdir()
    (logs / "daemon.log").write_text("x" * 5000 + "Traceback ... RealCause: boom")
    (logs / "browser.log").write_text("chrome: could not start")
    h.ping_ok = False
    assert h.run() == 9
    err = capsys.readouterr().err
    assert "nexoro-start failed: code=9 reason=daemon_not_answering" in err
    assert "chrome: could not start" in err and err.rstrip().endswith(
        "RealCause: boom"
    )  # the cause survives
    assert len(err) < 2 * start.TAIL + 400  # bounded: never the whole log


def test_a_successful_start_prints_nothing(h: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    assert h.run() == 0
    assert tuple(capsys.readouterr()) == ("", "")


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("no_browser", "browser_not_installed"),
        ("browser_never_ready", "browser_not_ready"),
        ("daemon_never_ready", "daemon_not_ready"),
    ],
)
def test_every_failure_code_has_a_fixed_reason(
    h: Harness, capsys: pytest.CaptureFixture[str], setup: str, reason: str
) -> None:
    if setup == "no_browser":
        h.binary = None
    elif setup == "browser_never_ready":
        h.browser_ok = False
    else:
        h.daemon_status = None
    assert h.run() != 0
    assert f"reason={reason}" in capsys.readouterr().err


def test_the_children_write_to_root_only_log_files_and_a_missing_log_dir_never_stops_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(start, "LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "logs").mkdir()
    seen: list[dict[str, Any]] = []

    def fake_popen(args: list[str], **kw: Any) -> object:
        seen.append(kw)
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    start._spawn(["/opt/chrome"], config.BROWSER_USER, {})
    start._spawn(["python"], config.DRIVER_USER, {})
    assert [kw["stdout"].name for kw in seen] == [
        str(tmp_path / "logs" / "browser.log"),
        str(tmp_path / "logs" / "daemon.log"),
    ]
    assert all(kw["stderr"] is kw["stdout"] and kw["stdin"] == subprocess.DEVNULL for kw in seen)
    monkeypatch.setattr(start, "LOG_DIR", str(tmp_path / "missing" / "dir"))  # cannot be opened
    seen.clear()
    start._spawn(["python"], config.DRIVER_USER, {})
    assert seen[0]["stdout"] == subprocess.DEVNULL  # diagnostics never decide whether it starts


class FakeSocket:
    reply = b'{"ok": {"ready": true}}\n'
    sent: list[bytes] = []

    def __init__(self, *a: Any) -> None:
        pass

    def __enter__(self) -> "FakeSocket":
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    def settimeout(self, seconds: float) -> None:
        return None

    def connect(self, path: str) -> None:
        if path == "/refuse":
            raise ConnectionRefusedError

    def sendall(self, data: bytes) -> None:
        FakeSocket.sent.append(data)

    def recv(self, n: int) -> bytes:
        reply, FakeSocket.reply = FakeSocket.reply, b""
        return reply


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b'{"ok": {"ready": true}}\n', True),
        (b'{"ok": {"ready": false}}\n', False),
        (b'{"error": "driver_error"}\n', False),
        (b"not json\n", False),
        (b"", False),
    ],
)
def test_the_ping_is_true_only_for_the_daemons_own_ready_reply(
    monkeypatch: pytest.MonkeyPatch, reply: bytes, expected: bool
) -> None:
    monkeypatch.setattr(socket, "socket", FakeSocket)
    monkeypatch.setattr(socket, "AF_UNIX", 1, raising=False)
    FakeSocket.reply, FakeSocket.sent = reply, []
    assert start._ping("/run/x.sock") is expected
    assert FakeSocket.sent == [
        b'{"ping": true}\n'
    ]  # the existing protocol: nothing new on the wire


def test_a_refused_connection_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "socket", FakeSocket)
    monkeypatch.setattr(socket, "AF_UNIX", 1, raising=False)
    assert start._ping("/refuse") is False


def refuse_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key file cannot be unlinked (a root-owned directory, an immutable bit...)."""
    real_unlink = Path.unlink

    def refuse(self: Path, *a: Any, **k: Any) -> None:
        if self.name == "env.json":
            raise PermissionError(13, "Permission denied")
        real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", refuse)


def test_start_removes_the_key_file_only_after_the_daemon_is_ready_and_answering(
    h: Harness,
) -> None:
    """Seen live (config_present=True): the daemon cannot delete the file, so root does, after readiness."""
    present_when_ready: list[bool] = []
    h.on_ready = lambda: present_when_ready.append(
        h.cfg.exists()
    )  # the daemon has loaded it by now
    h.on_ping = lambda: present_when_ready.append(h.cfg.exists())
    assert h.cfg.exists()
    assert h.run() == 0
    assert present_when_ready == [True, True]  # still there while readiness is being confirmed ...
    assert not h.cfg.exists()  # ... and gone before start reports success


def test_start_fails_closed_and_stops_both_processes_if_the_key_file_cannot_be_removed(
    h: Harness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    refuse_removal(monkeypatch)
    assert (
        h.run() == start.KEY_FILE_NOT_REMOVED
    )  # never 0: a ready daemon with the key on disk is not "up"
    assert sum(p.killed for p in h.procs) == 2  # the browser AND the daemon are stopped
    err = capsys.readouterr().err
    assert "reason=key_file_not_removed" in err and "SECURITY" in err
    assert h.cfg.exists()  # and the report says honestly that it is still there


@pytest.mark.parametrize(
    ("failure", "code", "killed"),
    [
        ("no_config", 2, 0),
        ("bad_config", 2, 0),
        ("no_browser", 3, 0),
        ("browser_spawn_fails", 4, 0),  # process launch failure
        ("browser_never_ready", 6, 1),  # readiness failure
        ("browser_exits_early", 6, 1),
        ("daemon_spawn_fails", 7, 1),  # process launch failure
        ("daemon_never_ready", 8, 2),  # daemon timeout
        ("daemon_exits_early", 8, 2),
        ("daemon_reports_failure", 8, 2),
        ("daemon_does_not_answer", 9, 2),
    ],
)
def test_the_key_file_is_removed_on_every_failure_path_and_the_original_failure_is_kept(
    h: Harness, failure: str, code: int, killed: int
) -> None:
    if failure == "no_config":
        h.cfg.unlink()
    elif failure == "bad_config":
        h.cfg.write_text('{"key": "zz"}')
    elif failure == "no_browser":
        h.binary = None
    elif failure == "browser_spawn_fails":
        h.spawn_error[0] = OSError("no such user")
    elif failure == "browser_never_ready":
        h.browser_ok = False
    elif failure == "browser_exits_early":
        h.browser_exit = 1
    elif failure == "daemon_spawn_fails":
        h.spawn_error[1] = OSError("boom")
    elif failure == "daemon_never_ready":
        h.daemon_status = None
    elif failure == "daemon_exits_early":
        h.daemon_exit = 1
    elif failure == "daemon_reports_failure":
        h.daemon_status = "browser_unavailable"
    else:
        h.ping_ok = False
    assert h.run() == code  # the REAL cause, not a generic one
    assert sum(p.killed for p in h.procs) == killed
    assert not h.cfg.exists()  # a failed start leaves no key on disk either


@pytest.mark.parametrize(
    "failure", ["browser_never_ready", "daemon_never_ready", "daemon_spawn_fails"]
)
def test_if_the_key_file_cannot_be_removed_on_a_failure_path_the_original_code_stays_and_the_report_says_so(
    h: Harness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    refuse_removal(monkeypatch)
    if failure == "browser_never_ready":
        h.browser_ok, code = False, 6
    elif failure == "daemon_never_ready":
        h.daemon_status, code = None, 8
    else:
        h.spawn_error[1], code = OSError("boom"), 7
    assert h.run() == code  # not masked by the removal problem
    assert "SECURITY: the key file could not be removed" in capsys.readouterr().err


def test_start_clears_a_stale_status_so_an_old_ready_cannot_pass(h: Harness) -> None:
    h.status.write_text("ready")
    h.daemon_status = None
    assert h.run() == 8


# ---------------------------------------------------------------------------- the bundle and the contract


def test_the_template_bundle_is_complete_and_imports_with_nothing_but_the_standard_library_and_pydantic(
    tmp_path: Path,
) -> None:
    import ast

    assert template.missing_from_bundle() == []
    third_party: set[str] = set()
    for relative in template.BUNDLE:
        for node in ast.walk(ast.parse((template.SANDBOX / relative).read_text(encoding="utf-8"))):
            names = (
                [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
            )
            names += [a.name for a in node.names] if isinstance(node, ast.Import) else []
            third_party |= {
                n.split(".")[0]
                for n in names
                if n and n.split(".")[0] not in sys.stdlib_module_names
            }
    assert third_party == {
        "app",
        "pydantic",
        "playwright",
    }  # playwright only inside engine.connect, lazily
    files = template.stage(tmp_path / "ctx")
    assert (
        "bin/start" in files
        and "bin/act" in files
        and "lib/app/sandbox/driver_runtime/server.py" in files
    )
    assert not any(
        "e2b" in f or "service" in f or "postgres" in f for f in files
    )  # nothing the driver does not need
    probe = "import app.sandbox.driver_runtime.server, app.sandbox.driver_runtime.client, app.sandbox.driver_runtime.start, app.sandbox.driver_runtime.engine, app.sandbox.browser_driver"
    env = {
        "PYTHONPATH": str(tmp_path / "ctx" / "lib"),
        "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
    }
    ok = subprocess.run(
        [sys.executable, "-s", "-c", probe],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ok.returncode == 0, (
        ok.stderr
    )  # importable from the staged bundle alone (cwd is NOT the backend)
    gone = subprocess.run(
        [sys.executable, "-s", "-c", "import app.core"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert gone.returncode != 0  # the bundle carries no application code beyond the driver


def test_staging_refuses_a_directory_that_is_not_empty(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("")
    with pytest.raises(FileExistsError):
        template.stage(tmp_path)


def test_the_shims_clear_the_environment_and_run_only_the_bundled_modules() -> None:
    for shim, module in ((template.START_SHIM, "start"), (template.ACT_SHIM, "client")):
        assert (
            shim.startswith("#!/bin/sh\nexec env -i ")
            and f"-m app.sandbox.driver_runtime.{module}" in shim
            and "\r" not in shim
        )
        assert "/opt/nexoro/venv/bin/python" in shim and "PATH=/usr/bin:/bin" in shim


def test_the_runtime_and_the_backend_agree_on_every_part_of_the_contract() -> None:
    assert (config.ACT_COMMAND, config.START_COMMAND) == (ACT_COMMAND, START_COMMAND)
    assert (config.CONFIG_PATH, config.DRIVER_USER) == (
        backend_contract.CONFIG_PATH,
        backend_contract.DRIVER_USER,
    )
    assert (
        config.MAX_REQUEST <= 65_536 and server.MAX_REPLY < 65_536
    )  # a reply always fits the backend's cap
    assert template.START_SHIM.count(config.CONFIG_PATH) == 0  # the shim knows no secret path


def test_the_template_definition_pins_its_dependencies_and_keeps_the_image_resolver(
    tmp_path: Path,
) -> None:
    template.stage(tmp_path / "ctx")
    from e2b import Template

    dockerfile = Template.to_dockerfile(template.definition(tmp_path / "ctx"))
    for needle in (
        template.PLAYWRIGHT,
        template.PYDANTIC,
        "useradd --system",
        "nexoro-driver",
        "nexoro-browser",
        "playwright install --with-deps chromium",
        "/opt/nexoro/lib",
        "/opt/nexoro/bin",
    ):
        assert needle in dockerfile, needle
    # The image's resolver is untouched: removing it before the downloads broke the first live build's pip step.
    assert "nsswitch" not in dockerfile and "resolv.conf" not in dockerfile
    assert (
        "--no-sandbox" not in dockerfile
        and "E2B_API_KEY" not in dockerfile
        and "NEXORO" not in dockerfile.replace("nexoro", "")
    )


def test_copy_sources_exist_in_the_staged_context_and_land_where_the_runtime_looks(
    tmp_path: Path,
) -> None:
    from e2b import Template
    from e2b.template.utils import calculate_files_hash

    template.stage(tmp_path / "ctx")
    dockerfile = Template.to_dockerfile(template.definition(tmp_path / "ctx"))
    for src, dest in (("lib", "/opt/nexoro/lib"), ("bin", "/opt/nexoro/bin")):
        assert f"COPY {src} {dest}" in dockerfile
        calculate_files_hash(src, dest, str(tmp_path / "ctx"), [], False, None)  # raises if empty
    assert (tmp_path / "ctx" / "bin" / "start").is_file()
    assert start.LIB == "/opt/nexoro/lib" and start.PYTHON.startswith(template.OPT + "/venv/")
    assert (
        config.BROWSERS_PATH == f"{template.OPT}/browsers"
    )  # install location == where the runtime looks
    assert f"PLAYWRIGHT_BROWSERS_PATH={config.BROWSERS_PATH}" in dockerfile


def test_the_build_ends_with_the_browser_smoke_test_that_drives_the_runtime_launch_path(
    tmp_path: Path,
) -> None:
    from e2b import Template

    template.stage(tmp_path / "ctx")
    dockerfile = Template.to_dockerfile(template.definition(tmp_path / "ctx"))
    assert (
        dockerfile.rstrip().splitlines()[-1].endswith("app.sandbox.driver_runtime.smoke")
    )  # the last step
    assert "driver_runtime/smoke.py" in template.BUNDLE
    assert (tmp_path / "ctx" / "lib" / "app" / "sandbox" / "driver_runtime" / "smoke.py").is_file()
    assert "--no-sandbox" not in template.SMOKE  # the browser's own sandbox stays ON
    assert template.SMOKE.startswith("set -eu; env -i ")  # nothing ambient reaches it
    shell = Path("/bin/sh")
    if shell.exists():  # syntax only; the real run needs the template
        assert subprocess.run([str(shell), "-n", "-c", template.SMOKE], check=False).returncode == 0


def test_building_a_template_is_refused_without_the_live_gate_and_never_reaches_the_sdk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import e2b

    def must_not_run(*a: Any, **k: Any) -> Any:
        raise AssertionError("the SDK was called")

    monkeypatch.setattr(e2b.Template, "build", staticmethod(must_not_run))
    for environ in ({}, {"NEXORO_E2B_API_KEY": "k"}):
        with pytest.raises(LiveGateError):
            template.build("name", environ=environ, workdir=tmp_path)


# ---------------------------------------------------------------------------- the whole loop, offline


class LoopSdk(FakeSdk):
    """Plays the provider AND the template: the config the backend writes becomes a real driver behind a
    real daemon loop; ACT commands run the real client against it. Everything between is the real code."""

    def __init__(self) -> None:
        super().__init__()
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []
        self.address: Any = None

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
        super().run(
            sandbox_id,
            cmd,
            user=user,
            timeout=timeout,
            stdin_data=stdin_data,
            max_output=max_output,
        )
        if config.CONFIG_PATH in cmd:
            import socket

            from app.sandbox.browser_driver import BrowserDriver

            cfg = parse_config(
                stdin_data or ""
            )  # the backend's file must satisfy the daemon's strict parser
            driver = BrowserDriver(
                key=cfg.key,
                handle=cfg.handle,
                tenant=cfg.tenant,
                agent=cfg.agent,
                task=cfg.task,
                attempt=cfg.attempt,
                policy=cfg.policy,
                engine=FakeBrowserEngine(SITE),
            )
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            self.address = listener.getsockname()
            thread = threading.Thread(
                target=server.serve, args=(listener, driver, self.stop), daemon=True
            )
            thread.start()
            self.threads.append(thread)
        if cmd == ACT_COMMAND:
            reply = client.exchange((stdin_data or "").encode(), self.address)
            return RunResult(0 if "ok" in reply else 1, json.dumps(reply), False)
        return RunResult(0, "", False)

    def kill(self, sandbox_id: str) -> bool:
        self.stop.set()
        return super().kill(sandbox_id)


def test_the_backend_the_client_the_daemon_and_the_driver_work_as_one_and_refuse_misuse() -> None:
    sdk = LoopSdk()
    policy = EgressPolicy(("docs.example.com",))
    b = E2BBackend(SETTINGS, MASTER, sdk=sdk, resolver=lambda host: ["93.184.216.34"], environ={})
    s = spec(policy)
    handle = b.provision(s)
    from app.sandbox.environment import Environment

    env = Environment(
        b,
        handle,
        MASTER,
        tenant=s.tenant_id,
        agent=s.agent_id,
        task=s.task_id,
        attempt=1,
        live=lambda: None,
        policy=policy.digest,
    )
    page = env.act({"tool": "browser.navigate", "url": HOME})
    assert page["url"] == HOME and page["text"] == "welcome"
    assert env.act({"tool": "browser.snapshot"})["title"] == "Docs"
    from app.sandbox.e2b_backend import EnvironmentFault
    from app.sandbox.environment import CredentialRejected  # noqa: F401

    with pytest.raises(EnvironmentFault) as blocked:
        env.act({"tool": "browser.navigate", "url": "https://evil.example.net/"})
    assert blocked.value.code == "destination_not_allowed"
    with pytest.raises(
        EnvironmentFault
    ) as other:  # a credential minted for another policy is refused by the daemon's binding
        Environment(
            b,
            handle,
            MASTER,
            tenant=s.tenant_id,
            agent=s.agent_id,
            task=s.task_id,
            attempt=1,
            live=lambda: None,
            policy="0" * 64,
        ).act({"tool": "browser.snapshot"})
    assert other.value.code == "credential_binding"
    b.destroy(handle)
    assert sdk.killed == [handle]


# ---------------------------------------------------------------------------- a desktop (S7-T01)


def test_a_desktop_starts_the_screen_first_and_the_browser_in_a_window_on_it(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.cfg.write_text(json.dumps({**valid(), "desktop": True}))
    screen: dict[str, bool] = {"up": True}
    spawned: list[tuple[list[str], str, dict[str, str]]] = []
    procs: list[Proc] = []

    def spawn(args: list[str], user: str, env: dict[str, str]) -> Proc:
        spawned.append((args, user, env))
        procs.append(Proc())
        if len(spawned) == 3:
            h.status.write_text("ready")
        return procs[-1]

    def run() -> int:
        return start.main(
            spawn=spawn, browser_ready=lambda: True, screen_ready=lambda: screen["up"], ping=lambda: True,
            config_path=str(h.cfg), run_dir=str(h.tmp / "run"), status_path=str(h.status),
            find_browser=lambda: "/opt/chrome", sleep=lambda s: None, chown=lambda p, u: None,
        )  # fmt: skip

    assert run() == 0
    (display, owner, _), (browser, user, env), (_, _, daemon_env) = spawned
    assert display == launcher.display_args() and owner == user == config.BROWSER_USER
    assert "-nolisten" in display and env["DISPLAY"] == config.DISPLAY
    assert "DISPLAY" not in daemon_env
    assert not any("headless" in a or "no-sandbox" in a for a in browser)
    headless = launcher.chromium_args("/opt/chrome", HOSTS)
    assert set(headless) - set(launcher.chromium_args("/opt/chrome", HOSTS, True)) == {
        "--headless=new"
    }  # nothing else about the browser's safety changes
    monkeypatch.setattr(start, "DISPLAY_WAIT", 0.05)
    screen["up"] = False
    spawned.clear()
    procs.clear()
    h.cfg.write_text(json.dumps({**valid(), "desktop": True}))
    assert run() == 11 and len(spawned) == 1 and procs[0].killed


def test_a_screen_fits_the_connector_and_a_screenshot_fits_every_limit_on_its_way() -> None:
    from app.connectors.computer import MAX_HEIGHT, MAX_IMAGE_CHARS, MAX_WIDTH
    from app.sandbox.driver_runtime import client, screen
    from app.sandbox.e2b_backend import E2BSettings
    from app.sandbox.models import Limits

    assert config.SCREEN_WIDTH <= MAX_WIDTH and config.SCREEN_HEIGHT <= MAX_HEIGHT
    encoded = 4 * -(-screen.MAX_PNG // 3)
    assert encoded <= MAX_IMAGE_CHARS < client.MAX_REPLY == E2BSettings.max_reply_bytes
    assert client.MAX_REPLY <= Limits().max_output_bytes


def test_the_picture_is_taken_with_a_fixed_command_and_a_bad_one_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    from app.sandbox.browser_driver import DriverRefusal
    from app.sandbox.driver_runtime import screen
    from tests.fake_environment import screen_png

    calls: list[tuple[Any, Any]] = []
    out = [base64.b64decode(screen_png(1024, 768))]

    def run(args: Any, **kw: Any) -> Any:
        calls.append((args, kw["env"]))
        return subprocess.CompletedProcess(args, 0, stdout=out[0])

    monkeypatch.setattr(subprocess, "run", run)
    shot = screen.capture()
    assert (shot["width"], shot["height"]) == (1024, 768)
    assert calls == [(screen.CAPTURE, {"DISPLAY": ":99"})]
    for bad, code in ((b"", "screenshot_failed"), (b"x" * 600_001, "screenshot_too_large")):
        out[0] = bad
        with pytest.raises(DriverRefusal, match=code):
            screen.capture()
