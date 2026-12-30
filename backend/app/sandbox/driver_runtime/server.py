# ruff: noqa: E501 - prose docstrings
"""The driver daemon: ONE long-lived process per environment, owned by the driver user, holding the
verification key, the replay memory, the element references and the browser connection (a browser
page must outlive any single ``act`` command, so the daemon is what makes actions stateful).

It answers one JSON line per connection on a Unix socket only the driver user can open:

    {"ping": true}                          -> {"ok": {"ready": true}}
    {"credential": "...", "action": {...}}  -> {"ok": {observation}} | {"error": "<fixed code>"}

Everything that decides lives in ``BrowserDriver`` (credential, bindings, replay, rules, bounds). This
file only frames bytes, bounds sizes and time, maps any failure to a fixed code, and shuts down cleanly.
Nothing the page or a client sent is ever echoed back, written to a log, or kept: there is no log."""

import json
import os
import signal
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.sandbox.browser_driver import BrowserDriver, DriverRefusal, RequestGate
from app.sandbox.driver_runtime.config import (
    CDP_HOST,
    CDP_PORT,
    CONFIG_PATH,
    MAX_LIFETIME_SECONDS,
    MAX_REQUEST,
    SOCKET_PATH,
    STATUS_PATH,
    ConfigError,
    parse_config,
)
from app.sandbox.driver_runtime.screen import capture
from app.sandbox.environment import CredentialRejected

MAX_REPLY = 60_000  # below the backend's cap (65 536): a reply is made to fit, never cut mid-JSON
IO_TIMEOUT = 10.0
HANG_SECONDS = 30.0  # one action: above the engine's 15 s navigation and 8 s action limits


