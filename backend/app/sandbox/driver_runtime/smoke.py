# ruff: noqa: E501 - prose docstrings
"""Build-time smoke test of the browser the template ships (S5). It runs ONCE, as root, as the last step of
the template build: no network, no key, nothing of Nexoro's.

It starts the browser exactly as ``start`` does (same ``launcher.chromium_args``, same unprivileged user, its
own sandbox ON), serves two tiny pages from 127.0.0.1, attaches Playwright over CDP (the engine's own mode),
navigates, clicks a link, and goes back. The back step is the one that failed live (``navigation_timeout``)
when Chromium was launched without ``--disable-back-forward-cache``; checking it here turns that class of
defect into a failed BUILD instead of a failed (and billed) sandbox run.

It prints ``nexoro-smoke-ok`` on success. On failure it prints one fixed step name, the exception type and
message, and the bounded tail of the browser's log to stderr, and exits non-zero (the build log shows it).
Afterwards it removes everything the browser wrote, so the image carries no profile, cookie or cache."""

import http.server
import os
import shutil
import socketserver
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.sandbox.driver_runtime import engine, launcher, screen, start
from app.sandbox.driver_runtime.config import (
    BROWSER_USER,
    CDP_HOST,
    CDP_PORT,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
)

NAV_MS = 15_000
SETTLE_MS = 5_000
LOOPBACK = "127.0.0.1"
PAGES = {
    "/": b'<html><body><a href="/second">Next page</a></body></html>',
    "/second": b"<html><body>SECOND-PAGE</body></html>",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the http.server contract
        body = PAGES.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args: Any) -> None:
        return None


class _Server(socketserver.ThreadingTCPServer):
    """Threaded (Chromium opens idle speculative connections that must not block the real request) and quiet
    (a browser closing a connection is not an error worth a traceback in the build log)."""

    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        return None


def serve() -> tuple[socketserver.TCPServer, int]:
    server = _Server((LOOPBACK, 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, int(server.server_address[1])


def browser_checks(page: Any, base: str) -> None:
    """The navigation the real engine relies on. Each step raises with a fixed name on failure."""
    page.goto(base, wait_until="domcontentloaded", timeout=NAV_MS)
    page.get_by_text("Next page").click(timeout=SETTLE_MS)
    page.wait_for_load_state("domcontentloaded", timeout=SETTLE_MS)
    if "SECOND-PAGE" not in page.inner_text("body"):
        raise AssertionError("the click did not reach the second page")
    page.go_back(
        wait_until="domcontentloaded", timeout=NAV_MS
    )  # failed live without the bfcache flag
    if "Next page" not in page.inner_text("body"):
        raise AssertionError("back did not return to the first page")


def kiosk_checks(context: Any, base: str) -> None:
    """A desktop as the engine opens it: the page covers the screen, and a click at a point reaches the page."""
    page = context.new_page()
    engine.fill_screen(context, page)
    page.goto(base, wait_until="domcontentloaded", timeout=NAV_MS)
    if page.evaluate(engine.FILLS_JS) is not True:
        raise AssertionError("the page does not cover the screen")
    box = page.get_by_text("Next page").bounding_box(timeout=SETTLE_MS)
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_url("**/second", timeout=SETTLE_MS)


def wipe(home: Path, temp: Path = Path("/tmp")) -> None:  # noqa: S108 - Chromium's own temp folders in the image
    """Remove what the browser wrote (profile, cache, cookies, temp), keeping the home directory itself."""
    for root, pattern in (
        (home, "*"),
        (temp, ".org.chromium.*"),
        (temp, "playwright*"),
        (temp, ".X*"),
    ):
        for entry in root.glob(pattern) if root.exists() else ():
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
    shutil.rmtree(start.LOG_DIR, ignore_errors=True)


def main(
    *,
    spawn: Callable[[list[str], str, dict[str, str]], Any] = start._spawn,
    browser_ready: Callable[[], bool] = start.cdp_ready,
    find_browser: Callable[[], str | None] = launcher.find_chromium,
    sleep: Callable[[float], None] = time.sleep,
    playwright: Callable[[], Any] | None = None,
    home: Path = Path(f"/home/{BROWSER_USER}"),
    desktop: bool = False,
    screen_ready: Callable[[], bool] = start.display_ready,
    picture: Callable[[], dict[str, Any]] = screen.capture,
) -> int:
    step, browser, server, display = "find_browser", None, None, None
    try:
        binary = find_browser()
        if binary is None:
            raise FileNotFoundError("no Chromium under the browsers path")
        server, port = serve()
        Path(start.LOG_DIR).mkdir(mode=0o700, parents=True, exist_ok=True)
        env = {**start.browser_environment(desktop), "HOME": str(home)}
        if desktop:
            step = "display"
            display = spawn(launcher.display_args(), BROWSER_USER, env)
            if not start._wait(screen_ready, start.DISPLAY_WAIT, display, sleep):
                raise TimeoutError("the virtual screen did not come up")
        step = "start_browser"
        browser = spawn(
            launcher.chromium_args(
                binary, (LOOPBACK,), desktop
            ),  # the loopback pages are the one name it may resolve
            BROWSER_USER,
            env,
        )
        step = "browser_ready"
        if not start._wait(browser_ready, start.BROWSER_WAIT, browser, sleep):
            raise TimeoutError("the browser did not answer on its debugging port")
        step = "playwright"
        if playwright is None:
            from playwright.sync_api import sync_playwright

            playwright = sync_playwright
        with playwright() as p:
            attached = p.chromium.connect_over_cdp(f"http://{CDP_HOST}:{CDP_PORT}")
            context = attached.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            step = "navigate_click_back"
            browser_checks(page, f"http://{LOOPBACK}:{port}/")
            if desktop:
                step = "kiosk"
                kiosk_checks(attached.new_context(no_viewport=True), f"http://{LOOPBACK}:{port}/")
                step = "screenshot"
                shot = picture()
                if (shot["width"], shot["height"]) != (SCREEN_WIDTH, SCREEN_HEIGHT):
                    raise AssertionError("the screenshot does not have the size of the screen")
        print("nexoro-smoke-ok")  # noqa: T201
        return 0
    except Exception as error:
        print(
            f"nexoro-smoke-failed: step={step} {type(error).__name__}: {str(error)[:300]}",
            file=sys.stderr,
        )  # noqa: T201
        tail = start._tail(Path(start.LOG_DIR, "browser.log"))
        if tail:
            print(f"--- browser.log (last {start.TAIL} bytes) ---\n{tail}", file=sys.stderr)  # noqa: T201
        return 1
    finally:
        for process in (browser, display):
            if process is None:
                continue
            try:
                process.kill()
                if hasattr(process, "wait"):
                    process.wait(timeout=5)  # it must be gone before its files are removed
            except Exception:  # noqa: BLE001, S110 - best effort: the build step ends right after
                pass
        if server is not None:
            server.shutdown()
            server.server_close()
        wipe(home)


HANG_SECONDS = 250.0  # both runs are bounded (<= ~105 s each); this ends a hang anywhere else (the Playwright driver)


def _die() -> None:
    print(
        f"nexoro-smoke-failed: step=watchdog no result after {HANG_SECONDS:.0f}s", file=sys.stderr
    )  # noqa: T201
    os._exit(2)  # no cleanup that could itself hang; the build step fails and the log says why


if __name__ == "__main__":
    watchdog = threading.Timer(HANG_SECONDS, _die)
    watchdog.daemon = True
    watchdog.start()
    sys.exit(main() or main(desktop=True))
