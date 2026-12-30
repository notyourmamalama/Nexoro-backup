# ruff: noqa: E501, S104
"""The in-environment driver runtime (Stage 3 M2, S5): configuration, the daemon's request handling
and lifecycle, and the ``act`` client. The REAL ``BrowserDriver`` runs over the scripted engine, and the
daemon and client talk over a REAL loopback socket (the production socket is a Unix one; the framing,
limits and error mapping are identical). No browser, no network beyond loopback."""

import io
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.sandbox.browser_driver import BrowserDriver
from app.sandbox.driver_runtime import client, config, server
from app.sandbox.driver_runtime.config import ConfigError, parse_config
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import environment_key, issue
from tests.fake_browser import El, FakeBrowserEngine, Spec

MASTER = bytes(range(32))
HOME = "https://docs.example.com/"
POLICY = EgressPolicy(("docs.example.com", "www.example.org"))
SITE = {
    HOME: Spec(
        title="Docs",
        text="welcome",
        elements=[
            El("Next", target="https://docs.example.com/next"),
            El("Secret", role="textbox", input_type="password"),
        ],
    ),
    "https://docs.example.com/next": Spec(title="Next", text="second"),
    "https://docs.example.com/big": Spec(text="é" * 40_000),
}
SECRET_TEXT = "sk-live-VERY-SECRET-engine-detail"


def valid_config(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": environment_key(MASTER, "env-1").hex(), "handle": "env-1", "tenant": str(uuid4()),
        "agent": str(uuid4()), "task": str(uuid4()), "attempt": 1, "policy": POLICY.digest, "hosts": list(POLICY.hosts),
    }  # fmt: skip
    return {**base, **over}


class Rig:
    def __init__(self, engine: Any = None) -> None:
        self.cfg = valid_config()
        self.config = parse_config(json.dumps(self.cfg))
        self.engine = engine or FakeBrowserEngine(SITE)
        self.driver = BrowserDriver(
            key=self.config.key, handle=self.config.handle, tenant=self.config.tenant, agent=self.config.agent,
            task=self.config.task, attempt=self.config.attempt, policy=self.config.policy, engine=self.engine,
        )  # fmt: skip
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.address = self.listener.getsockname()
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=server.serve,
            args=(self.listener, self.driver, self.stop),
            kwargs={"io_timeout": 0.5},
            daemon=True,
        )
        self.thread.start()

    def credential(self, action: dict[str, Any], **over: Any) -> str:
        c = self.config
        args: dict[str, Any] = dict(
            tenant=c.tenant,
            agent=c.agent,
            task=c.task,
            attempt=c.attempt,
            env=c.handle,
            policy=c.policy.digest,
            now=time.time(),
        )
        return issue(c.key, action=action, **{**args, **over})

    def act(self, action: dict[str, Any], **over: Any) -> dict[str, Any]:
        payload = json.dumps(
            {"credential": self.credential(action, **over), "action": action}
        ).encode()
        return client.exchange(payload, self.address)

    def close(self) -> None:
        self.stop.set()
        self.thread.join(5)
        self.listener.close()


@pytest.fixture
def rig() -> Any:
    r = Rig()
    yield r
    r.close()


# ---------------------------------------------------------------------------- configuration


def test_a_valid_configuration_parses_and_never_prints_its_key() -> None:
    cfg = valid_config()
    parsed = parse_config(json.dumps(cfg))
    assert parsed.policy == POLICY and parsed.attempt == 1 and parsed.handle == "env-1"
    assert cfg["key"] not in repr(parsed)


@pytest.mark.parametrize(
    "over",
    [
        {"key": "zz"}, {"key": "ab" * 31}, {"key": "ab" * 33}, {"handle": ""}, {"handle": 5}, {"tenant": "not-a-uuid"},
        {"agent": None}, {"attempt": 0}, {"attempt": True}, {"attempt": "1"}, {"hosts": "docs.example.com"},
        {"hosts": ["Docs.Example.com"]},  # not canonical
        {"hosts": ["*.example.com"], "policy": EgressPolicy().digest}, {"hosts": ["docs.example.com"]},  # digest mismatch
        {"policy": ""}, {"policy": "0" * 64},
    ],
)  # fmt: skip
def test_a_malformed_configuration_is_refused_with_a_fixed_code(over: dict[str, Any]) -> None:
    with pytest.raises(ConfigError) as refused:
        parse_config(json.dumps(valid_config(**over)))
    assert refused.value.code == "config_invalid"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "[]",
        "null",
        json.dumps({**valid_config(), "extra": 1}),
        json.dumps({k: v for k, v in valid_config().items() if k != "key"}),
    ],
)
def test_a_configuration_with_the_wrong_shape_is_refused(raw: str) -> None:
    with pytest.raises(ConfigError):
        parse_config(raw)


