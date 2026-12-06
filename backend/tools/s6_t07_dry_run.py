# ruff: noqa: E501, S101, S310
"""The S6-T07 / S6-T10 dry run against ``s6_t07_live.py --fake``: the real API and worker over HTTP, as the owner.

    .\\.venv\\Scripts\\python.exe tools/s6_t07_dry_run.py main|unclear|refusals <the launcher's state folder>

Each scenario needs a freshly started launcher with an empty state folder. Every line printed is one check; the exit
code is 1 if any failed. It talks only to 127.0.0.1."""

import base64
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.connectors import gmail
from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s6_t07_fake_google import FAKE_ACCOUNT
from tools.s6_t07_guard import SUBJECT, TEXT

BASE = f"http://127.0.0.1:8000/api/v1/client/tenants/{stack.TENANT}"
STATE = Path(".")
FAILED: list[str] = []


def check(name: str, passed: bool, seen: object = "") -> None:
    print(
        f"{'PASS' if passed else 'FAIL'}  {name}" + ("" if passed else f"  -> {seen}"), flush=True
    )
    if not passed:
        FAILED.append(name)


def call(
    path: str, token: str, body: Any = None, method: str | None = None, base: str = BASE
) -> tuple[int, Any]:
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def sign_in(email: str) -> str:
    _, answer = call("/auth/v1/token?grant_type=password", "none", {"email": email, "password": two.TEST_PASSWORD}, base="http://127.0.0.1:8001")  # fmt: skip
    return str(answer["access_token"])


def wait(what: Any, seconds: float = 40) -> Any:
    end = time.monotonic() + seconds
    while True:
        found = what()
        if found or time.monotonic() > end:
            return found
        time.sleep(0.5)


def mailbox() -> list[dict[str, Any]]:
    box = STATE / "fake-mailbox.jsonl"
    return [json.loads(line) for line in box.read_text().splitlines()] if box.exists() else []


class Owner:
    def __init__(self) -> None:
        self.token = sign_in(two.TEST_EMAILS[0])
        self.agent = next(a["id"] for a in call("/agents", self.token)[1] if a["name"] == "Operations Agent")  # fmt: skip
        self.skill: tuple[str, int] | None = None

    def start(self, **extra: Any) -> str:
        body = {"connector_id": "gmail", "scopes": [gmail.READONLY, gmail.COMPOSE, gmail.SEND], "label": "Throwaway", **extra}  # fmt: skip
        status, answer = call("/connections/oauth/start", self.token, body)
        assert status == 200, (status, answer)
        return parse_qs(urlparse(answer["authorization_url"]).query)["state"][0]

    def connect(self, **extra: Any) -> tuple[int, Any]:
        return call("/connections/oauth/complete", self.token, {"state": self.start(**extra), "code": "fake-code"})  # fmt: skip

    def connections(self) -> list[dict[str, Any]]:
        return list(call("/connections", self.token)[1])

    def setup(self, connection: str) -> None:
        status, answer = call("/gmail/mailboxes", self.token, {"connection_id": connection, "agent_id": self.agent, "can_send": True})  # fmt: skip
        check("the mailbox is added and the agent may send from it", status == 201, (status, answer))  # fmt: skip
        status, answer = call(f"/connections/{connection}/grants", self.token, {"agent_id": self.agent})  # fmt: skip
        check("the agent is granted the connection", status in (200, 201, 204), (status, answer))
        shape = {"type": "object", "properties": {"q": {"type": "string"}}}
        status, made = call("/skills", self.token, {"name": f"Check mail {connection[:8]}", "instructions": "Use the one tool asked for.", "required_tools": [{"name": "gmail.send_message"}, {"name": "gmail.list_messages"}], "input_schema": shape, "output_schema": shape})  # fmt: skip
        assert status == 201, (status, made)
        skill = made.get("skill", made)["id"]
        if self.skill is not None:
            call(f"/agents/{self.agent}/skills/{self.skill[0]}", self.token, method="DELETE")
        status, answer = call(f"/agents/{self.agent}/skills", self.token, {"skill_id": skill, "version": 1})  # fmt: skip
        assert status in (200, 201), (status, answer)
        self.skill = (skill, 1)

    def ask(self, marker: str, tool: str) -> str:
        assert self.skill is not None
        status, task = call("/tasks", self.token, {"title": f"{marker} check", "description": marker, "agent_id": self.agent, "tool_scope": [tool], "skill_id": self.skill[0], "skill_version": self.skill[1], "max_attempts": 3, "steps": [{"title": "work", "input": {"model": {"model": "nano", "prompt": marker}}}]})  # fmt: skip
        assert status == 201, (status, task)
        return str(task["id"])

    def task(self, task: str) -> dict[str, Any]:
        return dict(call(f"/tasks/{task}", self.token)[1])

    def settled(self, task: str) -> str:
        wait(lambda: self.task(task)["status"] in ("completed", "failed", "cancelled"))
        return str(self.task(task)["status"])

    def pending(self, task: str) -> dict[str, Any] | None:
        return wait(lambda: next((a for a in call("/approvals", self.token)[1] if a["task_id"] == task and a["status"] == "pending"), None))  # fmt: skip

    def decide(self, approval: dict[str, Any], how: str) -> int:
        return call(f"/approvals/{approval['id']}/{how}", self.token, {"payload_digest": approval["payload_digest"]})[0]  # fmt: skip


