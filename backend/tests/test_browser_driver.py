# ruff: noqa: E501
"""The in-environment driver contract (Stage 3 M2, S3), against a scripted engine. Proves the DECISIONS
the driver makes (credential binding, request filtering, refusals, bounds). It does not prove that a real
browser or a real network is contained: that is live validation, deliberately not done here."""

import time
from typing import Any
from uuid import uuid4

import pytest

from app.sandbox.browser_driver import (
    BrowserDriver,
    DriverRefusal,
    NavigationBlocked,
    RawPage,
)
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import CredentialRejected, environment_key, issue
from tests.fake_browser import El, FakeBrowserEngine, Spec

MASTER = bytes(range(32))
HOME, CDN, EVIL = (
    "https://docs.example.com/",
    "https://cdn.example.com/lib.js",
    "https://evil.example.net/",
)
POLICY = EgressPolicy(("cdn.example.com", "docs.example.com"))
SITE = {
    HOME: Spec(
        title="Docs", text="welcome",
        elements=[
            El("Next", target="https://docs.example.com/next"),
            El("Search", role="textbox", input_type="text"),
            El("Secret", role="textbox", input_type="password"),
            El("Attach", role="button", input_type="file"),
            El("Send", role="button", method="POST", target="https://docs.example.com/submit"),
            El("Evil link", target=EVIL),
        ],
        subrequests=[("GET", CDN), ("GET", "https://tracker.example.net/p.gif"), ("POST", "https://docs.example.com/beacon")],
    ),
    "https://docs.example.com/next": Spec(title="Next", text="second"),
    "https://docs.example.com/hop": Spec(redirect="https://docs.example.com/next"),
    "https://docs.example.com/escape": Spec(redirect=EVIL),
    "https://docs.example.com/file.zip": Spec(download=True),
    "https://docs.example.com/big": Spec(
        text="x" * 50_000, elements=[El("n" * 500, target=None) for _ in range(300)],
        subrequests=[("GET", f"https://t{i}.example.net/") for i in range(40)],
    ),
}  # fmt: skip


class Env:
    def __init__(self, **over: Any) -> None:
        self.ids: dict[str, Any] = dict(tenant=uuid4(), agent=uuid4(), task=uuid4(), attempt=1)
        self.handle = "env-1"
        self.engine = FakeBrowserEngine(SITE)
        self.now = time.time()
        self.driver = BrowserDriver(
            key=environment_key(MASTER, self.handle), handle=self.handle, policy=POLICY,
            engine=self.engine, wall=lambda: self.now, **self.ids, **over,
        )  # fmt: skip

    def call(self, tool: str, **args: Any) -> dict[str, Any]:
        action = {"tool": tool, **args}
        token = issue(
            environment_key(MASTER, self.handle), env=self.handle, action=action, now=self.now,
            policy=POLICY.digest, **self.ids,
        )  # fmt: skip
        return self.driver.handle(token, action)

    def refs(self, page: dict[str, Any]) -> dict[str, str]:
        return {r["name"]: r["ref"] for r in page["refs"]}


@pytest.fixture
def env() -> Env:
    return Env()


# ---------------------------------------------------------------------------- credentials


def mint(e: Env, action: dict[str, Any], *, key: bytes | None = None, **over: Any) -> str:
    args: dict[str, Any] = dict(env=e.handle, now=e.now, policy=POLICY.digest, **e.ids)
    args.update(over)
    return issue(key or environment_key(MASTER, e.handle), action=action, **args)


def test_a_valid_credential_runs_exactly_one_action(env: Env) -> None:
    page = env.call("browser.navigate", url=HOME)
    assert page["url"] == HOME and page["text"] == "welcome" and page["title"] == "Docs"
    action = {"tool": "browser.snapshot"}
    token = mint(env, action)
    assert env.driver.handle(token, action)["url"] == HOME
    with pytest.raises(CredentialRejected) as replay:
        env.driver.handle(token, action)  # the same credential twice
    assert replay.value.code == "credential_replayed"


