# ruff: noqa: E501
"""``PlaywrightEngine`` against DOUBLES that imitate the slice of the Playwright API it uses. This
proves what OUR code decides: what it lets through the route, how it maps failures to fixed codes, that
it runs only its fixed scripts and re-verifies a reference before using it. It proves nothing about
Chromium or the real Playwright: that is live validation."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.sandbox.browser_driver import BrowserDriver, DriverRefusal, NavigationBlocked, RequestGate
from app.sandbox.driver_runtime import engine as eng
from app.sandbox.driver_runtime.engine import (
    ENUM_JS,
    FINGERPRINT_JS,
    INTERACTIVE,
    TEXT_JS,
    PlaywrightEngine,
)
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import environment_key, issue

POLICY = EgressPolicy(("docs.example.com",))
HOME = "https://docs.example.com/"


class TimeoutError(Exception):  # noqa: A001 - Playwright's own class is named exactly this
    pass


class Route:
    def __init__(self) -> None:
        self.verdict: str | None = None

    def continue_(self) -> None:
        self.verdict = "continue"

    def abort(self, reason: str) -> None:
        self.verdict = f"abort:{reason}"


class Request:
    def __init__(self, method: str, url: str) -> None:
        self.method, self.url = method, url


class Locator:
    def __init__(self, page: "Page", nth: int | None = None) -> None:
        self.page, self.index = page, nth

    def nth(self, i: int) -> "Locator":
        return Locator(self.page, i)

    def evaluate(self, script: str, timeout: float | None = None) -> Any:
        self.page.scripts.append(script)
        el = (
            self.page.elements[self.index]
            if self.index is not None and self.index < len(self.page.elements)
            else None
        )
        if el is None:
            raise RuntimeError("detached")
        return {"tag": el["tag"], "type": el["type"], "name": el["name"]}

    def click(self, timeout: float | None = None) -> None:
        if self.page.fail_click:
            raise self.page.fail_click
        self.page.clicked.append(self.index)
        if self.page.on_click:
            self.page.on_click()

    def fill(self, text: str, timeout: float | None = None) -> None:
        if self.page.fail_fill:
            raise self.page.fail_fill
        self.page.filled.append((self.index, text))


class Page:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.handlers: dict[str, Any] = {}
        self.elements: list[dict[str, Any]] = []
        self.scripts: list[str] = []
        self.selectors: list[str] = []
        self.clicked: list[Any] = []
        self.filled: list[Any] = []
        self.goto_error: Exception | None = None
        self.on_goto: Any = None
        self.fail_click: Exception | None = None
        self.fail_fill: Exception | None = None
        self.on_click: Any = None
        self.lands_on: str | None = None  # where a navigation ENDS (a redirect nobody routed)
        self.closed = False
        self.text = "hello"

    def on(self, name: str, handler: Any) -> None:
        self.handlers[name] = handler

    def goto(self, url: str, wait_until: str, timeout: int) -> None:
        if self.on_goto:
            self.on_goto(url)
        if self.goto_error:
            raise self.goto_error
        self.url = self.lands_on or url

    def go_back(self, wait_until: str, timeout: int) -> None:
        if self.on_goto:
            self.on_goto("<back>")
        if self.goto_error:
            raise self.goto_error

    def title(self) -> str:
        return "T" * 300

    def evaluate(self, script: str) -> str:
        self.scripts.append(script)
        return self.text

    def eval_on_selector_all(self, selector: str, script: str) -> list[dict[str, Any]]:
        self.selectors.append(selector)
        self.scripts.append(script)
        return [{**e, "i": i, "visible": True} for i, e in enumerate(self.elements)]

    def locator(self, selector: str) -> Locator:
        self.selectors.append(selector)
        return Locator(self)

    def wait_for_load_state(self, state: str, timeout: int) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class Context:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.routes: list[Any] = []
        self.ws: list[Any] = []
        self.handlers: dict[str, Any] = {}
        self.closed = False

    def route(self, pattern: str, handler: Any) -> None:
        self.routes.append((pattern, handler))

    def route_web_socket(self, pattern: str, handler: Any) -> None:
        self.ws.append(handler)

    def on(self, name: str, handler: Any) -> None:
        self.handlers[name] = handler

    def new_page(self) -> Page:
        return self.page

    def close(self) -> None:
        self.closed = True


class Browser:
    def __init__(self, context: Context) -> None:
        self.context = context
        self.kwargs: dict[str, Any] = {}
        self.closed = False

    def new_context(self, **kw: Any) -> Context:
        self.kwargs = kw
        return self.context

    def close(self) -> None:
        self.closed = True


class Handles:
    def __init__(self, browser: Browser, fail: bool = False) -> None:
        self.chromium, self.browser, self.fail, self.stopped = self, browser, fail, False
        self.url: str | None = None

    def connect_over_cdp(self, url: str) -> Browser:
        self.url = url
        if self.fail:
            raise RuntimeError("secret connection detail")
        return self.browser

    def stop(self) -> None:
        self.stopped = True


class Factory:
    def __init__(self, fail: bool = False) -> None:
        self.page = Page()
        self.context = Context(self.page)
        self.browser = Browser(self.context)
        self.handles = Handles(self.browser, fail)

    def __call__(self) -> "Factory":
        return self

    def start(self) -> Handles:
        return self.handles


def make(fail: bool = False) -> tuple[PlaywrightEngine, Factory]:
    f = Factory(fail)
    return PlaywrightEngine.connect("http://127.0.0.1:9222", RequestGate(POLICY), factory=f), f


# ---------------------------------------------------------------------------- connection and context


def test_it_attaches_over_cdp_to_a_fresh_incognito_context_with_everything_dangerous_off() -> None:
    _, f = make()
    kw = f.browser.kwargs
    assert f.handles.url == "http://127.0.0.1:9222"
    assert (
        kw["accept_downloads"] is False
        and kw["service_workers"] == "block"
        and kw["permissions"] == []
        and kw["ignore_https_errors"] is False
    )
    assert [p for p, _ in f.context.routes] == ["**/*"] and len(f.context.ws) == 1
    assert {"download", "dialog"} <= set(f.page.handlers) and "page" in f.context.handlers


def test_a_failed_attachment_stops_playwright_and_raises_a_fixed_code() -> None:
    f = Factory(fail=True)
    with pytest.raises(DriverRefusal) as failed:
        PlaywrightEngine.connect("http://127.0.0.1:9222", RequestGate(POLICY), factory=f)
    assert (
        failed.value.code == "browser_unavailable"
        and f.handles.stopped
        and "secret" not in str(failed.value)
    )


# ---------------------------------------------------------------------------- the network gate


@pytest.mark.parametrize(
    ("method", "url", "verdict"),
    [
        ("GET", "https://docs.example.com/a", "continue"),
        ("HEAD", "https://docs.example.com/a", "continue"),
        ("POST", "https://docs.example.com/submit", "abort:blockedbyclient"),
        ("PUT", "https://docs.example.com/x", "abort:blockedbyclient"),
        ("DELETE", "https://docs.example.com/x", "abort:blockedbyclient"),
        ("GET", "https://evil.example.net/x", "abort:blockedbyclient"),
        ("GET", "http://docs.example.com/x", "abort:blockedbyclient"),
        ("GET", "https://169.254.169.254/latest/meta-data/", "abort:blockedbyclient"),
        ("GET", "https://10.0.0.5/", "abort:blockedbyclient"),
        ("GET", "https://docs.example.com:8443/", "abort:blockedbyclient"),
        ("GET", "https://api.anthropic.com/v1", "abort:blockedbyclient"),
    ],
)
def test_every_request_and_redirect_hop_is_judged_by_the_gate_before_it_is_sent(
    method: str, url: str, verdict: str
) -> None:
    e, f = make()
    route = Route()
    f.context.routes[0][1](route, Request(method, url))
    assert route.verdict == verdict


def test_a_gate_that_cannot_decide_refuses() -> None:
    e, f = make()

    class Broken:
        def request(self, method: str, url: str) -> bool:
            raise RuntimeError("boom")

    e._gate = Broken()  # type: ignore[assignment]
    route = Route()
    f.context.routes[0][1](route, Request("GET", HOME))
    assert route.verdict == "abort:blockedbyclient"


def test_websockets_popups_downloads_and_dialogs_are_all_refused() -> None:
    e, f = make()

    class Socket:
        closed = False

        def close(self) -> None:
            self.closed = True

    ws = Socket()
    f.context.ws[0](ws)
    assert ws.closed
    popup = Page()
    f.context.handlers["page"](popup)
    assert popup.closed
    f.context.handlers["page"](f.page)
    assert not f.page.closed  # the one page stays

    class Download:
        url = "https://docs.example.com/file.zip"
        cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    d = Download()
    gate = RequestGate(POLICY)
    e._gate = gate
    f.page.handlers["download"](d)
    assert d.cancelled and gate.report() == [
        {"host": "docs.example.com", "reason": "download_refused"}
    ]

    class Dialog:
        dismissed = False

        def dismiss(self) -> None:
            self.dismissed = True

    dialog = Dialog()
    f.page.handlers["dialog"](dialog)
    assert dialog.dismissed


# ---------------------------------------------------------------------------- navigation and observation


def test_a_navigation_returns_a_bounded_observation_with_references_and_input_types() -> None:
    e, f = make()
    f.page.elements = [
        {"tag": "a", "type": "", "role": "", "name": "Next"},
        {"tag": "input", "type": "password", "role": "", "name": "Secret"},
        {"tag": "input", "type": "file", "role": "", "name": "Attach"},
        {"tag": "input", "type": "", "role": "", "name": "Search"},
        {"tag": "button", "type": "", "role": "", "name": "Go"},
        {"tag": "textarea", "type": "", "role": "", "name": "Notes"},
    ]
    page = e.navigate(HOME, RequestGate(POLICY))
    assert page.url == HOME and page.text == "hello" and len(page.title) == 200
    assert [(x.ref, x.role, x.input_type) for x in page.elements] == [
        ("e1", "link", ""), ("e2", "textbox", "password"), ("e3", "textbox", "file"), ("e4", "textbox", "text"), ("e5", "button", ""), ("e6", "textbox", "textarea"),
    ]  # fmt: skip


def test_only_the_three_fixed_scripts_and_one_fixed_selector_are_ever_run() -> None:
    e, f = make()
    f.page.elements = [{"tag": "a", "type": "", "role": "", "name": "Next"}]
    page = e.navigate(HOME, RequestGate(POLICY))
    e.click(page.elements[0].ref, RequestGate(POLICY))
    assert set(f.page.scripts) <= {TEXT_JS, ENUM_JS, FINGERPRINT_JS} and set(f.page.selectors) == {
        INTERACTIVE
    }


def test_elements_are_capped_and_every_name_is_bounded() -> None:
    e, f = make()
    f.page.elements = [{"tag": "a", "type": "", "role": "", "name": "n"} for _ in range(150)]
    assert len(e.navigate(HOME, RequestGate(POLICY)).elements) == 100


@pytest.mark.parametrize(
    ("error", "gate_blocks", "expected"),
    [
        (
            RuntimeError("net::ERR_BLOCKED_BY_CLIENT at https://evil.example.net/"),
            "destination",
            "destination_not_allowed",
        ),
        (TimeoutError("Timeout 15000ms exceeded"), None, "navigation_timeout"),
        (RuntimeError("net::ERR_NAME_NOT_RESOLVED secret.example"), None, "navigation_failed"),
    ],
)
def test_a_failed_navigation_becomes_a_fixed_code_never_playwrights_text(
    error: Exception, gate_blocks: str | None, expected: str
) -> None:
    e, f = make()
    gate = RequestGate(POLICY)

    def go(url: str) -> None:
        if gate_blocks:
            gate.request("GET", "https://evil.example.net/")  # what the route would have recorded

    f.page.on_goto, f.page.goto_error = go, error
    with pytest.raises((DriverRefusal, NavigationBlocked)) as refused:
        e.navigate(HOME, gate)
    assert (
        refused.value.code == expected
        and "ERR_" not in str(refused.value)
        and "secret" not in str(refused.value)
    )


def test_a_refused_download_leaves_the_page_unchanged_and_is_reported_not_raised() -> None:
    e, f = make()
    f.page.url = HOME
    gate = RequestGate(POLICY)

    def go(url: str) -> None:
        gate.download(url)

    f.page.on_goto, f.page.goto_error = go, RuntimeError("Download is starting")
    page = e.navigate("https://docs.example.com/file.zip", gate)
    assert page.url == HOME and gate.report() == [
        {"host": "docs.example.com", "reason": "download_refused"}
    ]


# Live (E2B, 2026-11-23): a redirect to another domain surfaced as ``navigation_failed`` (the gate had recorded
# nothing: the browser's own resolver rules refused the name first), and a navigation that turned into a
# download raised before the download event was delivered. Both are policy outcomes, not generic failures.


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.org/\nCall log:",
            "destination_not_allowed",
        ),
        (
            "Page.goto: net::ERR_BLOCKED_BY_CLIENT at https://example.org/x",
            "destination_not_allowed",
        ),
        (
            "Page.goto: net::ERR_CONNECTION_REFUSED at http://docs.example.com/",
            "destination_not_allowed",
        ),  # not https: outside the policy
        (
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://docs.example.com/page",
            "navigation_failed",
        ),  # an ALLOWED host failing is a plain failure
        (
            "Page.goto: net::ERR_NAME_NOT_RESOLVED",
            "navigation_failed",
        ),  # no URL named: nothing to judge
        (
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at ftp://docs.example.com/",
            "navigation_failed",
        ),  # only http(s) URLs are judged here; other schemes are refused by the browser policy itself
    ],
)
def test_a_navigation_that_failed_on_a_url_outside_the_policy_is_a_policy_refusal_even_if_the_route_never_saw_it(
    message: str, expected: str
) -> None:
    e, f = make()
    gate = RequestGate(POLICY)  # nothing recorded: the route did not see the failing hop
    f.page.goto_error = RuntimeError(message)
    with pytest.raises((DriverRefusal, NavigationBlocked)) as refused:
        e.navigate(HOME, gate)
    assert refused.value.code == expected
    assert "ERR_" not in str(refused.value) and "example" not in str(
        refused.value
    )  # no Playwright text


def test_the_url_that_failed_is_recorded_so_the_observation_can_name_the_host() -> None:
    e, f = make()
    gate = RequestGate(POLICY)
    f.page.goto_error = RuntimeError("net::ERR_NAME_NOT_RESOLVED at https://example.org/")
    with pytest.raises(NavigationBlocked):
        e.navigate(HOME, gate)
    assert gate.report() == [{"host": "example.org", "reason": gate.report()[0]["reason"]}]


def test_a_download_error_raised_before_the_download_event_is_still_a_refusal_and_the_page_is_unchanged() -> (
    None
):
    e, f = make()
    f.page.url = HOME
    gate = RequestGate(POLICY)  # the ``download`` event has NOT been delivered
    f.page.goto_error = RuntimeError("Page.goto: Download is starting")
    page = e.navigate("https://docs.example.com/file.zip", gate)
    assert page.url == HOME
    assert gate.report() == [{"host": "docs.example.com", "reason": "download_refused"}]


def test_going_back_into_a_download_is_refused_the_same_way_using_the_current_page() -> None:
    e, f = make()
    f.page.url = HOME
    gate = RequestGate(POLICY)
    f.page.goto_error = RuntimeError("Page.go_back: Download is starting")
    page = e.back(gate)
    assert page.url == HOME and [r["reason"] for r in gate.report()] == ["download_refused"]


def test_a_timeout_is_still_a_timeout_and_a_plain_failure_is_still_a_failure() -> None:
    for error, code in (
        (TimeoutError("Timeout 15000ms exceeded."), "navigation_timeout"),
        (RuntimeError("boom"), "navigation_failed"),
    ):
        e, f = make()
        f.page.goto_error = error
        with pytest.raises(DriverRefusal) as refused:
            e.navigate(HOME, RequestGate(POLICY))
        assert refused.value.code == code


# Real-browser findings (local Chromium, tools/local_chromium_check.py): a redirect hop is followed without a
# second route call and Playwright names the ORIGINAL url in the error; after a refused navigation the next
# one is "interrupted" for about a second. The engine judges where the page ended up and which hop failed.


def test_a_page_that_ended_on_a_host_outside_the_policy_is_refused_before_any_of_it_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e, f = make()
    gate = RequestGate(POLICY)
    f.page.lands_on = "https://evil.example.net/landed"  # a redirect hop nobody routed
    with pytest.raises(NavigationBlocked) as refused:
        e.navigate(HOME, gate)
    assert refused.value.code == "destination_not_allowed"
    assert [r["host"] for r in gate.report()] == ["evil.example.net"]
    assert f.page.scripts == []  # none of the page was read: no observation script ran


@pytest.mark.parametrize(
    "final",
    ["https://docs.example.com/next", "https://docs.example.com/next#section", "about:blank"],
)
def test_a_page_that_ended_inside_the_policy_is_observed_even_with_a_fragment(final: str) -> None:
    e, f = make()
    f.page.lands_on = final
    assert e.navigate(HOME, RequestGate(POLICY)).url == final


@pytest.mark.parametrize(
    ("blocked", "code"), [(True, "destination_not_allowed"), (False, "navigation_failed")]
)
def test_chromiums_own_error_page_is_never_shown_as_an_observation(
    blocked: bool, code: str
) -> None:
    e, f = make()
    gate = RequestGate(POLICY)
    f.page.elements = [{"tag": "a", "type": "", "role": "", "name": "Outside link"}]
    first = e.navigate(HOME, gate)
    ref = first.elements[0].ref

    def click_lands_on_the_error_page() -> None:
        f.page.url = "chrome-error://chromewebdata/"
        if blocked:
            gate.request("GET", "https://evil.example.net/")  # the route refused it

    f.page.on_click = click_lands_on_the_error_page
    with pytest.raises((DriverRefusal, NavigationBlocked)) as refused:
        e.click(ref, gate)
    assert refused.value.code == code


def test_a_failed_redirect_hop_is_judged_even_though_playwright_names_the_original_url() -> None:
    e, f = make()
    gate = RequestGate(POLICY)
    # Playwright's message names the URL that was REQUESTED (allowed); the hop that failed was another host.
    f.page.on_goto = lambda url: f.context.handlers["requestfailed"](
        SimpleNamespace(url="https://evil.example.net/x")
    )
    f.page.goto_error = RuntimeError(
        "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://docs.example.com/redirect-out"
    )
    with pytest.raises(NavigationBlocked) as refused:
        e.navigate("https://docs.example.com/redirect-out", gate)
    assert refused.value.code == "destination_not_allowed"
    assert [r["host"] for r in gate.report()] == ["evil.example.net"]


def test_failures_remembered_for_one_action_do_not_leak_into_the_next() -> None:
    e, f = make()
    f.context.handlers["requestfailed"](SimpleNamespace(url="https://evil.example.net/old"))
    f.page.goto_error = RuntimeError("net::ERR_FAILED at https://docs.example.com/")
    with pytest.raises(DriverRefusal) as refused:
        e.navigate(HOME, RequestGate(POLICY))  # the earlier failure belongs to an earlier action
    assert refused.value.code == "navigation_failed"


def test_an_interrupted_navigation_is_retried_a_bounded_number_of_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.sandbox.driver_runtime import engine as engine_module

    sleeps: list[float] = []
    monkeypatch.setattr(engine_module, "SLEEP", sleeps.append)
    e, f = make()
    calls: list[str] = []

    def go(url: str) -> None:
        calls.append(url)
        if len(calls) < 3:
            f.page.goto_error = RuntimeError(
                'Page.goto: Navigation to "x" is interrupted by another navigation to "chrome-error://chromewebdata/"'
            )
        else:
            f.page.goto_error = None

    f.page.on_goto = go
    e.navigate(HOME, RequestGate(POLICY))
    assert (
        len(calls) == 3 and sleeps == [engine_module.INTERRUPTED_BACKOFF] * 2
    )  # retried twice, then fine


def test_the_retry_gives_up_after_its_bound_and_never_retries_other_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.sandbox.driver_runtime import engine as engine_module

    sleeps: list[float] = []
    monkeypatch.setattr(engine_module, "SLEEP", sleeps.append)
    e, f = make()
    attempts: list[str] = []
    f.page.on_goto = attempts.append
    f.page.goto_error = RuntimeError(
        'Navigation to "x" is interrupted by another navigation to "y"'
    )
    with pytest.raises(DriverRefusal):
        e.navigate(HOME, RequestGate(POLICY))
    assert (
        len(attempts) == engine_module.INTERRUPTED_RETRIES + 1
        and len(sleeps) == engine_module.INTERRUPTED_RETRIES
    )
    attempts.clear()
    sleeps.clear()
    f.page.goto_error = RuntimeError("net::ERR_CONNECTION_REFUSED")
    with pytest.raises(DriverRefusal):
        e.navigate(HOME, RequestGate(POLICY))
    assert len(attempts) == 1 and sleeps == []  # a different error is raised at once


# ---------------------------------------------------------------------------- references


def seeded() -> tuple[PlaywrightEngine, Factory]:
    e, f = make()
    f.page.elements = [
        {"tag": "a", "type": "", "role": "", "name": "Next"},
        {"tag": "input", "type": "", "role": "", "name": "Search"},
    ]
    e.navigate(HOME, RequestGate(POLICY))
    return e, f


def test_a_reference_is_used_only_while_the_element_still_looks_like_it_did() -> None:
    e, f = seeded()
    e.click("e1", RequestGate(POLICY))
    e.type_text("e2", "query", RequestGate(POLICY))
    assert f.page.clicked == [0] and f.page.filled == [(1, "query")]
    f.page.elements[0]["name"] = "Different"  # the page moved under the reference
    with pytest.raises(DriverRefusal) as stale:
        e.click("e1", RequestGate(POLICY))
    assert stale.value.code == "unknown_reference"
    f.page.elements = []  # the element is gone
    with pytest.raises(DriverRefusal):
        e.type_text("e2", "x", RequestGate(POLICY))


@pytest.mark.parametrize("ref", ["e99", "", "#id", "e1; x", "button"])
def test_a_reference_that_was_never_issued_is_refused_before_the_page_is_touched(ref: str) -> None:
    e, f = seeded()
    before = len(f.page.scripts)
    with pytest.raises(DriverRefusal) as refused:
        e.click(ref, RequestGate(POLICY))
    assert (
        refused.value.code == "unknown_reference"
        and len(f.page.scripts) == before
        and f.page.clicked == []
    )


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError("Timeout 8000ms exceeded waiting for secret selector"), "action_timeout"),
        (RuntimeError("element is not visible secret"), "action_failed"),
    ],
)
def test_action_failures_become_fixed_codes(error: Exception, code: str) -> None:
    e, f = seeded()
    f.page.fail_click = f.page.fail_fill = error
    for call in (
        lambda: e.click("e1", RequestGate(POLICY)),
        lambda: e.type_text("e2", "x", RequestGate(POLICY)),
    ):
        with pytest.raises(DriverRefusal) as failed:
            call()  # type: ignore[no-untyped-call]
        assert failed.value.code == code and "secret" not in str(failed.value)


def test_back_and_close_are_safe() -> None:
    e, f = seeded()
    assert e.back(RequestGate(POLICY)).url == HOME
    f.page.goto_error = RuntimeError("x")
    with pytest.raises(DriverRefusal):
        e.back(RequestGate(POLICY))

    def explode() -> None:
        raise RuntimeError("cannot close")

    f.context.close = explode  # type: ignore[method-assign]
    e.close()  # every step is attempted, none raises
    assert f.browser.closed and f.handles.stopped


# ---------------------------------------------------------------------------- with the real driver on top


def test_the_real_driver_over_this_engine_refuses_password_fields_and_unlisted_hosts() -> None:
    e, f = make()
    f.page.elements = [
        {"tag": "input", "type": "password", "role": "", "name": "Secret"},
        {"tag": "a", "type": "", "role": "", "name": "Next"},
    ]
    key = environment_key(bytes(range(32)), "h")
    ids: dict[str, Any] = dict(tenant=uuid4(), agent=uuid4(), task=uuid4(), attempt=1)
    driver = BrowserDriver(key=key, handle="h", policy=POLICY, engine=e, **ids)

    def act(action: dict[str, Any]) -> Any:
        return driver.handle(
            issue(
                key,
                env="h",
                action=action,
                now=__import__("time").time(),
                policy=POLICY.digest,
                **ids,
            ),
            action,
        )

    page = act({"tool": "browser.navigate", "url": HOME})
    assert {r["name"]: r["type"] for r in page["refs"] if "type" in r} == {"Secret": "password"}
    with pytest.raises(DriverRefusal) as refused:
        act({"tool": "browser.type", "ref": "e1", "text": "hunter2"})
    assert refused.value.code == "password_field_refused" and f.page.filled == []
    with pytest.raises(DriverRefusal):
        act({"tool": "browser.navigate", "url": "https://evil.example.net/"})


def test_constants_the_template_and_the_engine_share_are_consistent() -> None:
    assert eng.NAV_MS > eng.ACTION_MS > 0 and "[type=hidden]" in INTERACTIVE


# ---------------------------------------------------------------------------- a desktop (S4-T17)


class DesktopPage(Page):
    """Answers the two fixed scripts of a desktop, and records the page's own mouse and keyboard."""

    def __init__(self) -> None:
        super().__init__()
        self.fills: Any = True
        self.focus = "text"
        self.did: list[Any] = []
        self.mouse = SimpleNamespace(click=self._click, wheel=lambda x, y: self.did.append((x, y)))
        self.keyboard = SimpleNamespace(insert_text=self.did.append, press=self._press)

    def _click(self, x: int, y: int) -> None:
        self.did.append((x, y))
        if self.on_click:
            self.on_click()

    def _press(self, key: str) -> None:
        self.did.append(key)
        if self.on_click:
            self.on_click()

    def evaluate(self, script: str) -> Any:
        if script == eng.FILLS_JS:
            return self.fills
        return self.focus if script == eng.FOCUS_JS else super().evaluate(script)

    def wait_for_function(self, script: str, timeout: int) -> None:
        if not self.fills:
            raise TimeoutError("never")