def fit_reply(observation: dict[str, Any], limit: int = MAX_REPLY) -> dict[str, Any]:
    """The observation, shrunk until its JSON fits ``limit`` bytes: drop the element list, then cut the text."""
    if "image" in observation:
        return observation  # a screenshot: already bounded (``screen.MAX_PNG``) and never cut
    obs = dict(observation)

    def size() -> int:
        return len(json.dumps({"ok": obs}, ensure_ascii=False).encode())

    if size() > limit:
        obs["refs"] = []
        obs["truncated"] = True
    while size() > limit and obs.get("text"):
        obs["text"] = obs["text"][: max(0, len(obs["text"]) // 2)]
    return (
        obs
        if size() <= limit
        else {
            "url": str(obs.get("url", ""))[:200],
            "title": "",
            "text": "",
            "refs": [],
            "blocked": [],
            "truncated": True,
        }
    )


def handle_request(driver: BrowserDriver, line: bytes) -> dict[str, Any]:
    """One request line to one reply. Total: every failure is a fixed code."""
    try:
        request = json.loads(line)
    except ValueError:
        return {"error": "request_invalid"}
    if not isinstance(request, dict):
        return {"error": "request_invalid"}
    if request == {"ping": True}:
        return {"ok": {"ready": True}}
    credential, action = request.get("credential"), request.get("action")
    if (
        set(request) != {"credential", "action"}
        or not isinstance(credential, str)
        or not isinstance(action, dict)
        or len(credential) > 4096
    ):
        return {"error": "request_invalid"}
    try:
        return {"ok": fit_reply(driver.handle(credential, action))}
    except (CredentialRejected, DriverRefusal) as refused:
        return {"error": refused.code}
    except Exception:  # a bug or an engine fault: fixed code, no text, no traceback
        return {"error": "driver_error"}


def _read_line(conn: socket.socket, limit: int) -> bytes | None:
    data = b""
    while b"\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            return None
    return data.split(b"\n", 1)[0]


def serve(
    listener: socket.socket,
    driver: BrowserDriver,
    stop: threading.Event,
    *,
    io_timeout: float = IO_TIMEOUT,
    hang_seconds: float = HANG_SECONDS,
    on_hang: Callable[[], None] | None = None,
) -> None:
    """Answer connections one at a time until ``stop`` is set. A slow or hostile client costs at most
    ``io_timeout`` seconds and can never wedge the loop. An ACTION that runs past ``hang_seconds`` (a
    page whose script never yields blocks Playwright with no timeout of its own) fires ``on_hang``; the
    production one ends the daemon, so a runaway page costs one environment, never an unbounded wait."""
    listener.settimeout(0.25)
    while not stop.is_set():
        try:
            conn, _ = listener.accept()
        except TimeoutError:
            continue
        except OSError:
            break
        with conn:
            conn.settimeout(io_timeout)
            try:
                line = _read_line(conn, MAX_REQUEST)
                watchdog = threading.Timer(hang_seconds, on_hang or _die)
                watchdog.daemon = True
                watchdog.start()
                try:
                    reply = (
                        {"error": "request_too_large"}
                        if line is None
                        else handle_request(driver, line)
                    )
                finally:
                    watchdog.cancel()
                conn.sendall(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            except OSError:
                continue  # the client went away or stalled


def _die() -> None:
    """A hung action: end the whole daemon at once (no cleanup that could itself hang)."""
    os._exit(9)


def make_listener(path: str = SOCKET_PATH) -> socket.socket:
    """A Unix socket only this user can open (mode 0600, in a 0700 directory ``start`` created)."""
    if os.path.exists(path):
        os.unlink(path)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined,unused-ignore]
    old = os.umask(0o177)
    try:
        listener.bind(path)
    finally:
        os.umask(old)
    listener.listen(4)
    return listener


def _status(text: str, path: str = STATUS_PATH) -> None:
    try:
        Path(path).write_text(text)  # a fixed word, never a message
    except OSError:
        return


def main(
    *,
    config_path: str = CONFIG_PATH,
    listener_factory: Any = make_listener,
    engine_factory: Any = None,
    status_path: str = STATUS_PATH,
    stop: threading.Event | None = None,
    install_signals: bool = True,
    lifetime: float = MAX_LIFETIME_SECONDS,
) -> int:
    """Load the config (then delete it), attach to the browser, serve until told to stop."""
    try:
        raw = Path(config_path).read_text()
        config = parse_config(raw)
    except (OSError, ConfigError):
        _status("config_invalid", status_path)
        return 2
    finally:
        try:
            # Best effort: this process is nexoro-driver and /etc/nexoro belongs to root, so unlinking usually
            # fails (seen live). ``start`` (root) removes the file once this daemon is ready; see start._scrub.
            os.unlink(config_path)
        except OSError:
            pass
    gate = RequestGate(config.policy)
    try:
        if engine_factory is None:
            from app.sandbox.driver_runtime.engine import PlaywrightEngine

            engine = PlaywrightEngine.connect(
                f"http://{CDP_HOST}:{CDP_PORT}", gate, desktop=config.desktop
            )
        else:
            engine = engine_factory(gate)
    except Exception:
        _status("browser_unavailable", status_path)
        return 3
    driver = BrowserDriver(
        key=config.key, handle=config.handle, tenant=config.tenant, agent=config.agent, task=config.task,
        attempt=config.attempt, policy=config.policy, engine=engine,
        screen=capture if config.desktop else None,
    )  # fmt: skip
    halt = stop if stop is not None else threading.Event()
    if install_signals:
        for name in ("SIGTERM", "SIGINT"):
            signum = getattr(signal, name, None)
            if signum is not None:
                signal.signal(signum, lambda *_: halt.set())
    backstop = threading.Timer(lifetime, halt.set)  # behind the provider's own timeout
    backstop.daemon = True
    backstop.start()
    try:
        listener = listener_factory()
    except OSError:
        driver.revoke()
        _status("socket_unavailable", status_path)
        return 4
    _status("ready", status_path)
    try:

        def hung() -> None:
            _status("hung", status_path)
            _die()

        serve(listener, driver, halt, on_hang=hung)
    finally:
        backstop.cancel()
        driver.revoke()  # accept nothing more, close the browser
        listener.close()
        _status("stopped", status_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
