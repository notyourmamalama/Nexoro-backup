# ruff: noqa: E501
r"""S5-T08 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in --fake-mail``, real PostgreSQL,
in-memory mail stand-in, no network): staff decide which agents of a new client use its mailbox and connection; the
client's owner sees exactly that; non-staff and other clients are refused. Loopback only. Exit code 1 on a failure.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t08_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

KEY = "am_test_STAFF-ENTERED-KEY-0002"


def main() -> int:
    staff, owner, other = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.NEW_OWNER_EMAIL, two.TEST_EMAILS[0])
    )
    code, made = call("/api/v1/admin/tenants", staff, {"name": "Check client", "owner_user_id": str(two.NEW_OWNER), "status": "active", "token_limit": None}, method="POST", base=API)  # fmt: skip
    tenant = made.get("tenant_id", "")
    check("staff create a client", code == 201 and tenant != "", (code, made))
    admin, workspace = f"/api/v1/admin/tenants/{tenant}", f"/api/v1/client/tenants/{tenant}"
    _, connected = call(f"{admin}/connections", staff, {"connector_id": "agentmail", "label": "Desk", "api_key": KEY}, method="POST", base=API)  # fmt: skip
    connection = connected.get("connection_id", "")
    _, shared = call(f"{admin}/channels", staff, {"connection_id": connection, "username": "deskone", "display_name": "Desk one"}, method="POST", base=API)  # fmt: skip
    channel = shared.get("channel_id", "")
    _, spec = call(f"{admin}/agents", staff, {"name": "Helper", "instructions": "Help."}, method="POST", base=API)  # fmt: skip
    agent = spec.get("agent_id", "")
    check("setup: connection, shared mailbox and agent exist", all((connection, channel, agent)), (connected, shared, spec))  # fmt: skip
    access = f"{admin}/channels/{channel}/agents/{agent}"
    grant = f"{admin}/connections/{connection}/grants/{agent}"
    for what, url, body in (("mailbox", access, {"can_send": False}), ("grant", grant, None)):
        check(f"an owner cannot change a {what} through the staff route", call(url, owner, body, method="PUT", base=API)[0] == 403)  # fmt: skip
        check(f"another client's owner is refused on the {what} route", call(url, other, body, method="PUT", base=API)[0] == 403)  # fmt: skip
    check("a bad send flag is refused: 422", call(access, staff, {"can_send": "maybe"}, method="PUT", base=API)[0] == 422)  # fmt: skip
    check("staff give the agent the mailbox, sending off: 204", call(access, staff, {"can_send": False}, method="PUT", base=API)[0] == 204)  # fmt: skip
    code, rows = call(f"{workspace}/channels/{channel}/assignments", owner, base=API)
    check("the owner sees the agent on the mailbox, not allowed to send", code == 200 and [(x.get("agent_id"), x.get("can_send")) for x in rows] == [(agent, False)], (code, rows))  # fmt: skip
    check("staff allow it to propose sending: 204", call(access, staff, {"can_send": True}, method="PUT", base=API)[0] == 204)  # fmt: skip
    rows = call(f"{workspace}/channels/{channel}/assignments", owner, base=API)[1]
    check("the owner sees it allowed, still one row", [(x.get("agent_id"), x.get("can_send")) for x in rows] == [(agent, True)], rows)  # fmt: skip
    check("staff take the mailbox away: 204", call(access, staff, method="DELETE", base=API)[0] == 204)  # fmt: skip
    check("the owner sees no assignment", call(f"{workspace}/channels/{channel}/assignments", owner, base=API)[1] == [])  # fmt: skip
    check("taking it away twice is refused", call(access, staff, method="DELETE", base=API)[0] in (409, 422))  # fmt: skip
    check("an unknown agent is refused", call(f"{admin}/channels/{channel}/agents/00000000-0000-4000-8000-000000000001", staff, {"can_send": False}, method="PUT", base=API)[0] in (409, 422))  # fmt: skip
    check(
        "staff grant the agent the connection: 204",
        call(grant, staff, method="PUT", base=API)[0] == 204,
    )
    code, grants = call(f"{workspace}/connections/{connection}/grants", owner, base=API)
    check("the owner sees the grant", code == 200 and [g.get("agent_id") for g in grants] == [agent], (code, grants))  # fmt: skip
    check("a second grant is refused: 409", call(grant, staff, method="PUT", base=API)[0] == 409)
    check("staff remove the grant: 204", call(grant, staff, method="DELETE", base=API)[0] == 204)
    check("the owner sees no grant", call(f"{workspace}/connections/{connection}/grants", owner, base=API)[1] == [])  # fmt: skip
    events = call(f"{workspace}/connections/{connection}/events", owner, base=API)[1]
    kinds = [e.get("event_type") for e in events]
    check("the connection's history shows the grant and its removal", "granted" in kinds and "ungranted" in kinds, kinds)  # fmt: skip
    check("the key appears nowhere in what the owner reads", KEY not in str((rows, grants, events)))
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