def make_desktop(fills: bool = True) -> tuple[PlaywrightEngine, DesktopPage, list[Any]]:
    f = Factory()
    page = f.page = f.context.page = DesktopPage()
    page.fills = fills
    sent: list[Any] = []

    def send(method: str, params: Any = None) -> dict[str, Any]:
        sent.append((method, params))
        return {"windowId": 7}

    session = SimpleNamespace(send=send, detach=lambda: None)
    f.context.new_cdp_session = lambda page: session  # type: ignore[attr-defined]
    f.context.add_init_script = lambda js: sent.append(js)  # type: ignore[attr-defined]
    made = PlaywrightEngine.connect("http://x", RequestGate(POLICY), factory=f, desktop=True)
    return made, page, sent


def test_a_desktop_shows_only_the_page_or_does_not_start() -> None:
    _, _, sent = make_desktop()
    assert sent[0] == eng.STILL_JS and [s[1]["bounds"] for s in sent[-3:]] == [
        {"windowState": "normal"},
        # one row more than the screen: Chromium shrinks a window of exactly its size
        {"left": 0, "top": 0, "width": 1024, "height": 769},
        {"windowState": "fullscreen"},
    ]
    with pytest.raises(DriverRefusal, match="browser_unavailable"):
        make_desktop(fills=False)


