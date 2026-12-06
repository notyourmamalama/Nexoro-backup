# ruff: noqa: E501
"""The steps of the S6-T07 / S6-T10 live run that have no page, against the running ``s6_t07_live.py`` stack.

    cd backend; $env:PYTHONPATH = "."
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live_setup.py <state folder> setup [--move-mailbox]
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live_setup.py <state folder> ask send|read
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live_setup.py <state folder> status|rotate
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live_setup.py <state folder> repeat-check <approval id>

It talks only to 127.0.0.1 and never connects, disconnects or decides: Google consent, Reject and Approve are the
owner's, in the browser. ``repeat-check`` repeats an approval only after it was already used. No address is printed."""

import argparse
import json
from pathlib import Path
from typing import Any

from tools.s6_t07_dry_run import FAILED, Owner, call, check
from tools.s6_t07_guard import SUBJECT, TEXT

SAVED = "live-setup.json"
ASKS = {
    "send": ("S6-T07-SEND", "gmail.send_message"),
    "read": ("S6-T10-READ", "gmail.list_messages"),
}


class RefusedError(Exception):
    """Refused: nothing was changed."""


def gmail_connection(owner: Any) -> str:
    live = [
        c["id"]
        for c in owner.connections()
        if c["connector_id"] == "gmail" and c["status"] == "active"
    ]
    if len(live) != 1:
        raise RefusedError(f"expected exactly one connected Gmail account, found {len(live)}")
    return str(live[0])


def saved(state: Path) -> dict[str, str]:
    file = state / SAVED
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}


def setup(owner: Any, state: Path, move_mailbox: bool) -> None:
    """The mailbox, the send permission, the connection grant and the skill. Once; again only to move the
    mailbox to a new connection (the optional step 14, approved separately)."""
    before = saved(state)
    if before and not move_mailbox:
        raise RefusedError(
            "already set up. --move-mailbox moves the mailbox and needs its own approval"
        )
    connection = gmail_connection(owner)
    if before:
        owner.skill = (before["skill"], 1)
    owner.setup(connection)
    if not FAILED:
        (state / SAVED).write_text(
            json.dumps({"connection": connection, "skill": owner.skill[0]}), encoding="utf-8"
        )


def ask(owner: Any, state: Path, what: str) -> None:
    before = saved(state)
    if not before:
        raise RefusedError("run setup first")
    if what == "send" and (state / "send-claimed").exists():
        raise RefusedError("the one send was already used: asking again would trip the launcher")
    owner.skill = (before["skill"], 1)
    task = owner.ask(*ASKS[what])
    print(f"task {task}")
    if what == "read":
        check("the read completed", owner.settled(task) == "completed", owner.task(task))
        return
    item = owner.pending(task)
    shown = (item or {}).get("payload", {})
    check("one approval is waiting, with the fixed Subject and Text and one recipient", (shown.get("subject"), shown.get("text"), len(shown.get("to") or ())) == (SUBJECT, TEXT, 1), item and item["status"])  # fmt: skip
    if item:
        print(
            f"approval {item['id']}  (decide it on the Approvals page; check the recipient there)"
        )


def repeat_check(owner: Any, approval: str) -> None:
    status, item = call(f"/approvals/{approval}", owner.token)
    if status != 200 or not item.get("consumed_at"):
        raise RefusedError("that approval has not been used: this never decides one")
    check("approving the used item again is refused", owner.decide(item, "approve") == 409)


def rotate(owner: Any) -> None:
    """Force a token renewal: removed access then shows at once instead of when the access token expires."""
    status, _ = call(f"/connections/{gmail_connection(owner)}/rotate", owner.token, method="POST")
    print(f"renewal answered {status}")
    show(owner)


def show(owner: Any) -> None:
    for c in owner.connections():
        print(
            f"connection {c['id']}  {c['connector_id']}  {c['status']}  needs_reauthorisation={c['needs_reauthorisation']}"
        )
    for a in call("/approvals", owner.token)[1]:
        print(f"approval   {a['id']}  {a['status']}  used={bool(a['consumed_at'])}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S6-T07 live-run steps without a page")
    parser.add_argument("state", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup").add_argument("--move-mailbox", action="store_true")
    commands.add_parser("ask").add_argument("what", choices=sorted(ASKS))
    commands.add_parser("repeat-check").add_argument("approval")
    commands.add_parser("status")
    commands.add_parser("rotate")
    args = parser.parse_args(argv)
    if not args.state.is_dir():
        parser.error("the state folder is missing")
    owner = Owner()
    try:
        if args.command == "setup":
            setup(owner, args.state, args.move_mailbox)
        elif args.command == "ask":
            ask(owner, args.state, args.what)
        elif args.command == "repeat-check":
            repeat_check(owner, args.approval)
        elif args.command == "rotate":
            rotate(owner)
        else:
            show(owner)
    except RefusedError as refused:
        print(f"refused: {refused}")
        return 2
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
