# ruff: noqa: E501 - prose docstrings
"""The real browser engine: Playwright attached over CDP to the Chromium that ``start`` launched as a
different, unprivileged user. It implements ``BrowserEngine`` and nothing more.

What is deliberately NOT here: no ``evaluate`` of anything a caller supplied (the only scripts are the
constants below, fixed at build time), no selector from a caller (an element is reached ONLY by
a reference the last observation issued, re-verified against a fingerprint before it is used), no
download, no upload, no file chooser, no pop-up, no dialog, no service worker, no WebSocket, no new
context but the one incognito context this engine creates.

Every network request, including each redirect hop, goes through ``RequestGate`` (GET and HEAD only,
HTTPS to a host in the policy only) via a context-wide route; anything refused is aborted before it is
sent. Playwright failures become fixed codes: no Playwright text is kept.

``playwright`` is imported only inside ``connect``. Offline tests drive this class with doubles that
imitate the parts of the Playwright API it uses; that proves THIS code's decisions, not Chromium's
behaviour, which is live validation."""

import re
import time
from collections.abc import Callable
from typing import Any

from app.sandbox.browser_driver import (
    MAX_NAME,
    MAX_REFS,
    MAX_TEXT,
    MAX_TITLE,
    DriverRefusal,
    Element,
    NavigationBlocked,
    RawPage,
    RequestGate,
)
from app.sandbox.driver_runtime.config import SCREEN_HEIGHT, SCREEN_WIDTH

NAV_MS = 15_000
ACTION_MS = 8_000
SETTLE_MS = 3_000
INTERACTIVE = (
    "a[href], button, input:not([type=hidden]), textarea, select, "
    "[role=button], [role=link], [role=textbox]"
)
SCAN_LIMIT = 500  # elements examined per observation

# fixed scripts (never built from input): the page's text, the interactive elements, one fingerprint
TEXT_JS = f"() => (document.body ? document.body.innerText : '').slice(0, {MAX_TEXT + 1})"
ENUM_JS = f"""(els) => els.slice(0, {SCAN_LIMIT}).map((e, i) => ({{
  i, tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(),
  role: e.getAttribute('role') || '', visible: e.getClientRects().length > 0,
  name: ((e.getAttribute('aria-label') || e.innerText || e.getAttribute('placeholder') || e.getAttribute('value') || e.getAttribute('title') || '') + '').trim().slice(0, {MAX_NAME}),
}})).filter((x) => x.visible)"""
FINGERPRINT_JS = f"""(e) => ({{
  tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(),
  name: ((e.getAttribute('aria-label') || e.innerText || e.getAttribute('placeholder') || e.getAttribute('value') || e.getAttribute('title') || '') + '').trim().slice(0, {MAX_NAME}),
}})"""
# Chromium makes a window of exactly the screen's size one pixel smaller (X11Window::AdjustSizeForDisplay):
# ours is one row taller, and that row is below the edge of the screen
WINDOW_HEIGHT = SCREEN_HEIGHT + 1
# on a desktop: the page covers the whole screen, so a point on the picture is that point of the page
FILLS_JS = (
    f"() => window.innerWidth === {SCREEN_WIDTH} && window.innerHeight === {WINDOW_HEIGHT}"
    " && window.screenX === 0 && window.screenY === 0 && window.devicePixelRatio === 1"
)
SIZE_JS = (
    "() => [innerWidth, innerHeight, screenX, screenY, devicePixelRatio, document.visibilityState]"
)
# a blinking text cursor would make the approver's picture differ from the agent's: it stays visible instead
STILL_JS = """{
  const still = new CSSStyleSheet();
  still.replaceSync('* { caret-animation: manual !important; }');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, still];
}"""
# what has the keyboard: the kind of an input, else 'textarea', 'editable' or '' (a frame counts as nothing)
FOCUS_JS = """() => {
  let e = document.activeElement;
  while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement;
  if (!e) return '';
  if (e.tagName === 'INPUT') return e.type;
  if (e.tagName === 'TEXTAREA') return 'textarea';
  return e.isContentEditable ? 'editable' : '';
}"""
TEXT_KINDS = frozenset({"text", "search", "email", "tel", "url", "number", "textarea", "editable"})
_ROLES = {"a": "link", "button": "button", "textarea": "textbox", "select": "combobox"}


