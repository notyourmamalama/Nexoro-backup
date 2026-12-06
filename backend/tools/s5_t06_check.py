# ruff: noqa: E501
r"""S5-T06 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL): the owner
makes a skill (the skill belongs to the client); staff assign one version of it to an agent and the tool it grants
appears in the agent's own skill list; assigning twice, a disabled or another client's skill, and non-staff are
refused; staff remove it and the tool is gone. Loopback only. Exit code 1 if any check failed.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t06_check.py"""

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s5_t11_check import TENANT, make_agent
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

SHAPE = {"type": "object"}


def skill(token: str, name: str, tools: list[str], base: str = TENANT) -> str:
    body = {"name": name, "instructions": "Do the thing.", "required_tools": [{"name": t} for t in tools], "input_schema": SHAPE, "output_schema": SHAPE}  # fmt: skip
    code, made = call(f"{base}/skills", token, body, method="POST", base=API)
    if code != 201:
        raise SystemExit(f"could not create the skill: {code} {made}")
    return str(made["id"])


def tools_of(token: str, agent: str) -> list[str]:
    code, listed = call(f"{TENANT}/agents/{agent}/skills", token, base=API)
    return sorted(
        t["name"] for s in (listed if code == 200 else []) for t in s["skill"]["required_tools"]
    )


def main() -> int:
    staff, a, b = (sign_in(e) for e in (two.STAFF_EMAIL, *two.TEST_EMAILS))
    agent = make_agent(a, "skill-target")
    mine = skill(a, "Searcher", ["web.search"])
    off = skill(a, "Disabled", ["db.read"])
    call(f"{TENANT}/skills/{off}", a, {"enabled": False}, method="PATCH", base=API)
    theirs = skill(b, "Theirs", ["web.search"], base=f"/api/v1/client/tenants/{two.TENANT_B}")
    url = f"/api/v1/admin/tenants/{stack.TENANT}/agents/{agent}/skills"
    body = {"skill_id": mine, "version": 1}
    check("the agent starts with no tools", tools_of(a, agent) == [])
    check(
        "an owner cannot assign through the staff route",
        call(url, a, body, method="POST", base=API)[0] == 403,
    )
    check(
        "a bad body is refused: 422",
        call(url, staff, {"skill_id": mine}, method="POST", base=API)[0] == 422,
    )
    code, made = call(url, staff, body, method="POST", base=API)
    check(
        "staff assign the skill: 201 and the tool it grants",
        code == 201 and made == {"tools": ["web.search"]},
        (code, made),
    )
    check(
        "the tool appears in the agent's own skill list",
        tools_of(a, agent) == ["web.search"],
        tools_of(a, agent),
    )
    check(
        "a second assignment of the same skill is refused: 409",
        call(url, staff, {**body, "version": 1}, method="POST", base=API)[0] == 409,
    )
    check(
        "an unknown version is refused",
        call(url, staff, {"skill_id": off, "version": 9}, method="POST", base=API)[0] in (409, 422),
    )
    check(
        "a disabled skill is refused",
        call(url, staff, {"skill_id": off, "version": 1}, method="POST", base=API)[0] in (409, 422),
    )
    check(
        "another client's skill is refused",
        call(url, staff, {"skill_id": theirs, "version": 1}, method="POST", base=API)[0]
        in (409, 422),
    )
    check(
        "the other client's owner cannot see the agent's skills",
        call(f"{TENANT}/agents/{agent}/skills", b, base=API)[0] in (403, 404),
    )
    check(
        "an owner cannot remove through the staff route",
        call(f"{url}/{mine}", a, method="DELETE", base=API)[0] == 403,
    )
    check(
        "staff remove the skill: 204",
        call(f"{url}/{mine}", staff, method="DELETE", base=API)[0] == 204,
    )
    check("the tool is gone", tools_of(a, agent) == [])
    check(
        "removing it again is refused",
        call(f"{url}/{mine}", staff, method="DELETE", base=API)[0] in (409, 422),
    )
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
