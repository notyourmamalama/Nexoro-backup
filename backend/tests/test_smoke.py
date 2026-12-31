# ruff: noqa: E501
"""The build-time browser smoke test (offline): its sequencing, its failure reports and its cleanup. The real
browser behaviour is checked separately against a real Chromium (see the local reproduction in the report)."""

import urllib.request
from pathlib import Path
from typing import Any

import pytest

from app.sandbox.driver_runtime import config, launcher, smoke, start


class FakePage:
    def __init__(self, *, back_works: bool = True, click_works: bool = True) -> None:
        self.steps: list[str] = []
        self.back_works, self.click_works = back_works, click_works
        self.body = "Next page"
        self.follows_policy = True

    def close(self) -> None:
        self.steps.append("close")

    def goto(self, url: str, **kw: Any) -> None:
        if url.startswith("file:") and self.follows_policy:
            raise RuntimeError(f"Page.goto: net::ERR_BLOCKED_BY_ADMINISTRATOR at {url}")
        self.steps.append(f"goto {url} {kw['wait_until']}")

    def get_by_text(self, text: str) -> "FakePage":
        return self

    def click(self, **kw: Any) -> None:
        self.steps.append("click")
        if self.click_works:
            self.body = "SECOND-PAGE"

    def wait_for_load_state(self, state: str, **kw: Any) -> None:
        self.steps.append(f"wait {state}")

    def inner_text(self, selector: str) -> str:
        return self.body

    def go_back(self, **kw: Any) -> None:
        self.steps.append(f"back {kw['wait_until']} {kw['timeout']}")
        if not self.back_works:
            raise TimeoutError("Timeout 15000ms exceeded.")
        self.body = "Next page"


class FakePlaywright:
    def __init__(self, page: FakePage) -> None:
        context = type("Ctx", (), {"pages": [page], "new_page": lambda self: page})()
        opened = {"contexts": [context], "new_context": lambda self, **kw: context}
        browser = type("Br", (), opened)()
        chromium = type(
            "Chromium",
            (),
            {"connect_over_cdp": lambda self, url: self.urls.append(url) or browser, "urls": []},
        )()
        self.chromium = chromium

    def __enter__(self) -> "FakePlaywright":
        return self

    def __exit__(self, *a: Any) -> None:
        return None


class Proc:
    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    def poll(self) -> int | None:
        return None


class Rig:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, page: FakePage) -> None:
        self.tmp, self.page, self.proc = tmp, page, Proc()
        self.spawned: list[tuple[list[str], str, dict[str, str]]] = []
        self.browser_ok = True
        self.binary: str | None = "/opt/chrome"
        self.home = tmp / "home"
        self.home.mkdir()
        (self.home / "profile").mkdir()
        (self.home / "profile" / "Cookies").write_text("cookie")
        monkeypatch.setattr(start, "LOG_DIR", str(tmp / "logs"))
        monkeypatch.setattr(launcher, "POLICY_DIRS", (str(tmp / "policy"),))
        monkeypatch.setattr(start, "BROWSER_WAIT", 0.05)
        monkeypatch.setattr(smoke, "wipe", lambda home, temp=tmp: wipe_real(home, tmp))
        self.fake = FakePlaywright(page)

    def spawn(self, args: list[str], user: str, env: dict[str, str]) -> Proc:
        self.spawned.append((args, user, env))
        return self.proc

    def run(self) -> int:
        return smoke.main(
            spawn=self.spawn, browser_ready=lambda: self.browser_ok, find_browser=lambda: self.binary,
            sleep=lambda s: None, playwright=lambda: self.fake, home=self.home,
        )  # fmt: skip


def wipe_real(home: Path, temp: Path) -> None:
    import shutil

    for entry in home.glob("*"):
        shutil.rmtree(entry, ignore_errors=True) if entry.is_dir() else entry.unlink()
    shutil.rmtree(start.LOG_DIR, ignore_errors=True)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch, FakePage())