def _role(tag: str, explicit: str, kind: str) -> str:
    if explicit:
        return explicit
    if tag == "input":
        return (
            "button"
            if kind in ("submit", "button", "reset", "image")
            else (kind if kind in ("checkbox", "radio") else "textbox")
        )
    return _ROLES.get(tag, "generic")


def _input_type(tag: str, kind: str) -> str:
    """What the driver's rules look at: 'password' and 'file' are refused; the rest is descriptive."""
    if tag == "input":
        return kind or "text"
    return {"textarea": "textarea", "select": "select"}.get(tag, "")


INTERRUPTED = "interrupted by another navigation"
INTERRUPTED_RETRIES, INTERRUPTED_BACKOFF = (
    5,
    0.5,
)  # at most 2.5 s of waiting, for that one error only
READS = 5  # of one page, while it keeps changing; a real browser needed three
SLEEP: Callable[[float], None] = time.sleep  # replaceable in tests
MAX_FAILED = 20  # failed-request URLs remembered per action
DOWNLOAD_STARTING = (
    "Download is starting"  # what Playwright raises when a navigation turns into a download
)
_FAILED_URL = re.compile(
    r"\bat (https?://\S+)"
)  # Playwright names the URL a failed navigation was heading to


def desktop_page(context: Any) -> Any:
    """A page that is all there is on the screen: no address bar, no menus, no blinking cursor."""
    context.add_init_script(STILL_JS)
    page = context.new_page()
    session = context.new_cdp_session(page)
    window = session.send("Browser.getWindowForTarget")["windowId"]
    # full screen only hides the menus: there is no window manager to size the window, and Chromium moves
    # only one in its normal state
    place = {"left": 0, "top": 0, "width": SCREEN_WIDTH, "height": WINDOW_HEIGHT}
    for bounds in ({"windowState": "normal"}, place, {"windowState": "fullscreen"}):
        session.send("Browser.setWindowBounds", {"windowId": window, "bounds": bounds})
    session.detach()
    try:
        page.wait_for_function(FILLS_JS, timeout=SETTLE_MS)
    except Exception:
        raise RuntimeError(f"the page does not fill the screen: {page.evaluate(SIZE_JS)}") from None
    return page


