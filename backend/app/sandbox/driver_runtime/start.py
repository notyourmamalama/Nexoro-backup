# ruff: noqa: E501 - prose docstrings
"""``/opt/nexoro/bin/start``: runs as root, once, after the backend has written the hosts file and the
configuration. It prepares the directories, starts the browser as the unprivileged browser user, waits
until it answers, starts the driver daemon as the driver user, waits until it says ``ready``, and exits 0.

It must DETACH completely (new session, no inherited pipes) or the provider's command would never
return. Readiness is FUNCTIONAL: the daemon says ``ready`` and then answers a ``{"ping": true}`` over its
socket (the protocol that already exists) before ``start`` exits 0. On any failure it kills what it
started and exits non-zero; the backend then destroys the whole sandbox. Both children write their output
to root-only files in ``LOG_DIR`` (never readable by the browser or the driver), and a failure prints ONE
fixed reason plus the bounded tail of those files to stderr, so a failed start can be diagnosed. On success
it prints nothing. The launcher functions and the process calls are injectable so the sequencing and every
failure path are testable without a browser or root."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.sandbox.driver_runtime import launcher
from app.sandbox.driver_runtime.config import (
    BROWSER_USER,
    CDP_HOST,
    CDP_PORT,
    CONFIG_PATH,
    DISPLAY,
    DISPLAY_SOCKET,
    DRIVER_USER,
    RUN_DIR,
    SOCKET_PATH,
    STATUS_PATH,
    ConfigError,
    parse_config,
)

DISPLAY_WAIT = 5.0
BROWSER_WAIT = 30.0
DAEMON_WAIT = 30.0
PING_WAIT = 5.0  # the daemon has said ``ready``: it must also answer, quickly
LOG_DIR = "/run/nexoro-start"  # root-only; neither the browser user nor the driver user can read or alter it
TAIL = 1500  # bytes of each log shown on a failure
REASONS = {
    2: "config_invalid", 3: "browser_not_installed", 4: "browser_spawn_failed", 5: "run_dir_failed",
    6: "browser_not_ready", 7: "daemon_spawn_failed", 8: "daemon_not_ready", 9: "daemon_not_answering",
    10: "key_file_not_removed", 11: "display_not_ready",
}  # fmt: skip
KEY_FILE_NOT_REMOVED = 10  # a SECURITY failure: the environment key would still be on disk
PYTHON = "/opt/nexoro/venv/bin/python"
LIB = "/opt/nexoro/lib"


def _log_sink(user: str) -> Any:
    """A root-owned append-only file the child inherits as stdout and stderr (it need not be able to open
    it), or DEVNULL when no log can be kept: diagnostics never decide whether the environment starts."""
    name = "browser.log" if user == BROWSER_USER else "daemon.log"
    try:
        return open(Path(LOG_DIR, name), "ab")  # noqa: SIM115 - handed to the child, closed below
    except OSError:
        return subprocess.DEVNULL


def _spawn(args: list[str], user: str, env: dict[str, str]) -> Any:
    sink = _log_sink(user)
    try:
        return subprocess.Popen(  # noqa: S603 - fixed argument lists built in this module
            args, user=user, group=user, env=env, start_new_session=True, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
        )  # fmt: skip
    finally:
        if sink is not subprocess.DEVNULL:
            sink.close()  # the child keeps its own descriptor


def cdp_ready() -> bool:
    try:
        with urllib.request.urlopen(
            f"http://{CDP_HOST}:{CDP_PORT}/json/version", timeout=1
        ) as reply:  # noqa: S310
            return bool(json.loads(reply.read()).get("Browser"))
    except (OSError, ValueError):
        return False


def _ping(path: str = SOCKET_PATH) -> bool:
    """One ``{"ping": true}`` over the daemon's Unix socket (root may connect to the 0600 socket). True only
    for the daemon's own ``{"ok": {"ready": true}}``: the socket is connectable AND the protocol answers."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:  # type: ignore[attr-defined,unused-ignore]
            sock.settimeout(PING_WAIT)
            sock.connect(path)
            sock.sendall(b'{"ping": true}\n')
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        return bool(json.loads(data.split(b"\n", 1)[0]) == {"ok": {"ready": True}})
    except (OSError, ValueError):
        return False


def _tail(path: Path, limit: int = TAIL) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - limit))
            return handle.read().decode(errors="replace").strip()
    except OSError:
        return ""


def _report(code: int, log_dir: str, key_file_left: bool = False) -> None:
    """On failure only: one fixed reason and the bounded tail of each child's log, to stderr."""
    lines = [f"nexoro-start failed: code={code} reason={REASONS.get(code, 'unknown')}"]
    for name in ("browser.log", "daemon.log"):
        text = _tail(Path(log_dir, name))
        if text:
            lines += [f"--- {name} (last {TAIL} bytes) ---", text]
    if key_file_left:
        lines.append("SECURITY: the key file could not be removed from this sandbox")
    print("\n".join(lines), file=sys.stderr)  # noqa: T201 - the one place this module prints