# ---------------------------------------------------------------------------- the daemon over a real socket


def test_the_daemon_answers_ping_and_a_valid_action_with_a_bounded_observation(rig: Rig) -> None:
    assert client.exchange(b'{"ping": true}', rig.address) == {"ok": {"ready": True}}
    reply = rig.act({"tool": "browser.navigate", "url": HOME})
    assert (
        reply["ok"]["url"] == HOME
        and reply["ok"]["text"] == "welcome"
        and {r["name"] for r in reply["ok"]["refs"]} == {"Next", "Secret"}
    )


def test_invalid_expired_replayed_and_misbound_credentials_return_only_fixed_codes(
    rig: Rig,
) -> None:
    action = {"tool": "browser.snapshot"}
    good = rig.credential(action)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"now": time.time() - 100}, "credential_expired"),
        ({"tenant": uuid4()}, "credential_binding"),
        ({"agent": uuid4()}, "credential_binding"),
        ({"task": uuid4()}, "credential_binding"),
        ({"attempt": 2}, "credential_binding"),
        ({"env": "env-2"}, "credential_binding"),
        ({"policy": EgressPolicy(("evil.example.net",)).digest}, "credential_binding"),
    ]
    for over, code in cases:
        assert rig.act(action, **over) == {"error": code}
    forged = json.dumps({"credential": good[:-3] + "AAA", "action": action}).encode()
    assert client.exchange(forged, rig.address) == {"error": "credential_signature"}


def test_a_credential_is_single_use_across_connections(rig: Rig) -> None:
    rig.act({"tool": "browser.navigate", "url": HOME})
    action = {"tool": "browser.snapshot"}
    payload = json.dumps({"credential": rig.credential(action), "action": action}).encode()
    assert "ok" in client.exchange(payload, rig.address)
    assert client.exchange(payload, rig.address) == {"error": "credential_replayed"}


def test_the_daemon_enforces_the_driver_rules_end_to_end(rig: Rig) -> None:
    page = rig.act({"tool": "browser.navigate", "url": HOME})["ok"]
    refs = {r["name"]: r["ref"] for r in page["refs"]}
    assert rig.act({"tool": "browser.type", "ref": refs["Secret"], "text": "hunter2"}) == {
        "error": "password_field_refused"
    }
    assert rig.act({"tool": "browser.navigate", "url": "https://evil.example.net/"}) == {
        "error": "destination_not_allowed"
    }
    assert rig.act({"tool": "browser.navigate", "url": "http://docs.example.com/"}) == {
        "error": "url_scheme"
    }
    assert rig.act({"tool": "browser.navigate", "url": "https://127.0.0.1/"}) == {
        "error": "url_destination"
    }
    assert rig.act({"tool": "browser.evaluate", "script": "1"}) == {"error": "action_refused"}
    assert rig.act({"tool": "browser.click", "ref": "e99"}) == {"error": "unknown_reference"}


@pytest.mark.parametrize(
    "raw",
    [
        b"not json\n",
        b"[]\n",
        b'"x"\n',
        b"{}\n",
        b'{"credential": 5, "action": {}}\n',
        b'{"credential": "c"}\n',
        b'{"credential": "c", "action": {}, "extra": 1}\n',
        b'{"ping": false}\n',
    ],
)
def test_malformed_requests_get_a_fixed_code_and_never_reach_the_driver(
    raw: bytes, rig: Rig
) -> None:
    assert client.exchange(raw, rig.address) == {"error": "request_invalid"}
    assert rig.engine.sent == []