def test_a_wrong_key_an_expired_or_a_tampered_credential_is_refused(env: Env) -> None:
    action = {"tool": "browser.snapshot"}
    other = environment_key(MASTER, "another-environment")
    with pytest.raises(CredentialRejected) as wrong:
        env.driver.handle(mint(env, action, key=other), action)
    assert wrong.value.code == "credential_signature"
    with pytest.raises(CredentialRejected) as late:
        env.driver.handle(mint(env, action, now=env.now - 31), action)
    assert late.value.code == "credential_expired"
    body, sig = mint(env, action).split(".")
    for forged in (f"{body}x.{sig}", f"{body}.{sig[:-2]}AA", "garbage", ""):
        with pytest.raises(CredentialRejected):
            env.driver.handle(forged, action)


@pytest.mark.parametrize(
    "over",
    [
        {"tenant": uuid4()}, {"agent": uuid4()}, {"task": uuid4()}, {"attempt": 2},
        {"env": "env-2"}, {"policy": EgressPolicy(("evil.example.net",)).digest}, {"policy": ""},
    ],
)  # fmt: skip
def test_a_credential_for_another_tenant_agent_task_attempt_environment_or_policy_is_refused(
    over: dict[str, Any],
) -> None:
    e = Env()
    action = {"tool": "browser.snapshot"}
    with pytest.raises(CredentialRejected) as refused:
        e.driver.handle(mint(e, action, **over), action)
    assert refused.value.code == "credential_binding"


def test_a_credential_minted_for_one_action_cannot_run_another(env: Env) -> None:
    token = mint(env, {"tool": "browser.navigate", "url": HOME})
    with pytest.raises(CredentialRejected) as swapped:
        env.driver.handle(token, {"tool": "browser.navigate", "url": EVIL})
    assert swapped.value.code == "credential_binding"
    assert env.engine.sent == []  # nothing was requested


