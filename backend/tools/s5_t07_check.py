# ruff: noqa: E501
r"""S5-T07 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in --fake-mail``, real
PostgreSQL, the AgentMail adapter over an in-memory stand-in, no network): staff connect a new client's mailbox account
with an API key and create a shared and a dedicated mailbox; the client's owner sees the connection and mailboxes; the
key is never returned; a wrong key, non-staff and another client are refused. Loopback only. Exit code 1 on a failure.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t07_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

KEY = "am_test_STAFF-ENTERED-KEY-0001"


def main() -> int:
    staff, a, owner = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.TEST_EMAILS[0], two.NEW_OWNER_EMAIL)
    )
    code, made = call("/api/v1/admin/tenants", staff, {"name": "Check client", "owner_user_id": str(two.NEW_OWNER), "status": "active", "token_limit": None}, method="POST", base=API)  # fmt: skip
    tenant = made.get("tenant_id", "")
    check("staff create a client", code == 201 and tenant != "", (code, made))
    admin, workspace = f"/api/v1/admin/tenants/{tenant}", f"/api/v1/client/tenants/{tenant}"
    body = {"connector_id": "agentmail", "label": "Front desk", "api_key": KEY}
    check("an owner cannot connect through the staff route", call(f"{admin}/connections", owner, body, method="POST", base=API)[0] == 403)  # fmt: skip
    check("a bad body is refused: 422", call(f"{admin}/connections", staff, {"label": "x"}, method="POST", base=API)[0] == 422)  # fmt: skip
    code, refused = call(f"{admin}/connections", staff, {**body, "api_key": "wrong-key-0000000"}, method="POST", base=API)  # fmt: skip
    check("a key the provider refuses is refused and stores nothing", code >= 400 and call(f"{workspace}/connections", owner, base=API)[1] == [], (code, refused))  # fmt: skip
    code, connected = call(f"{admin}/connections", staff, body, method="POST", base=API)
    connection = connected.get("connection_id", "") if code == 201 else ""
    check("staff connect the account: 201", code == 201 and connection != "", (code, connected))
    check("the key is not in the response", KEY not in str(connected))
    code, listed = call(f"{workspace}/connections", owner, base=API)
    mine = next((c for c in listed if c.get("id") == connection), {}) if code == 200 else {}
    check("the owner sees the connection, active, created by staff", mine.get("status") == "active" and mine.get("label") == "Front desk" and KEY not in str(listed), mine)  # fmt: skip
    check("another client's owner cannot see it", all(c.get("id") != connection for c in call(f"/api/v1/client/tenants/{two.TENANT_B}/connections", sign_in(two.TEST_EMAILS[1]), base=API)[1]))  # fmt: skip
    channel_body = {
        "connection_id": connection,
        "username": "frontdesk",
        "display_name": "Front desk",
    }
    check("an owner cannot use the staff mailbox route", call(f"{admin}/channels", owner, channel_body, method="POST", base=API)[0] == 403)  # fmt: skip
    check("a shared mailbox cannot be allowed to send: 409", call(f"{admin}/channels", staff, {**channel_body, "can_send": True}, method="POST", base=API)[0] == 409)  # fmt: skip
    code, shared = call(f"{admin}/channels", staff, channel_body, method="POST", base=API)
    check("staff create a shared mailbox: 201 and its address", code == 201 and shared.get("address") == "frontdesk@fake-mail.test", (code, shared))  # fmt: skip
    code, spec = call(
        f"{admin}/agents",
        staff,
        {"name": "Mailer", "instructions": "Handle mail."},
        method="POST",
        base=API,
    )
    agent = spec.get("agent_id", "")
    code, dedicated = call(f"{admin}/channels", staff, {**channel_body, "username": "mailer", "display_name": "Mailer", "agent_id": agent, "can_send": True}, method="POST", base=API)  # fmt: skip
    check("staff create a mailbox dedicated to an agent, allowed to send", code == 201 and dedicated.get("address") == "mailer@fake-mail.test", (code, dedicated))  # fmt: skip
    code, channels = call(f"{workspace}/channels", owner, base=API)
    addresses = sorted(c.get("address") for c in channels) if code == 200 else []
    check("the owner sees both mailboxes", addresses == ["frontdesk@fake-mail.test", "mailer@fake-mail.test"], (code, addresses))  # fmt: skip
    code, assigned = call(
        f"{workspace}/channels/{dedicated.get('channel_id')}/assignments", owner, base=API
    )
    check("the dedicated mailbox is assigned to that agent with send allowed", code == 200 and [(x.get("agent_id"), x.get("can_send")) for x in assigned] == [(agent, True)], (code, assigned))  # fmt: skip
    check("an unknown agent is refused", call(f"{admin}/channels", staff, {**channel_body, "username": "ghost", "agent_id": "00000000-0000-4000-8000-000000000001"}, method="POST", base=API)[0] in (409, 422))  # fmt: skip
    check("the key appears nowhere in what the owner reads", KEY not in str(channels) and KEY not in str(call(f"{workspace}/connections/{connection}/events", owner, base=API)[1]))  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
