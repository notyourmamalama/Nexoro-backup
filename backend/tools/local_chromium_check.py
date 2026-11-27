# ruff: noqa: E501 - prose docstrings and long literals in a developer tool
"""Exercise the REAL ``PlaywrightEngine`` (route gate, download refusal, navigation classification, history)
against a real local Chromium-based browser, over CDP, with the launcher's own arguments. No E2B, no network:
a loopback HTTP server stands in for the site.

    <python with playwright + pydantic> backend/tools/local_chromium_check.py [path-to-chrome-or-edge]

It is NOT a unit test (the project environment has no Playwright); it is the local counterpart of the live
checks. One difference from production, by necessity: the URL policy used here accepts ``http://`` for ONE
loopback-mapped name (production policy is HTTPS-only); every other rule - the context-wide route, the
download refusal, the failure classification - is the production code. It proves behaviour of the code
against a real browser, NOT of E2B's firewall or microVM. Exit status 0 only if every check passed."""

import http.server
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.sandbox.browser_driver import DriverRefusal, NavigationBlocked, RequestGate  # noqa: E402
from app.sandbox.driver_runtime import launcher, start  # noqa: E402
from app.sandbox.driver_runtime.engine import PlaywrightEngine  # noqa: E402
from app.sandbox.egress import EgressPolicy, UrlRejected  # noqa: E402

ALLOWED, BLOCKED = "allowed.test", "blocked.test"
DEFAULT_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/usr/bin/chromium",
    "/usr/bin/google-chrome",
)