def test_a_destroyed_or_revoked_environment_accepts_nothing(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    env.driver.revoke()
    assert env.engine.closed
    action = {"tool": "browser.snapshot"}
    with pytest.raises(CredentialRejected) as gone:
        env.driver.handle(mint(env, action), action)
    assert gone.value.code == "environment_revoked"


def test_no_key_or_credential_appears_in_an_observation_or_the_driver_repr(env: Env) -> None:
    action = {"tool": "browser.navigate", "url": HOME}
    token = mint(env, action)
    page = env.driver.handle(token, action)
    shown = repr(page) + repr(env.driver)
    assert token not in shown and environment_key(MASTER, env.handle).hex() not in shown


# ---------------------------------------------------------------------------- actions and refusals


@pytest.mark.parametrize(
    "action",
    [
        {"tool": "browser.evaluate", "script": "alert(1)"},
        {"tool": "browser.navigate", "url": HOME, "script": "alert(1)"},
        {"tool": "browser.navigate"},
        {"tool": "browser.upload", "ref": "e1"},
        {"tool": "browser.download", "url": HOME},
        {"tool": "browser.click", "ref": "e1", "selector": "#x"},
        {"tool": "browser.snapshot", "tenant_id": "x"},
        {"tool": 5},
        {},
    ],
)
def test_unsupported_operations_scripts_and_extra_fields_are_refused(
    action: dict[str, Any], env: Env
) -> None:
    with pytest.raises(DriverRefusal) as refused:
        env.driver.handle(mint(env, action), action)
    assert refused.value.code == "action_refused"
    assert env.engine.sent == []


def test_the_driver_rechecks_the_destination_itself(env: Env) -> None:
    for url, code in [
        (EVIL, "destination_not_allowed"),
        ("http://docs.example.com/", "url_scheme"),
        ("https://127.0.0.1/", "url_destination"),
    ]:
        with pytest.raises(DriverRefusal) as refused:
            env.call("browser.navigate", url=url)
        assert refused.value.code == code
    assert env.engine.sent == []


def test_only_get_and_head_leave_the_environment_and_the_refusals_are_reported(env: Env) -> None:
    page = env.call("browser.navigate", url=HOME)
    assert (
        "POST",
        "https://docs.example.com/beacon",
    ) not in env.engine.sent  # a page-initiated POST
    assert ("GET", "https://tracker.example.net/p.gif") not in env.engine.sent  # an unlisted host
    assert ("GET", CDN) in env.engine.sent  # an allowed sub-resource is fine
    assert {(b["host"], b["reason"]) for b in page["blocked"]} == {
        ("tracker.example.net", "destination_not_allowed"),
        ("docs.example.com", "method_not_allowed"),
    }
    after = env.call("browser.click", ref=env.refs(page)["Send"])  # a form submit
    assert ("POST", "https://docs.example.com/submit") not in env.engine.sent
    assert (
        after["url"] == HOME
        and {"host": "docs.example.com", "reason": "method_not_allowed"} in after["blocked"]
    )


def test_a_link_to_an_unlisted_host_is_refused_and_never_requested(env: Env) -> None:
    page = env.call("browser.navigate", url=HOME)
    with pytest.raises(NavigationBlocked) as blocked:
        env.call("browser.click", ref=env.refs(page)["Evil link"])
    assert blocked.value.code == "destination_not_allowed"
    assert not any(url == EVIL for _, url in env.engine.sent)


def test_redirects_are_checked_hop_by_hop_against_the_policy(env: Env) -> None:
    ok = env.call("browser.navigate", url="https://docs.example.com/hop")
    assert ok["url"] == "https://docs.example.com/next"
    with pytest.raises(NavigationBlocked) as escape:
        env.call("browser.navigate", url="https://docs.example.com/escape")
    assert escape.value.code == "destination_not_allowed"
    assert not any(
        url == EVIL for _, url in env.engine.sent
    )  # the redirect target was never fetched


def test_an_engine_that_ends_outside_the_policy_is_not_believed(env: Env) -> None:
    env.engine.misbehave_final = EVIL
    with pytest.raises(DriverRefusal) as refused:
        env.call("browser.navigate", url=HOME)
    assert refused.value.code == "redirect_outside_policy"


def test_a_download_is_refused_and_reported_not_saved(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    page = env.call("browser.navigate", url="https://docs.example.com/file.zip")
    assert page["url"] == HOME  # the page did not change
    assert {"host": "docs.example.com", "reason": "download_refused"} in page["blocked"]


def test_password_and_file_fields_cannot_be_typed_into_or_clicked(env: Env) -> None:
    page = env.call("browser.navigate", url=HOME)
    refs = env.refs(page)
    for name, code in (("Secret", "password_field_refused"), ("Attach", "upload_refused")):
        for tool, extra in (("browser.type", {"text": "hunter2"}), ("browser.click", {})):
            with pytest.raises(DriverRefusal) as refused:
                env.call(tool, ref=refs[name], **extra)
            assert refused.value.code == code
    assert env.engine.typed == {}  # nothing reached the engine
    env.call("browser.type", ref=refs["Search"], text="query")
    assert env.engine.typed == {refs["Search"]: "query"}


def test_a_reference_must_come_from_the_latest_observation(env: Env) -> None:
    for bad in ("e1", "e99", "#id", "e1; drop"):
        with pytest.raises(DriverRefusal) as unseen:
            env.call("browser.click", ref=bad)  # before any observation
        assert unseen.value.code == "unknown_reference"
    page = env.call("browser.navigate", url=HOME)
    old = env.refs(page)["Next"]
    env.call("browser.click", ref=old)  # moves to /next, whose page has no elements
    with pytest.raises(DriverRefusal) as stale:
        env.call("browser.click", ref=old)  # the old page's reference is dead
    assert stale.value.code == "unknown_reference"
    with pytest.raises(DriverRefusal):
        env.call("browser.type", ref=env.refs(page)["Search"], text="x" * 1001)


def test_observations_are_bounded(env: Env) -> None:
    page = env.call("browser.navigate", url="https://docs.example.com/big")
    assert len(page["text"]) == 12_000 and page["truncated"] is True
    assert len(page["refs"]) == 100 and all(len(r["name"]) <= 120 for r in page["refs"])
    assert len(page["blocked"]) == 20 and len(page["title"]) <= 200


def test_back_returns_to_the_previous_page(env: Env) -> None:
    page = env.call("browser.navigate", url=HOME)
    env.call("browser.click", ref=env.refs(page)["Next"])
    assert env.call("browser.back")["url"] == HOME


def test_a_screenshot_needs_a_screen_and_a_page_the_policy_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shot = {"width": 2, "height": 1, "image": "aa"}
    with pytest.raises(DriverRefusal, match="action_refused"):
        Env().call("computer.screenshot")
    rig = Env(screen=lambda: shot)
    for url, allowed in (("about:blank", True), (HOME, True), ("https://evil.test/", False)):
        monkeypatch.setattr(rig.engine, "snapshot", lambda u=url: RawPage(u, "", ""))
        if allowed:
            assert rig.call("computer.screenshot")["image"] == "aa"
        else:
            with pytest.raises(DriverRefusal, match="redirect_outside_policy"):
                rig.call("computer.screenshot")
    with pytest.raises(DriverRefusal, match="action_refused"):  # no field is accepted
        rig.call("computer.screenshot", region="all")


def test_a_desktop_clicks_and_types_only_on_a_picture_it_took_and_only_what_is_asked() -> None:
    did: list[Any] = []
    rig = Env(screen=lambda: {"width": 20, "height": 10, "image": "aa"})
    rig.engine.click_at = lambda x, y, gate: did.append((x, y))  # type: ignore[attr-defined]
    rig.engine.insert_text = lambda text, gate: did.append(text)  # type: ignore[attr-defined]
    rig.engine.press = lambda key, gate: did.append(key)  # type: ignore[attr-defined]
    rig.engine.scroll = lambda pixels, gate: did.append(pixels)  # type: ignore[attr-defined]
    page = rig.call("browser.navigate", url=HOME)
    with pytest.raises(DriverRefusal, match="screenshot_required"):
        rig.call("computer.click", x=1, y=1)
    rig.call("computer.screenshot")
    assert rig.call("computer.click", x=19, y=9) == {"frame": 1, "clicked": [19, 9]}
    assert rig.call("computer.type", text="Two\nlines") == {"frame": 1, "typed": 9}
    assert rig.call("computer.key", key="Enter") == {"frame": 1, "pressed": "Enter"}
    assert rig.call("computer.scroll", direction="up") == {"frame": 1, "scrolled": "up"}
    with pytest.raises(DriverRefusal, match="unknown_reference"):  # the page may have changed
        rig.call("browser.click", ref=rig.refs(page)["Next"])
    for tool, args, code in (
        ("computer.click", {"x": 20, "y": 1}, "outside_screen"),
        ("computer.click", {"x": -1, "y": 1}, "outside_screen"),
        ("computer.click", {"x": True, "y": 1}, "action_refused"),
        ("computer.click", {"x": 1}, "action_refused"),
        ("computer.click", {"x": 1, "y": 1, "button": "right"}, "action_refused"),
        ("computer.type", {"text": "a\tb"}, "action_refused"),
        ("computer.type", {"text": ""}, "action_refused"),
        ("computer.type", {"text": "x" * 1001}, "action_refused"),
        ("computer.key", {"key": "Control+l"}, "action_refused"),
        ("computer.key", {"key": "Tab", "times": 9}, "action_refused"),
        ("computer.scroll", {"direction": "left"}, "action_refused"),
        ("computer.scroll", {"direction": 5000}, "action_refused"),
        ("computer.drag", {"x": 1, "y": 1}, "action_refused"),
    ):
        with pytest.raises(DriverRefusal, match=code):
            rig.call(tool, **args)
    assert did == [(19, 9), "Two\nlines", "Enter", -400]
    with pytest.raises(DriverRefusal, match="action_refused"):  # no screen: a browser only
        Env().call("computer.click", x=1, y=1)
