# ruff: noqa: E501
r"""S5-T09 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in --fake-mail``, real PostgreSQL,
in-memory mail stand-in, no network): staff switch a client's mailbox feature off and cap its agents; the client's OWN API
refuses with a fixed code; turning them back on lets the same requests through; another client is unaffected; non-staff
cannot set them. Loopback only. Exit code 1 on a failure.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t09_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

KEY = "am_test_STAFF-ENTERED-KEY-0004"


def main() -> int:
    staff, owner, a_owner = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.NEW_OWNER_EMAIL, two.TEST_EMAILS[1])
    )
    code, made = call("/api/v1/admin/tenants", staff, {"name": "Check client", "owner_user_id": str(two.NEW_OWNER), "status": "active", "token_limit": None}, method="POST", base=API)  # fmt: skip
    tenant = made.get("tenant_id", "")
    check("staff create a client", code == 201 and tenant != "", (code, made))
    admin, workspace = f"/api/v1/admin/tenants/{tenant}", f"/api/v1/client/tenants/{tenant}"
    _, connected = call(f"{admin}/connections", staff, {"connector_id": "agentmail", "label": "Desk", "api_key": KEY}, method="POST", base=API)  # fmt: skip
    connection = connected.get("connection_id", "")

    def box(name: str) -> tuple[int, dict]:  # type: ignore[type-arg]
        body = {"connection_id": connection, "username": name, "display_name": name}
        return call(f"{workspace}/channels", owner, body, method="POST", base=API)

    def agent(name: str) -> tuple[int, dict]:  # type: ignore[type-arg]
        return call(f"{workspace}/agents", owner, {"name": name, "instructions": "Work."}, method="POST", base=API)  # fmt: skip

    url = f"{admin}/entitlements"
    check("an owner cannot set entitlements", call(url, owner, {"mailboxes_enabled": False}, method="PUT", base=API)[0] == 403)  # fmt: skip
    check("a bad body is refused: 422", call(url, staff, {"max_agents": 1}, method="PUT", base=API)[0] == 422)  # fmt: skip
    check("with no plan set the owner may make a mailbox", box("before")[0] == 201)
    check("staff switch mailboxes off: 204", call(url, staff, {"mailboxes_enabled": False}, method="PUT", base=API)[0] == 204)  # fmt: skip
    code, refused = box("after")
    check("the owner's mailbox request is refused: 403 mailboxes_not_enabled", code == 403 and refused.get("detail") == "mailboxes_not_enabled", (code, refused))  # fmt: skip
    check("agents are not affected", agent("Free one")[0] == 201)
    check("staff switch mailboxes on again: 204", call(url, staff, {"mailboxes_enabled": True}, method="PUT", base=API)[0] == 204)  # fmt: skip
    check("the same mailbox request now succeeds", box("after")[0] == 201)
    _, count = call(f"{workspace}/agents", owner, base=API)
    active = len([x for x in count if x.get("lifecycle") == "active"])
    check("staff cap the agents at the current number: 204", call(url, staff, {"mailboxes_enabled": True, "max_agents": active}, method="PUT", base=API)[0] == 204)  # fmt: skip
    code, refused = agent("One too many")
    check("the next agent is refused: 403 agent_limit_reached", code == 403 and refused.get("detail") == "agent_limit_reached", (code, refused))  # fmt: skip
    check("staff raise the cap by one: 204", call(url, staff, {"mailboxes_enabled": True, "max_agents": active + 1}, method="PUT", base=API)[0] == 204)  # fmt: skip
    check("one more agent fits", agent("Fits")[0] == 201)
    check("and then the cap holds again", agent("Over")[0] == 403)
    check("staff remove the limit: 204", call(url, staff, {"mailboxes_enabled": True}, method="PUT", base=API)[0] == 204)  # fmt: skip
    check("no limit: an agent is made", agent("Free again")[0] == 201)
    check("another client is unaffected", call(f"/api/v1/client/tenants/{two.TENANT_B}/agents", a_owner, {"name": "Other", "instructions": "Work."}, method="POST", base=API)[0] == 201)  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