def test_an_oversized_request_is_refused_by_the_client_and_by_the_daemon(rig: Rig) -> None:
    assert client.exchange(b"x" * (config.MAX_REQUEST + 1), rig.address) == {
        "error": "request_too_large"
    }
    with socket.create_connection(rig.address, timeout=5) as raw:  # a client that skips our framing
        raw.sendall(
            b"y" * (config.MAX_REQUEST + 1)
        )  # exactly one byte over, so nothing is left unread
        reply = b""
        while b"\n" not in reply:
            chunk = raw.recv(4096)
            if not chunk:
                break
            reply += chunk
    assert json.loads(reply) == {"error": "request_too_large"}


def test_a_stalled_client_cannot_wedge_the_daemon(rig: Rig) -> None:
    stalled = socket.create_connection(rig.address, timeout=5)  # connects and says nothing
    try:
        started = time.monotonic()
        assert client.exchange(b'{"ping": true}', rig.address) == {"ok": {"ready": True}}
        assert time.monotonic() - started < 3  # served after the stalled one timed out (0.5 s here)
    finally:
        stalled.close()


class Exploding(FakeBrowserEngine):
    def navigate(self, url: str, gate: Any) -> Any:
        raise RuntimeError(SECRET_TEXT)


def test_an_engine_fault_becomes_driver_error_with_no_text_anywhere(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    r = Rig(Exploding(SITE))
    try:
        reply = r.act({"tool": "browser.navigate", "url": HOME})
    finally:
        r.close()
    assert reply == {"error": "driver_error"}
    out = capsys.readouterr()
    assert (
        SECRET_TEXT not in json.dumps(reply) + out.out + out.err + caplog.text
        and r.cfg["key"] not in caplog.text + out.out + out.err
    )


def test_a_huge_observation_is_made_to_fit_and_stays_valid_json(rig: Rig) -> None:
    reply = rig.act({"tool": "browser.navigate", "url": "https://docs.example.com/big"})
    encoded = json.dumps(reply, ensure_ascii=False).encode()
    assert "ok" in reply and len(encoded) <= server.MAX_REPLY and reply["ok"]["truncated"] is True


def test_fit_reply_drops_the_refs_then_halves_the_text() -> None:
    obs = {
        "url": HOME,
        "title": "t",
        "text": "x" * 70_000,
        "refs": [{"ref": "e1", "role": "link", "name": "n"}] * 100,
        "blocked": [],
        "truncated": False,
    }
    fitted = server.fit_reply(obs)
    assert (
        len(json.dumps({"ok": fitted}, ensure_ascii=False).encode()) <= server.MAX_REPLY
        and fitted["truncated"] is True
        and fitted["refs"] == []
    )
    small = {"url": HOME, "title": "t", "text": "x", "refs": [], "blocked": [], "truncated": False}
    assert server.fit_reply(small) == small


def test_a_revoked_driver_accepts_nothing_even_with_a_valid_credential(rig: Rig) -> None:
    rig.driver.revoke()
    assert rig.engine.closed
    assert rig.act({"tool": "browser.snapshot"}) == {"error": "environment_revoked"}


# ---------------------------------------------------------------------------- the client


def test_the_client_prints_exactly_one_json_line_and_maps_the_exit_status(rig: Rig) -> None:
    action = {"tool": "browser.navigate", "url": HOME}
    out = io.StringIO()
    stdin = io.BytesIO(
        json.dumps({"credential": rig.credential(action), "action": action}).encode()
    )
    assert client.main(stdin, out, rig.address) == 0
    assert out.getvalue().count("\n") == 1 and json.loads(out.getvalue())["ok"]["url"] == HOME
    bad = io.StringIO()
    assert client.main(io.BytesIO(b"junk"), bad, rig.address) == 1 and json.loads(
        bad.getvalue()
    ) == {"error": "request_invalid"}


def test_the_client_reports_an_absent_or_silent_daemon_with_fixed_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    address = free.getsockname()
    free.close()  # nothing listens there now
    assert client.exchange(b"{}", address) == {"error": "driver_unavailable"}
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    monkeypatch.setattr(client, "REPLY_TIMEOUT", 0.3)
    try:
        assert client.exchange(b"{}", silent.getsockname()) == {"error": "driver_timeout"}
    finally:
        silent.close()


def test_the_client_rejects_an_oversized_or_invalid_reply() -> None:
    def serve_once(reply: bytes) -> tuple[str, int]:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)

        def run() -> None:
            conn, _ = listener.accept()
            with conn:
                conn.recv(100)
                conn.sendall(reply)
            listener.close()

        threading.Thread(target=run, daemon=True).start()
        return listener.getsockname()  # type: ignore[no-any-return]

    assert client.exchange(b"{}", serve_once(b"x" * (client.MAX_REPLY + 1))) == {
        "error": "reply_too_large"
    }
    assert client.exchange(b"{}", serve_once(b"not json\n")) == {"error": "reply_invalid"}
    assert client.exchange(b"{}", serve_once(b"[1]\n")) == {"error": "reply_invalid"}