def exact(approval: dict[str, Any] | None, to: str = FAKE_ACCOUNT) -> bool:
    shown = (approval or {}).get("payload", {})
    return (shown.get("to"), shown.get("subject"), shown.get("text")) == ([to], SUBJECT, TEXT)


def connected(owner: Owner) -> str:
    status, made = owner.connect()
    check("connect Gmail", status == 201, (status, made))
    owner.setup(made["id"])
    return str(made["id"])


def main_run() -> None:
    owner = Owner()
    status, _ = call("/connections/oauth/complete", owner.token, {"state": "x" * 43, "code": "fake-code"})  # fmt: skip
    check("T10 a callback that was never started (consent denied or forged) connects nothing", status >= 400 and owner.connections() == [], status)  # fmt: skip
    first = connected(owner)

    task = owner.ask("S6-T07-SEND", "gmail.send_message")
    item = owner.pending(task)
    check("T07 one pending approval shows the exact To, Subject and Text", exact(item), item)
    check("T07 nothing is sent while it waits", mailbox() == [])
    assert item is not None
    other = sign_in(two.TEST_EMAILS[1])
    check("T07 another customer cannot decide it", call(f"/approvals/{item['id']}/approve", other, {"payload_digest": item["payload_digest"]})[0] in (403, 404))  # fmt: skip
    check("T07 a decision naming other content is refused", call(f"/approvals/{item['id']}/approve", owner.token, {"payload_digest": "0" * 64})[0] == 409 and mailbox() == [])  # fmt: skip
    check("T07 reject", owner.decide(item, "reject") == 200)
    check(
        "T07 the rejected task fails", owner.settled(task) == "failed", owner.task(task)["status"]
    )
    check("T07 approving a rejected item is refused", owner.decide(item, "approve") == 409)
    time.sleep(3)
    check("T07 a rejected approval never sends", mailbox() == [])

    task = owner.ask("S6-T07-SEND", "gmail.send_message")
    item = owner.pending(task)
    check("T07 asked again: a new pending approval with the same content", exact(item), item)
    assert item is not None
    with ThreadPoolExecutor(4) as pool:
        answers = sorted(pool.map(lambda _: owner.decide(item, "approve"), range(4)))
    check("T07 four simultaneous approvals: exactly one is accepted", answers.count(200) == 1 and answers.count(409) == 3, answers)  # fmt: skip
    check("T07 the approved task completes", owner.settled(task) == "completed", owner.task(task))
    check("T07 sent exactly once", len(mailbox()) == 1, len(mailbox()))
    sent = message_from_bytes(base64.urlsafe_b64decode(mailbox()[0]["raw"]), policy=policy.default)
    check("T07 the email that left equals the content approved", (str(sent["To"]), str(sent["Subject"]), sent.get_content()) == (item["payload"]["to"][0], item["payload"]["subject"], item["payload"]["text"] + "\n") and sent["Cc"] is None and sent["Bcc"] is None)  # fmt: skip
    check("T07 approving the used item again is refused", owner.decide(item, "approve") == 409)
    after = call(f"/approvals/{item['id']}", owner.token)[1]
    check("T07 the item shows used, decided by the owner and not by the requester", after["consumed_at"] is not None and after["decided_by"] != after["requested_by"], after["status"])  # fmt: skip
    time.sleep(3)
    check("T07 still one email", len(mailbox()) == 1)

    task = owner.ask("S6-T07-SEND", "gmail.send_message")
    item = owner.pending(task)
    check("T07 a second request for the same email still needs its own approval", exact(item) and len(mailbox()) == 1, item)  # fmt: skip
    assert item is not None
    check("(the owner approves it too)", owner.decide(item, "approve") == 200)
    owner.settled(task)
    reason = (STATE / "tripped").read_text() if (STATE / "tripped").exists() else "not tripped"
    check("T07 the launcher refuses the second send: still one email", len(mailbox()) == 1 and reason == "second_send", (len(mailbox()), reason))  # fmt: skip
    check("a tripped launcher refuses everything else too", owner.connect(label="After the trip")[0] >= 400)  # fmt: skip
    (STATE / "tripped").unlink()  # DRY RUN ONLY: go on to S6-T10; the send claim stays

    task = owner.ask("S6-T10-READ", "gmail.list_messages")
    check("T10 one read call succeeds", owner.settled(task) == "completed", owner.task(task))
    check("T10 shown as connected", [c["needs_reauthorisation"] for c in owner.connections()] == [False], owner.connections())  # fmt: skip
    (STATE / "fake-revoked").touch()  # the account removes Nexoro's access
    status, _ = call(f"/connections/{first}/rotate", owner.token, method="POST")
    row = owner.connections()[0]
    check("T10 removed access shows reauthorisation required, stored connection unchanged", status >= 400 and row["needs_reauthorisation"] is True and row["status"] == "active", (status, row))  # fmt: skip
    call(f"/connections/{first}/expire", owner.token, method="POST")
    status, again = owner.connect(connection_id=first)
    check("T10 reconnect the same account", status == 201 and again["id"] == first, (status, again))
    check("T10 the warning is gone", [c["needs_reauthorisation"] for c in owner.connections()] == [False], owner.connections())  # fmt: skip

    status, second = owner.connect(label="Second")
    check("T10 a second connection to the same account", status == 201, (status, second))

    def revokes() -> int:
        return (STATE / "requests.log").read_text().count(f"POST {gmail.REVOKE_URL} forwarded")

    before = revokes()
    status, gone = call(f"/connections/{second['id']}/revoke", owner.token, method="POST")
    check("T10 disconnecting one of two keeps Google's access", status == 200 and revokes() == before, (status, gone, revokes() - before))  # fmt: skip
    status, gone = call(f"/connections/{first}/revoke", owner.token, method="POST")
    check("T10 disconnecting the last one revokes at Google", status == 200 and revokes() == before + 1, (status, gone, revokes() - before))  # fmt: skip

    status, third = owner.connect(label="Again")
    check("T10 connect again after disconnect", status == 201, (status, third))
    owner.setup(third["id"])  # includes re-adding the mailbox: it moves to the new connection