def test_a_click_reaches_the_page_only_while_picture_and_page_line_up() -> None:
    made, page, _ = make_desktop()
    made.click_at(10, 20, RequestGate(POLICY))
    assert page.did == [(10, 20)]
    page.fills = False
    with pytest.raises(DriverRefusal, match="screen_layout"):
        made.click_at(10, 20, RequestGate(POLICY))
    assert page.did == [(10, 20)]


def test_a_click_that_ends_outside_the_policy_is_refused() -> None:
    made, page, _ = make_desktop()
    page.on_click = lambda: setattr(page, "url", "https://evil.example.net/")
    with pytest.raises(NavigationBlocked):
        made.click_at(1, 1, RequestGate(POLICY))


def test_a_persons_key_and_scroll_obey_the_same_policy() -> None:
    made, page, _ = make_desktop()
    made.scroll(400, RequestGate(POLICY))
    made.press("Tab", RequestGate(POLICY))
    assert page.did == [(0, 400), "Tab"]
    page.on_click = lambda: setattr(page, "url", "https://evil.example.net/")
    with pytest.raises(NavigationBlocked):
        made.press("Enter", RequestGate(POLICY))


@pytest.mark.parametrize(
    ("focus", "code"),
    [("password", "password_field_refused"), ("", "no_text_field"), ("file", "no_text_field")],
)
def test_text_goes_only_into_an_open_text_field(focus: str, code: str) -> None:
    made, page, _ = make_desktop()
    made.insert_text("hello", RequestGate(POLICY))
    page.focus = focus
    with pytest.raises(DriverRefusal, match=code):
        made.insert_text("secret", RequestGate(POLICY))
    assert page.did == ["hello"]