def display_ready(path: str = DISPLAY_SOCKET) -> bool:
    """The virtual screen accepts a connection."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:  # type: ignore[attr-defined,unused-ignore]
            sock.settimeout(1)
            sock.connect(path)
        return True
    except OSError:
        return False


def browser_environment(desktop: bool) -> dict[str, str]:
    env = {"HOME": f"/home/{BROWSER_USER}", "PATH": "/usr/bin:/bin"}
    return {**env, "DISPLAY": DISPLAY} if desktop else env


def _wait(
    check: Callable[[], bool], seconds: float, process: Any, sleep: Callable[[float], None]
) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False  # it exited: no point waiting
        if check():
            return True
        sleep(0.2)
    return False


def _remove_key_file(path: str) -> bool:
    """Remove the key file and CONFIRM it is gone (True only if nothing is left at ``path``). Found live: the
    daemon (user nexoro-driver) cannot delete it, because /etc/nexoro is owned by root and unlinking needs
    write access to the DIRECTORY, so the file with the environment key stayed on disk. ``start`` runs as root,
    and by the time it removes the file the daemon has loaded it (status ``ready``) or been killed."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass  # judged below by whether the file is still there, not by why unlinking failed
    try:
        return not os.path.lexists(path)
    except OSError:
        return False  # cannot even tell: not confirmed


def main(**kwargs: Any) -> int:
    """``_start`` plus the key-file removal on EVERY path and the failure report (stderr, only on failure).

    Successful initialization requires the key file to be gone: ``_start`` removes it before it can return 0
    and kills the browser and the daemon if it cannot (code 9..10). On a failure path the file is removed too,
    best effort; if even that fails the report says so."""
    path = kwargs.get("config_path", CONFIG_PATH)
    try:
        code = _start(**kwargs)
    finally:
        removed = _remove_key_file(path)
    if code == 0 and not removed:  # cannot happen if _start checked; fail closed if it ever does
        code = KEY_FILE_NOT_REMOVED
    if code != 0:
        _report(code, LOG_DIR, key_file_left=not removed)
    return code


def _start(
    *,
    spawn: Callable[[list[str], str, dict[str, str]], Any] = _spawn,
    browser_ready: Callable[[], bool] = cdp_ready,
    screen_ready: Callable[[], bool] = display_ready,
    ping: Callable[[], bool] = _ping,
    config_path: str = CONFIG_PATH,
    run_dir: str = RUN_DIR,
    status_path: str = STATUS_PATH,
    find_browser: Callable[[], str | None] = launcher.find_chromium,
    sleep: Callable[[float], None] = time.sleep,
    chown: Callable[[str, str], None] | None = None,
) -> int:
    try:
        config = parse_config(Path(config_path).read_text())  # validate only: the daemon deletes it
    except (OSError, ConfigError):
        return 2
    binary = find_browser()
    if binary is None:
        return 3
    started: list[Any] = []

    def fail(code: int) -> int:
        for process in started:
            try:
                process.kill()
            except OSError:
                continue
        return code

    try:
        os.makedirs(run_dir, mode=0o700, exist_ok=True)
        (chown or _chown)(run_dir, DRIVER_USER)
        Path(status_path).unlink(missing_ok=True)
        os.makedirs(launcher.POLICY_DIR, exist_ok=True)
        Path(launcher.POLICY_DIR, "nexoro.json").write_text(launcher.policy_json())
    except OSError:
        return 5
    try:
        os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)
    except OSError:
        pass  # no logs then: diagnostics never decide whether the environment starts
    browser_env = browser_environment(config.desktop)
    if config.desktop:
        try:
            display = spawn(launcher.display_args(), BROWSER_USER, browser_env)
        except OSError:
            return 11
        started.append(display)
        if not _wait(screen_ready, DISPLAY_WAIT, display, sleep):
            return fail(11)
    try:
        browser = spawn(
            launcher.chromium_args(binary, config.policy.hosts, config.desktop),
            BROWSER_USER,
            browser_env,
        )
    except OSError:
        return fail(4)
    started.append(browser)
    if not _wait(browser_ready, BROWSER_WAIT, browser, sleep):
        return fail(6)
    try:
        daemon = spawn(
            [PYTHON, "-m", "app.sandbox.driver_runtime.server"],
            DRIVER_USER,
            {"PYTHONPATH": LIB, "PATH": "/usr/bin:/bin", "HOME": f"/home/{DRIVER_USER}"},
        )
    except OSError:
        return fail(7)
    started.append(daemon)
    ready = lambda: Path(status_path).exists() and Path(status_path).read_text() == "ready"  # noqa: E731
    if not _wait(ready, DAEMON_WAIT, daemon, sleep):
        return fail(8)
    if not _wait(
        ping, PING_WAIT, daemon, sleep
    ):  # connectable AND answering, not merely "a process started"
        return fail(9)
    # Only now, with the daemon ready (it loaded the file before saying so), take the key off the disk. If it
    # cannot be confirmed gone, the environment must not come up: stop both processes and say so.
    if not _remove_key_file(config_path):
        return fail(KEY_FILE_NOT_REMOVED)
    return 0


def _chown(path: str, user: str) -> None:
    import shutil

    shutil.chown(path, user=user, group=user)


if __name__ == "__main__":
    sys.exit(main())