def unclear_run() -> None:
    owner = Owner()
    connected(owner)
    (STATE / "fake-send-unclear").touch()  # Google takes the email, then answers with an error
    task = owner.ask("S6-T07-SEND", "gmail.send_message")
    item = owner.pending(task)
    assert item is not None
    owner.decide(item, "approve")
    wait(lambda: len(mailbox()) == 1)
    time.sleep(3)
    state = owner.task(task)["status"]
    print(f"      (task after the unclear answer: {state})")
    asked_again = False
    for _ in range(90):  # the retry waits at least 30 s
        asked_again = asked_again or any(x["status"] == "pending" for x in call("/approvals", owner.token)[1])  # fmt: skip
        if owner.task(task)["status"] in ("completed", "failed"):
            break
        time.sleep(1)
    after = owner.task(task)
    check("after an unclear send the app did not ask to send again", not asked_again and len(mailbox()) == 1, (asked_again, len(mailbox())))  # fmt: skip
    check("the task failed as outcome unknown", (after["status"], after["error_code"]) == ("failed", "outcome_unknown"), after)  # fmt: skip
    task = owner.ask("S6-T07-SEND", "gmail.send_message")
    item = owner.pending(task)
    if item is not None:
        owner.decide(item, "approve")
        owner.settled(task)
    check("and a new approved request after it sends nothing", len(mailbox()) == 1, len(mailbox()))
    check("the send claim is kept", (STATE / "send-claimed").exists())


def refusals_run() -> None:
    owner = Owner()
    (STATE / "fake-other-account").touch()  # somebody signs in with a different Google account
    status, _ = owner.connect()
    check("another account cannot be connected: nothing is stored", status >= 400 and owner.connections() == [], (status, owner.connections()))  # fmt: skip
    check("and the launcher trips", (STATE / "tripped").read_text() == "wrong_account")
    (STATE / "fake-other-account").unlink()
    check("it stays closed, even for the right account", owner.connect()[0] >= 400)
    (STATE / "tripped").unlink()  # DRY RUN ONLY: the next scenario on the same stack
    connected(owner)
    task = owner.ask("S6-T07-OTHER", "gmail.send_message")
    item = owner.pending(task)
    check("another recipient is shown as such on the approval", exact(item, "other@example.test"), item)  # fmt: skip
    assert item is not None
    check("(the owner approves it anyway)", owner.decide(item, "approve") == 200)
    owner.settled(task)
    reason = (STATE / "tripped").read_text() if (STATE / "tripped").exists() else "not tripped"
    check("another recipient is refused by the launcher even when approved", mailbox() == [] and reason == "wrong_recipient", (len(mailbox()), reason))  # fmt: skip


if __name__ == "__main__":
    STATE = Path(sys.argv[2])
    {"main": main_run, "unclear": unclear_run, "refusals": refusals_run}[sys.argv[1]]()
    print(f"{len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)