def test_the_smoke_test_starts_the_browser_as_start_does_and_walks_navigate_click_back(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rig.run() == 0
    args, user, env = rig.spawned[0]
    assert user == config.BROWSER_USER and set(env) == {"HOME", "PATH"}
    assert args == launcher.chromium_args(
        "/opt/chrome", (smoke.LOOPBACK,)
    )  # the runtime's own arguments
    assert "--disable-back-forward-cache" in args and not any("no-sandbox" in a for a in args)
    assert rig.fake.chromium.urls == [f"http://{config.CDP_HOST}:{config.CDP_PORT}"]
    assert [s.split()[0] for s in rig.page.steps] == ["goto", "click", "wait", "back", "close"]
    assert (rig.tmp / "policy" / "nexoro.json").exists()  # there before the browser starts
    assert (
        rig.page.steps[-2] == f"back domcontentloaded {smoke.NAV_MS}"
    )  # the exact call that failed live
    assert capsys.readouterr().out.strip() == "nexoro-smoke-ok"
    assert (
        rig.proc.killed and not (rig.home / "profile").exists()
    )  # nothing the browser wrote survives


def test_a_back_navigation_that_times_out_fails_the_build_and_names_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    r = Rig(tmp_path, monkeypatch, FakePage(back_works=False))
    assert r.run() == 1
    err = capsys.readouterr().err
    assert "nexoro-smoke-failed: step=navigate_click_back TimeoutError" in err
    assert r.proc.killed and not (r.home / "profile").exists()  # cleanup runs on failure too


def test_a_click_that_does_not_navigate_is_a_failure(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.page.click_works = False
    assert rig.run() == 1
    assert "the click did not reach the second page" in capsys.readouterr().err


def test_a_browser_that_ignores_our_policy_fails_the_build(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.page.follows_policy = False
    assert rig.run() == 1
    assert "step=policy AssertionError: the browser does not follow" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("setup", "step"), [("no_browser", "find_browser"), ("not_ready", "browser_ready")]
)
def test_a_missing_or_unresponsive_browser_fails_with_its_step_and_the_log_tail(
    rig: Rig, capsys: pytest.CaptureFixture[str], setup: str, step: str
) -> None:
    if setup == "no_browser":
        rig.binary = None
    else:
        rig.browser_ok = False
        Path(start.LOG_DIR).mkdir(parents=True, exist_ok=True)
        Path(start.LOG_DIR, "browser.log").write_text("chrome: exec format error")
    assert rig.run() == 1
    err = capsys.readouterr().err
    assert f"step={step}" in err
    if setup == "not_ready":
        assert "chrome: exec format error" in err  # the useful startup error is preserved


def test_the_smoke_test_serves_two_local_pages_and_nothing_else() -> None:
    server, port = smoke.serve()
    try:
        assert b"Next page" in urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read()  # noqa: S310
        assert (
            b"SECOND-PAGE"
            in urllib.request.urlopen(f"http://127.0.0.1:{port}/second", timeout=5).read()
        )  # noqa: S310
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/etc/passwd", timeout=5)  # noqa: S310
        assert server.server_address[0] == "127.0.0.1"  # loopback only
    finally:
        server.shutdown()
        server.server_close()


def test_wipe_removes_the_browsers_files_but_keeps_the_home_directory(tmp_path: Path) -> None:
    home, temp = tmp_path / "home", tmp_path / "tmp"
    (home / "profile").mkdir(parents=True)
    (home / ".cache").mkdir()
    (home / "profile" / "Cookies").write_text("x")
    (temp / ".org.chromium.abc").mkdir(parents=True)
    (temp / "keep.txt").write_text("not ours")
    smoke.wipe(home, temp)
    assert home.is_dir() and list(home.iterdir()) == []
    assert not (temp / ".org.chromium.abc").exists() and (temp / "keep.txt").exists()


def test_the_build_also_checks_the_browser_in_a_window_and_its_picture(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    kiosks: list[str] = []
    monkeypatch.setattr(smoke, "kiosk_checks", lambda context, base: kiosks.append(base))
    size = {"width": config.SCREEN_WIDTH, "height": config.SCREEN_HEIGHT}

    def run(shot: dict[str, int]) -> int:
        return smoke.main(
            spawn=rig.spawn, browser_ready=lambda: True, find_browser=lambda: rig.binary,
            sleep=lambda s: None, playwright=lambda: rig.fake, home=rig.home,
            desktop=True, screen_ready=lambda: True, picture=lambda: shot,
        )  # fmt: skip

    assert run(size) == 0 and len(kiosks) == 1
    assert [args[0] for args, _, _ in rig.spawned] == ["/usr/bin/Xvfb", "/opt/chrome"]
    assert rig.spawned[1][2]["DISPLAY"] == config.DISPLAY
    assert run({"width": 1, "height": 1}) == 1


def kiosk(monkeypatch: pytest.MonkeyPatch, **over: Any) -> list[Any]:
    """Runs the desktop check with a screen that is right unless ``over`` says otherwise."""
    did: list[Any] = []

    class Kiosk(FakePage):
        mouse = type(
            "M",
            (),
            {
                "click": lambda self, x, y: did.append((x, y)),
                "wheel": lambda self, x, y: did.append(("wheel", y)),
            },
        )()
        keyboard = type(
            "K",
            (),
            {
                "insert_text": lambda self, text: did.append(text),
                "press": lambda self, key: did.append(key),
            },
        )()

        def evaluate(self, script: str) -> Any:
            if script == smoke.KEYS_JS:
                return over.get("keys", ["a", "BUTTON"])
            return bool(over.get("fills", True))

        def wait_for_function(self, script: str, **kw: Any) -> None:
            if not over.get("scrolls", True):
                raise TimeoutError("scroll")

        def focus(self, selector: str) -> None:
            did.append(selector)

        def bounding_box(self, **kw: Any) -> dict[str, float]:
            return {"x": 8, "y": 8, "width": 60, "height": 20}

        def wait_for_url(self, url: str, **kw: Any) -> None:
            did.append(url)

    class Reader:
        def __init__(self, *args: Any) -> None:
            assert args[-1].request("GET", "http://127.0.0.1:1/second")
            assert not args[-1].request("GET", "https://example.org/")

        def press(self, key: str, gate: Any) -> None:
            did.append(key)

        def snapshot(self) -> None:
            if not over.get("reads", True):
                raise RuntimeError("observation_failed")
            did.append("read")

    monkeypatch.setattr(smoke.engine, "PlaywrightEngine", Reader)
    monkeypatch.setattr(smoke.engine, "desktop_page", lambda context: Kiosk())
    smoke.kiosk_checks(
        None, "http://127.0.0.1:1/", sleep=lambda s: None,
        colour=over.get("colour", lambda x, y: smoke.POINTS[(x, y)]),
        picture=over.get("picture", lambda: {"image": "same"}),
    )  # fmt: skip
    return did


def test_the_kiosk_check_proves_alignment_a_still_picture_and_a_click_at_a_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert kiosk(monkeypatch) == [
        "input", (38, 18), "**/second",
        "input", "ab", "Backspace", "Tab", ("wheel", 400), "Enter", "read", "**/second?",
    ]  # fmt: skip
    notice = iter(["a", "b", *["same"] * 6])  # something that fades first is waited for
    assert kiosk(monkeypatch, picture=lambda: {"image": next(notice)})


def test_the_kiosk_check_fails_on_a_shifted_page_a_blinking_cursor_or_a_page_that_is_too_small(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def shifted(x: int, y: int) -> bytes:  # by one pixel to the right
        return smoke.BLUE if 601 <= x <= 610 and 300 <= y <= 309 else smoke.RED

    with pytest.raises(AssertionError, match=r"do not line up.*\(600, 300\)"):
        kiosk(monkeypatch, colour=shifted)
    blink = iter(range(100))
    with pytest.raises(AssertionError, match="same picture"):
        kiosk(monkeypatch, picture=lambda: {"image": str(next(blink) // 2 % 2)})
    with pytest.raises(AssertionError, match="cover the screen"):
        kiosk(monkeypatch, fills=False)


def test_the_kiosk_check_fails_when_a_key_or_the_scroll_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(AssertionError, match="keys did not arrive"):
        kiosk(monkeypatch, keys=["ab", "INPUT"])
    with pytest.raises(TimeoutError, match="scroll"):
        kiosk(monkeypatch, scrolls=False)
    with pytest.raises(RuntimeError, match="observation_failed"):
        kiosk(monkeypatch, reads=False)


def test_one_point_of_the_screen_is_read_from_a_one_pixel_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import zlib

    data = zlib.compress(b"\x00" + smoke.BLUE)
    png = b"\x89PNG....IHDR...." + len(data).to_bytes(4, "big") + b"IDAT" + data + b"crc-IEND"
    seen: list[Any] = []

    def run(args: Any, **kw: Any) -> Any:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=png)

    monkeypatch.setattr(subprocess, "run", run)
    assert smoke.pixel(600, 300) == smoke.BLUE
    assert seen[0][0] == "/usr/bin/maim" and seen[0][-1] == "--geometry=1x1+600+300"