class LoopbackPolicy(EgressPolicy):
    """Production rules, except: ``http`` to the one allowed name and its port (a local stand-in for HTTPS)."""

    port: int = 0

    def check_url(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname != ALLOWED or parts.port != self.port:
            raise UrlRejected("destination_not_allowed")
        return url


def make_server(port_holder: dict[str, int]) -> socketserver.TCPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            port = port_holder["port"]
            path = self.path
            if path == "/":
                body = (
                    f'<html><body><a href="/second">Next page</a> <a href="http://{BLOCKED}:{port}/">Outside link</a>'
                    "</body></html>"
                ).encode()
                self.reply(200, "text/html", body)
            elif path == "/second":
                self.reply(200, "text/html", b"<html><body>SECOND-PAGE</body></html>")
            elif path == "/redirect-in":
                self.redirect("/second")
            elif path == "/redirect-out":
                self.redirect(f"http://{BLOCKED}:{port}/")
            elif path == "/file.zip":
                self.reply(
                    200,
                    "application/zip",
                    b"PK\x03\x04not-really-a-zip",
                    {"Content-Disposition": 'attachment; filename="file.zip"'},
                )
            elif path == "/slow":
                time.sleep(20)
                self.reply(200, "text/html", b"late")
            else:
                self.reply(404, "text/plain", b"nope")

        def reply(
            self, status: int, kind: str, body: bytes, extra: dict[str, str] | None = None
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def redirect(self, location: str) -> None:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            return None

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            return None

    return Server(("127.0.0.1", 0), Handler)


def browser_args(binary: str, profile: Path, *, blocked_resolves: bool) -> list[str]:
    """The launcher's own arguments, with only the profile path and the resolver rule adapted to this host."""
    rules = (
        [f"MAP {ALLOWED} 127.0.0.1"]
        + ([f"MAP {BLOCKED} 127.0.0.1"] if blocked_resolves else [])
        + ["MAP * ~NOTFOUND"]
    )
    args = launcher.chromium_args(binary, ())
    swapped = []
    for arg in args:
        if arg.startswith("--user-data-dir="):
            arg = f"--user-data-dir={profile}"
        elif arg.startswith("--host-resolver-rules="):
            arg = "--host-resolver-rules=" + ", ".join(rules)
        swapped.append(arg)
    return swapped


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[bool, str, str]] = []

    def check(self, ok: bool, name: str, detail: str = "") -> None:
        self.rows.append((ok, name, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}".rstrip())  # noqa: T201


def refusal(call: Any) -> str:
    try:
        call()
    except (NavigationBlocked, DriverRefusal) as refused:
        return refused.code
    return "no_refusal"


def run_mode(
    binary: str, server_port: int, policy: LoopbackPolicy, report: Report, *, blocked_resolves: bool
) -> None:
    mode = (
        "blocked host RESOLVES (the route gate must stop it)"
        if blocked_resolves
        else "blocked host does NOT resolve (as in production)"
    )
    print(f"--- {mode}")  # noqa: T201
    work = Path(tempfile.mkdtemp())
    browser = subprocess.Popen(  # noqa: S603
        browser_args(binary, work / "profile", blocked_resolves=blocked_resolves),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    engine: PlaywrightEngine | None = None
    try:
        for _ in range(60):
            if start.cdp_ready():
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("the browser did not answer on its debugging port")
        gate = RequestGate(policy)
        engine = PlaywrightEngine.connect("http://127.0.0.1:9222", gate)
        home = f"http://{ALLOWED}:{server_port}/"

        def fresh() -> RequestGate:
            return RequestGate(policy)  # one gate per action, as the driver does

        page = engine.navigate(home, fresh())
        report.check(
            "Next page" in page.text and bool(page.elements), "navigate the allowed page", page.url
        )
        by_name = {e.name: e.ref for e in page.elements}

        second = engine.click(by_name["Next page"], fresh())
        report.check("SECOND-PAGE" in second.text, "click an allowed link")
        back = engine.back(fresh())
        report.check(
            "Next page" in back.text,
            "back returns (bfcache flag in the launcher arguments)",
            back.url,
        )

        inside = engine.navigate(home + "redirect-in", fresh())
        report.check(
            inside.url.endswith("/second"),
            "a redirect inside the allowed site is followed",
            inside.url,
        )

        engine.navigate(home, fresh())
        out_gate = fresh()
        code = refusal(lambda: engine.navigate(home + "redirect-out", out_gate))
        report.check(
            code == "destination_not_allowed",
            "a redirect to another domain is refused (destination_not_allowed)",
            f"code={code} blocked={out_gate.report()}",
        )

        page = engine.navigate(home, fresh())
        outside = {e.name: e.ref for e in page.elements}["Outside link"]
        click_gate = fresh()
        try:
            clicked = engine.click(outside, click_gate)
            where = clicked.url
            raised = "none"
        except (NavigationBlocked, DriverRefusal) as refused:
            where, raised = home, refused.code
        listed = any(b["host"] == BLOCKED for b in click_gate.report())
        report.check(
            where.startswith(home) and (listed or raised == "destination_not_allowed"),
            "a click on a link to a disallowed host leaves the page and is reported",
            f"url={where} raised={raised} blocked={click_gate.report()}",
        )

        engine.navigate(home, fresh())
        direct_gate = fresh()
        code = refusal(lambda: engine.navigate(f"http://{BLOCKED}:{server_port}/", direct_gate))
        report.check(
            code == "destination_not_allowed",
            "navigating straight to a disallowed host is refused",
            f"code={code}",
        )

        engine.navigate(home, fresh())
        dl_gate = fresh()
        try:
            after = engine.navigate(home + "file.zip", dl_gate)
            outcome, stayed = "returned", after.url == home
        except (NavigationBlocked, DriverRefusal) as refused:
            outcome, stayed = refused.code, False
        reasons = [b["reason"] for b in dl_gate.report()]
        report.check(
            outcome == "returned" and stayed and "download_refused" in reasons,
            "a download is refused, reported, and the page is unchanged",
            f"outcome={outcome} page_unchanged={stayed} blocked={dl_gate.report()}",
        )
        report.check(not list(work.rglob("file.zip")), "no downloaded file exists on disk")

        engine.navigate(home, fresh())
        code = refusal(lambda: engine.navigate(home + "slow", fresh()))
        report.check(
            code == "navigation_timeout",
            "a navigation that never completes becomes navigation_timeout",
            f"code={code}",
        )
    finally:
        if engine is not None:
            engine.close()
        browser.kill()
        try:
            browser.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1)
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    binary = (
        sys.argv[1]
        if len(sys.argv) > 1
        else next((p for p in DEFAULT_BROWSERS if os.path.exists(p)), "")
    )
    if not binary or not os.path.exists(binary):
        print("no Chromium-based browser found: pass its path as the first argument")  # noqa: T201
        return 2
    holder = {"port": 0}
    server = make_server(holder)
    holder["port"] = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    policy = LoopbackPolicy((ALLOWED,))
    object.__setattr__(
        policy, "port", holder["port"]
    )  # the dataclass is frozen; the port is test scaffolding
    report = Report()
    try:
        run_mode(binary, holder["port"], policy, report, blocked_resolves=True)
        run_mode(binary, holder["port"], policy, report, blocked_resolves=False)
    finally:
        server.shutdown()
        server.server_close()
    failed = [name for ok, name, _ in report.rows if not ok]
    print(f"\n{len(report.rows) - len(failed)} passed, {len(failed)} failed")  # noqa: T201
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
