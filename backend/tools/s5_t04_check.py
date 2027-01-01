# ruff: noqa: E501
r"""S5-T04 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL): staff add
a specialist to a client; it is published, reports to that client's Lead, and only that client sees it. Non-staff are
refused and a bad body is refused. Loopback only; nothing is sent. Exit code 1 if any check failed.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t04_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in


def main() -> int:
    staff, a, owner = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.TEST_EMAILS[0], two.NEW_OWNER_EMAIL)
    )
    body = {
        "name": "Check client",
        "owner_user_id": str(two.NEW_OWNER),
        "status": "active",
        "token_limit": None,
    }
    code, made = call("/api/v1/admin/tenants", staff, base=API, method="POST", body=body)
    check("staff create a client: 201", code == 201 and "tenant_id" in made, (code, made))
    tenant = made.get("tenant_id", "")
    url = f"/api/v1/admin/tenants/{tenant}/agents"
    workspace = f"/api/v1/client/tenants/{tenant}"
    code, agents = call(f"{workspace}/agents", owner, base=API)
    lead = agents[0] if code == 200 and agents else {}
    spec = {"name": "Researcher", "description": "Finds facts", "instructions": "Look things up.", "tier": "boss", "role": "research"}  # fmt: skip
    check("a client member cannot add one", call(url, owner, base=API, method="POST", body=spec)[0] == 403)  # fmt: skip
    check("another client's member cannot add one", call(url, a, base=API, method="POST", body=spec)[0] == 403)  # fmt: skip
    check("a bad body is refused: 422", call(url, staff, base=API, method="POST", body={"name": "x"})[0] == 422)  # fmt: skip
    check("a named Lead is refused: 422", call(url, staff, base=API, method="POST", body={**spec, "parent_agent_id": lead.get("id")})[0] == 422)  # fmt: skip
    code, added = call(url, staff, base=API, method="POST", body=spec)
    check(
        "staff add a specialist: 201 and its id", code == 201 and "agent_id" in added, (code, added)
    )
    agent = added.get("agent_id", "")
    code, listed = call(f"{workspace}/agents", owner, base=API)
    check("the owner now sees two agents", code == 200 and len(listed) == 2, (code, len(listed) if code == 200 else listed))  # fmt: skip
    mine = next((x for x in listed if x.get("id") == agent), {}) if code == 200 else {}
    check("it reports to the Lead, is not a coordinator, enabled, active", mine.get("parent_agent_id") == lead.get("id") and mine.get("coordinator") is False and mine.get("enabled") is True and mine.get("lifecycle") == "active", mine)  # fmt: skip
    check("its name, role and description are as given", (mine.get("name"), mine.get("role"), mine.get("description")) == ("Researcher", "research", "Finds facts"), mine)  # fmt: skip
    code, current = call(f"{workspace}/agents/{agent}/versions/current", owner, base=API)
    check("version 1 is published at the chosen tier", code == 200 and current.get("version") == 1 and current.get("tier") == "boss", (code, current))  # fmt: skip
    check("another client cannot see it", call(f"{workspace}/agents/{agent}", a, base=API)[0] in (403, 404))  # fmt: skip
    check("staff have no standing in the client's workspace", call(f"{workspace}/agents", staff, base=API)[0] in (403, 404))  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
