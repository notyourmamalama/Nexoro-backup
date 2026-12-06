# ruff: noqa: E501, F401, F811
"""The owner's live-test script driven OFFLINE: the real API routes over in-memory stores and a mock Agent
Identity. Nothing leaves the process."""

from pathlib import Path
from uuid import UUID

import pytest

from tests.phone_mock import AGENT_KEY, HOOKS, IDENTITY, ORG_KEY, SECRETS, event
from tests.rbac_support import TENANT_A
from tests.test_channels_identity import Http
from tests.test_connectors import OWNER
from tests.test_phone import Rig
from tools.s4_t19_phone_live import Driver, Stop


class Answered:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


@pytest.mark.parametrize(("me", "hook"), [(401, 401), (404, 200), (404, 503)])
def test_a_failed_tunnel_check_blocks_the_purchase(tmp_path: Path, me: int, hook: int) -> None:
    r = Rig()
    h = Http(r.m)
    answers = {"me": 404, "hook": 401}
    driver = Driver(
        h.w.client, str(TENANT_A), h.w.tokens["owner_a"], state=tmp_path / "state.json",
        ask=lambda prompt: "yes", post=lambda url, **kw: Answered(answers["hook"]),
        get=lambda url, **kw: Answered(answers["me"]), out=lambda line: None,
    )  # fmt: skip
    driver.save(org=str(r.org.id), agent_id=str(r.agent))
    driver.check_tunnel(HOOKS)
    answers.update(me=me, hook=hook)
    with pytest.raises(Stop, match="FAILED"):  # a later failure withdraws the earlier pass
        driver.check_tunnel(HOOKS)
    with pytest.raises(Stop, match="tunnel"):
        driver.provision(IDENTITY, None)
    assert r.api.sent("POST", "/phone/numbers") == []


def test_the_stages_run_once_in_order_and_never_show_a_key(tmp_path: Path) -> None:
    r = Rig()
    h = Http(r.m)
    h.w.app.state.webhook_identities = lambda tenant: r.m.service()
    out: list[str] = []
    keys = iter([ORG_KEY, AGENT_KEY])
    answers: list[str] = []
    driver = Driver(
        h.w.client, str(TENANT_A), h.w.tokens["owner_a"], state=tmp_path / "state.json",
        ask=lambda prompt: answers.pop(0), secret=lambda prompt: next(keys),
        post=lambda url, **kw: Answered(401), out=out.append, get=lambda url, **kw: Answered(404),
    )  # fmt: skip
    with pytest.raises(Stop):  # nothing before its prerequisite
        driver.provision(IDENTITY, None)
    driver.preflight("Reception")
    answers.append("no")
    with pytest.raises(Stop):  # unconfirmed: nothing sent, and the stage may still be run
        driver.connect_org()
    assert r.api.requests[1:] == []  # only the Rig's own organisation connection so far
    answers[:] = ["yes"] * 4
    driver.check_tunnel(HOOKS)
    driver.connect_org()
    driver.provision(IDENTITY, "NY")
    driver.connect_agent()
    with pytest.raises(Stop, match="not the address"):
        driver.link("https://other.example.com")
    driver.link(HOOKS)
    driver.unsigned(HOOKS)
    made = len(r.api.requests)
    answers[:] = ["yes"] * 3
    for again in (
        driver.connect_org,
        lambda: driver.provision(IDENTITY, None),
        lambda: driver.link(HOOKS),
    ):
        with pytest.raises(Stop, match="already started"):
            again()
    assert len(r.api.requests) == made
    connection = r.m.repo.get_connection(OWNER, UUID(driver.state["agent"]))
    r.receive(connection, event("call.voicemail_left"))
    driver.status()
    assert "call records: 1" in out and any("status=voicemail" in line for line in out)
    answers[:] = ["yes", "wrong number"]
    with pytest.raises(Stop):  # the approval needs the number typed exactly
        driver.release()
    assert r.api.sent("DELETE") == []
    shown = " ".join(out) + (tmp_path / "state.json").read_text()
    assert all(secret not in shown for secret in SECRETS)


def test_release_approves_and_releases_exactly_once(tmp_path: Path) -> None:
    r = Rig()
    h = Http(r.m)
    h.w.app.state.webhook_identities = lambda tenant: r.m.service()
    number = r.provision()
    driver = Driver(
        h.w.client,
        str(TENANT_A),
        h.w.tokens["owner_a"],
        state=tmp_path / "state.json",
        ask=lambda p: "yes" if "Ask to release" in p else str(number.number),
        out=lambda line: None,
    )
    driver.save(number_id=str(number.id), number=number.number)
    driver.release()
    assert len(r.api.sent("DELETE")) == 1
    with pytest.raises(Stop, match="already started"):
        driver.release()