def test_a_page_that_opens_while_it_is_read_is_read_again_and_judged_by_its_own_address() -> None:
    """Seen live: Enter opened the next page, and the reading broke. In a real browser the address can
    also still be the old one while the text is already the new page's."""
    e, f = make()
    e.navigate(HOME, RequestGate(POLICY))
    new, reads = "https://docs.example.com/second", iter(["broken", "late", "calm"])

    def evaluate(script: str) -> str:
        match next(reads):
            case "broken":
                raise RuntimeError("Execution context was destroyed")
            case "late":
                f.page.url = new  # the browser reports the change only now
        return "new text"

    f.page.evaluate = evaluate  # type: ignore[method-assign]
    page = e.snapshot()
    assert (page.url, page.text) == (new, "new text") and next(reads, None) is None


def test_a_page_that_never_stands_still_is_refused_and_not_read_for_ever() -> None:
    e, f = make()
    e.navigate(HOME, RequestGate(POLICY))
    count = iter(range(100))

    def evaluate(script: str) -> str:
        f.page.url = f"https://docs.example.com/{next(count)}"
        return "moving"

    f.page.evaluate = evaluate  # type: ignore[method-assign]
    with pytest.raises(DriverRefusal, match="observation_failed"):
        e.snapshot()
    assert next(count) == 5