# ---------------------------------------------------------------------------- daemon startup and shutdown


def run_main(tmp_path: Path, raw: str | None, **kw: Any) -> tuple[int, Path, Path]:
    cfg, status = tmp_path / "env.json", tmp_path / "status"
    if raw is not None:
        cfg.write_text(raw)
    code = server.main(
        config_path=str(cfg), status_path=str(status), install_signals=False, lifetime=60, **kw
    )
    return code, cfg, status


def tcp_listener() -> socket.socket:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    return s


def test_a_bad_configuration_stops_the_daemon_and_the_key_file_is_still_deleted(
    tmp_path: Path,
) -> None:
    code, cfg, status = run_main(
        tmp_path,
        json.dumps(valid_config(key="zz")),
        listener_factory=tcp_listener,
        engine_factory=lambda gate: FakeBrowserEngine(SITE),
    )
    assert code == 2 and status.read_text() == "config_invalid" and not cfg.exists()
    code, _, status = run_main(tmp_path / "nowhere", None)
    assert code == 2


def test_a_browser_that_cannot_be_reached_stops_the_daemon_with_a_fixed_status(
    tmp_path: Path,
) -> None:
    def broken(gate: Any) -> Any:
        raise RuntimeError(SECRET_TEXT)

    code, cfg, status = run_main(
        tmp_path, json.dumps(valid_config()), listener_factory=tcp_listener, engine_factory=broken
    )
    assert code == 3 and status.read_text() == "browser_unavailable" and not cfg.exists()
    assert SECRET_TEXT not in status.read_text()


def test_a_socket_that_cannot_be_bound_revokes_the_driver_and_stops(tmp_path: Path) -> None:
    engine = FakeBrowserEngine(SITE)

    def refuse() -> socket.socket:
        raise OSError("in use")

    code, _, status = run_main(
        tmp_path,
        json.dumps(valid_config()),
        listener_factory=refuse,
        engine_factory=lambda gate: engine,
    )
    assert code == 4 and status.read_text() == "socket_unavailable" and engine.closed


def test_the_daemon_loads_deletes_its_key_serves_and_shuts_down_cleanly(tmp_path: Path) -> None:
    engine = FakeBrowserEngine(SITE)
    listener = tcp_listener()
    stop = threading.Event()
    cfg, status = tmp_path / "env.json", tmp_path / "status"
    cfg.write_text(json.dumps(valid_config()))
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(
            server.main(
                config_path=str(cfg),
                status_path=str(status),
                listener_factory=lambda: listener,
                engine_factory=lambda gate: engine,
                stop=stop,
                install_signals=False,
                lifetime=60,
            )
        ),
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (status.exists() and status.read_text() == "ready"):
        time.sleep(0.02)
    assert status.read_text() == "ready" and not cfg.exists()  # the key lives only in memory now
    assert client.exchange(b'{"ping": true}', listener.getsockname()) == {"ok": {"ready": True}}
    stop.set()
    thread.join(5)
    assert result == [0] and status.read_text() == "stopped" and engine.closed