class PlaywrightEngine:
    def __init__(
        self, handles: Any, browser: Any, context: Any, page: Any, gate: RequestGate
    ) -> None:
        self._handles, self._browser, self._context, self._page = handles, browser, context, page
        self._gate = (
            gate  # replaced at the start of every action; background requests meet the latest
        )
        self._index: dict[str, tuple[int, str, str, str]] = {}  # ref -> (nth, tag, type, name)
        context.route("**/*", self._route)
        context.route_web_socket(
            "**/*", lambda ws: ws.close()
        )  # a socket would be a way to write out
        self._failed: list[str] = []  # URLs of requests that FAILED during the current action
        context.on("page", self._popup)
        context.on("requestfailed", self._request_failed)
        page.on("download", self._download)
        page.on("dialog", lambda dialog: dialog.dismiss())

    @classmethod
    def connect(
        cls,
        cdp_url: str,
        gate: RequestGate,
        *,
        factory: Callable[[], Any] | None = None,
        desktop: bool = False,
    ) -> "PlaywrightEngine":
        if factory is None:
            from playwright.sync_api import sync_playwright  # lazy: only the template has it

            factory = sync_playwright
        handles = factory().start()
        try:
            browser = handles.chromium.connect_over_cdp(cdp_url)
            context = browser.new_context(
                accept_downloads=False, service_workers="block", permissions=[], java_script_enabled=True,
                ignore_https_errors=False, locale="en-US",
                **({"no_viewport": True} if desktop else {}),  # the page is as large as its window
            )  # fmt: skip
            page = desktop_page(context) if desktop else context.new_page()
            return cls(handles, browser, context, page, gate)
        except Exception:
            handles.stop()
            raise DriverRefusal("browser_unavailable") from None

    # ------------------------------------------------------------------ the network gate

    def _route(self, route: Any, request: Any) -> None:
        try:
            allowed = self._gate.request(request.method, request.url)
        except Exception:
            allowed = False  # a gate that cannot decide refuses
        try:
            route.continue_() if allowed else route.abort("blockedbyclient")
        except Exception:  # the page may have gone: nothing to do
            return

    def _request_failed(self, request: Any) -> None:
        """Remember what failed. A redirect hop is not routed, and Playwright names the ORIGINAL url in a
        navigation error, so the failed hop (for example an unresolvable out-of-policy host) is only
        visible here; ``_after_failed_navigation`` judges it against the policy."""
        try:
            if len(self._failed) < MAX_FAILED:
                self._failed.append(str(request.url))
        except Exception:
            return

    def _download(self, download: Any) -> None:
        try:
            self._gate.download(download.url)
            download.cancel()
        except Exception:
            return

    def _popup(self, page: Any) -> None:
        if page is not self._page:
            try:
                page.close()  # one page only
            except Exception:
                return

    # ------------------------------------------------------------------ BrowserEngine

    def navigate(self, url: str, gate: RequestGate) -> RawPage:
        self._gate = gate
        self._failed.clear()
        try:
            self._retrying(
                lambda: self._page.goto(url, wait_until="domcontentloaded", timeout=NAV_MS)
            )
        except Exception as error:
            return self._after_failed_navigation(error, gate, url)
        self._verify_location(gate)
        return self._read()

    def snapshot(self) -> RawPage:
        return self._read()

    def click(self, ref: str, gate: RequestGate) -> RawPage:
        self._gate = gate
        locator = self._locate(ref)
        try:
            locator.click(timeout=ACTION_MS)
        except Exception as error:
            raise _action_error(error) from None
        self._settle()
        self._verify_location(gate)
        return self._read()

    def type_text(self, ref: str, text: str, gate: RequestGate) -> RawPage:
        self._gate = gate
        locator = self._locate(ref)
        try:
            locator.fill(text, timeout=ACTION_MS)
        except Exception as error:
            raise _action_error(error) from None
        return self._read()

    def back(self, gate: RequestGate) -> RawPage:
        self._gate = gate
        self._failed.clear()
        try:
            self._retrying(
                lambda: self._page.go_back(wait_until="domcontentloaded", timeout=NAV_MS)
            )
        except Exception as error:
            return self._after_failed_navigation(error, gate)
        self._verify_location(gate)
        return self._read()

    def click_at(self, x: int, y: int, gate: RequestGate) -> None:
        """A click at a point of the picture. The page's own input: it cannot reach the browser's controls."""
        self._gate = gate
        try:
            if self._page.evaluate(FILLS_JS) is not True:
                raise DriverRefusal("screen_layout")  # the picture and the page do not line up
            self._page.mouse.click(x, y)
        except DriverRefusal:
            raise
        except Exception as error:
            raise _action_error(error) from None
        self._settle()
        self._verify_location(gate)

    def press(self, key: str, gate: RequestGate) -> None:
        """One key, into the page. Enter may open a page (a search); the gate stops everything else."""
        self._input(lambda: self._page.keyboard.press(key), gate)

    def scroll(self, pixels: int, gate: RequestGate) -> None:
        self._input(lambda: self._page.mouse.wheel(0, pixels), gate)

    def _input(self, do: Callable[[], None], gate: RequestGate) -> None:
        self._gate = gate
        try:
            do()
        except Exception as error:
            raise _action_error(error) from None
        self._settle()
        self._verify_location(gate)

    def insert_text(self, text: str, gate: RequestGate) -> None:
        """Text into the field that has the keyboard. No key is pressed, so it submits nothing."""
        self._gate = gate
        try:
            kind = self._page.evaluate(FOCUS_JS)
            if kind == "password":
                raise DriverRefusal("password_field_refused")
            if kind not in TEXT_KINDS:
                raise DriverRefusal("no_text_field")
            self._page.keyboard.insert_text(text)
        except DriverRefusal:
            raise
        except Exception as error:
            raise _action_error(error) from None

    def close(self) -> None:
        for step in (self._context.close, self._browser.close, self._handles.stop):
            try:
                step()
            except Exception:  # noqa: S112 - best effort: the environment is being destroyed anyway
                continue

    # ------------------------------------------------------------------ helpers

    def _after_failed_navigation(
        self, error: Exception, gate: RequestGate, url: str | None = None
    ) -> RawPage:
        message = str(error)  # read for classification only; it is never returned or logged
        reasons = {entry["reason"] for entry in gate.report()}
        if "download_refused" in reasons:
            return self._read()  # the page did not change; the refusal is in the report
        if DOWNLOAD_STARTING in message:
            # The navigation became a download (refused by policy). Playwright can raise this before the
            # ``download`` event has been delivered, so record the refusal here; the page is unchanged.
            gate.download(url or str(self._page.url))
            return self._read()
        if not reasons:
            named = _FAILED_URL.search(message)
            candidates = [*self._failed, *([named.group(1)] if named is not None else [])]
            for failed_url in candidates:
                if not gate.request(
                    "GET", failed_url.split("#", 1)[0]
                ):  # a failing URL outside the policy
                    reasons = {entry["reason"] for entry in gate.report()}
                    break
        if reasons:
            raise NavigationBlocked("destination_not_allowed") from None
        raise DriverRefusal(
            "navigation_timeout" if type(error).__name__ == "TimeoutError" else "navigation_failed"
        ) from None

    def _retrying(self, call: Callable[[], Any]) -> Any:
        """Run a navigation, repeating it (a read-only GET, still gated) while Chromium is finishing the
        error page of a navigation the gate just refused: observed in a real browser, the next navigation
        is "interrupted by another navigation" for about a second. Bounded; any other error is raised at once."""
        for attempt in range(INTERRUPTED_RETRIES + 1):
            try:
                return call()
            except Exception as error:
                if INTERRUPTED not in str(error) or attempt == INTERRUPTED_RETRIES:
                    raise
                SLEEP(INTERRUPTED_BACKOFF)

    def _verify_location(self, gate: RequestGate) -> None:
        """Judge where the page ENDED UP, before anything of it is read. Observed in a real browser: a
        redirect hop is followed without a second route call, so the route cannot refuse it; the resolver
        rules and the provider firewall are what stop the request, and this check keeps the content of an
        out-of-policy page (or Chromium's own error page) from ever reaching the observation."""
        url = str(self._page.url)
        if not url or url.startswith("about:"):
            return
        if url.startswith(
            "chrome-error:"
        ):  # the navigation was refused or failed: nothing of ours to show
            if gate.report():
                raise NavigationBlocked("destination_not_allowed") from None
            raise DriverRefusal("navigation_failed") from None
        if not gate.request(
            "GET", url.split("#", 1)[0]
        ):  # a fragment is not part of what was fetched
            raise NavigationBlocked("destination_not_allowed") from None

    def _settle(self) -> None:
        try:
            self._page.wait_for_load_state("domcontentloaded", timeout=SETTLE_MS)
        except Exception:
            return  # nothing navigated, or it is still loading: the observation shows what is there

    def _read(self) -> RawPage:
        """The page, read under ONE address. A page that opens meanwhile breaks the reading, or is read while
        the browser still reports the old address, which the caller judges: then it is read again."""
        for _ in range(READS):
            try:
                url = str(self._page.url)
                title = str(self._page.title())[:MAX_TITLE]
                text = str(self._page.evaluate(TEXT_JS))
                found = self._page.eval_on_selector_all(INTERACTIVE, ENUM_JS)
                if str(self._page.url) == url:
                    break
            except Exception:  # noqa: S110 - usually "execution context was destroyed": the page changed
                pass
            self._settle()
        else:
            raise DriverRefusal("observation_failed")
        elements: list[Element] = []
        self._index = {}
        for item in found[:MAX_REFS]:
            ref = f"e{len(elements) + 1}"
            tag, kind, name = str(item["tag"]), str(item["type"]), str(item["name"])
            self._index[ref] = (int(item["i"]), tag, kind, name)
            elements.append(
                Element(ref, _role(tag, str(item["role"]), kind), name, _input_type(tag, kind))
            )
        return RawPage(url, title, text, elements)

    def _locate(self, ref: str) -> Any:
        """The element a reference points at, only if it still looks exactly like it did when issued."""
        entry = self._index.get(ref)
        if entry is None:
            raise DriverRefusal("unknown_reference")
        nth, tag, kind, name = entry
        try:
            locator = self._page.locator(INTERACTIVE).nth(nth)
            now = locator.evaluate(FINGERPRINT_JS, timeout=ACTION_MS)
        except Exception:
            raise DriverRefusal("unknown_reference") from None
        if (now.get("tag"), now.get("type"), now.get("name")) != (tag, kind, name):
            raise DriverRefusal(
                "unknown_reference"
            )  # the page moved under the reference: it is stale
        return locator


def _action_error(error: Exception) -> DriverRefusal:
    return DriverRefusal(
        "action_timeout" if type(error).__name__ == "TimeoutError" else "action_failed"
    )