def test_a_daemon_that_cannot_delete_the_key_file_still_serves_because_start_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen live: nexoro-driver cannot unlink a file in the root-owned /etc/nexoro. That must not stop the
    daemon (``start``, running as root, removes the file after readiness; see test_driver_start)."""
    real_unlink = os.unlink

    def refuse(path: Any, *a: Any, **k: Any) -> None:
        if str(path).endswith("env.json"):
            raise PermissionError(13, "Permission denied")
        real_unlink(path, *a, **k)

    monkeypatch.setattr(os, "unlink", refuse)
    engine = FakeBrowserEngine(SITE)
    listener = tcp_listener()
    stop = threading.Event()
    cfg, status = tmp_path / "env.json", tmp_path / "status"
    cfg.write_text(json.dumps(valid_config()))
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(
            server.main(
                config_path=str(cfg), status_path=str(status), listener_factory=lambda: listener,
                engine_factory=lambda gate: engine, stop=stop, install_signals=False, lifetime=60,
            )
        ),
        daemon=True,
    )  # fmt: skip
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (status.exists() and status.read_text() == "ready"):
        time.sleep(0.02)
    assert status.read_text() == "ready" and cfg.exists()  # it could not delete it, and carried on
    assert client.exchange(b'{"ping": true}', listener.getsockname()) == {"ok": {"ready": True}}
    stop.set()
    thread.join(5)
    assert result == [0]


def test_the_lifetime_backstop_ends_the_daemon_on_its_own(tmp_path: Path) -> None:
    engine = FakeBrowserEngine(SITE)
    cfg, status = tmp_path / "env.json", tmp_path / "status"
    cfg.write_text(json.dumps(valid_config()))
    started = time.monotonic()
    code = server.main(
        config_path=str(cfg),
        status_path=str(status),
        listener_factory=tcp_listener,
        engine_factory=lambda gate: engine,
        install_signals=False,
        lifetime=0.4,
    )
    assert (
        code == 0
        and time.monotonic() - started < 5
        and status.read_text() == "stopped"
        and engine.closed
    )


# ---------------------------------------------------------------------------- the hang watchdog


class Blocking(FakeBrowserEngine):
    """An engine that never returns until released: a runaway page that Playwright cannot time out."""

    def __init__(self) -> None:
        super().__init__(SITE)
        self.release = threading.Event()

    def navigate(self, url: str, gate: Any) -> Any:
        self.release.wait(10)
        return super().navigate(url, gate)


def serve_with(engine: Any, hang: float, hung: threading.Event) -> Any:
    r = Rig(engine)
    r.close()  # discard the default loop; run our own with a short watchdog
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    stop = threading.Event()
    threading.Thread(
        target=server.serve,
        args=(listener, r.driver, stop),
        kwargs={"io_timeout": 2, "hang_seconds": hang, "on_hang": hung.set},
        daemon=True,
    ).start()
    return r, listener, stop


def test_an_action_that_never_returns_fires_the_watchdog_but_fast_ones_never_do() -> None:
    hung, engine = threading.Event(), Blocking()
    r, listener, stop = serve_with(engine, 0.4, hung)
    try:
        r.address = listener.getsockname()
        engine.release.set()
        assert "ok" in r.act({"tool": "browser.navigate", "url": HOME})  # a normal action
        time.sleep(0.6)
        assert not hung.is_set()  # the timer was cancelled when the action finished
        engine.release.clear()
        started = threading.Thread(
            target=lambda: r.act(
                {"tool": "browser.navigate", "url": "https://docs.example.com/next"}
            ),
            daemon=True,
        )
        started.start()
        assert hung.wait(3)  # the blocked action tripped it
    finally:
        engine.release.set()
        stop.set()
        listener.close()


def test_the_production_hang_handler_ends_the_process_without_cleanup() -> None:
    import inspect

    source = inspect.getsource(server._die)
    assert "os._exit(9)" in source  # no cleanup that could itself hang
    assert server.HANG_SECONDS > 15 + 8  # above the engine's navigation and action limits


def test_a_screenshot_is_served_whole_and_only_where_there_is_a_screen() -> None:
    big = {"width": 1024, "height": 768, "image": "x" * 700_000}
    rig = Rig()
    assert not rig.config.desktop
    assert parse_config(json.dumps({**rig.cfg, "desktop": True})).desktop
    for wrong in ("yes", 1, None):
        with pytest.raises(ConfigError):
            parse_config(json.dumps({**rig.cfg, "desktop": wrong}))
    shot = {"frame": 1, **big}
    assert server.fit_reply(shot) == shot
