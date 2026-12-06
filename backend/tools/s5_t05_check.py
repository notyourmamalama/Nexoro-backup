# ruff: noqa: E501
r"""S5-T05 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL, scripted
model, no network): staff publish new instructions, tier and token limit for an agent as its next version; the owner
sees the version list and the current one change; a task created afterwards is pinned to the new version and runs; an
agent with a tiny limit cannot run; clearing the limit lets it run again. Non-staff are refused. Loopback only.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t05_check.py"""

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s5_t11_check import TENANT, get, make_agent, make_task
from tools.s6_t07_dry_run import FAILED, call, check, sign_in, wait


def main() -> int:
    staff, a, b = (sign_in(e) for e in (two.STAFF_EMAIL, *two.TEST_EMAILS))
    agent = make_agent(a, "configure-me")
    url = f"/api/v1/admin/tenants/{stack.TENANT}/agents/{agent}/versions"
    body = {"instructions": "Answer in one short line.", "tier": "worker"}
    check("an owner cannot publish through the staff route", call(url, a, body, method="POST", base=API)[0] == 403)  # fmt: skip
    check("a bad body is refused: 422", call(url, staff, {"tier": "worker"}, method="POST", base=API)[0] == 422)  # fmt: skip
    check("limit and clear together are refused: 422", call(url, staff, {**body, "token_limit": 5, "clear_token_limit": True}, method="POST", base=API)[0] == 422)  # fmt: skip
    check("an agent of another workspace is refused", call(f"/api/v1/admin/tenants/{two.TENANT_B}/agents/{agent}/versions", staff, body, method="POST", base=API)[0] == 422)  # fmt: skip
    code, made = call(url, staff, body, method="POST", base=API)
    check("staff publish version 2: 201", code == 201 and made.get("version") == 2, (code, made))
    code, current = call(f"{TENANT}/agents/{agent}/versions/current", a, base=API)
    check("the owner sees version 2 current with the new text and tier", code == 200 and current.get("version") == 2 and current.get("tier") == "worker" and current.get("instructions") == body["instructions"], (code, current))  # fmt: skip
    code, listed = call(f"{TENANT}/agents/{agent}/versions", a, base=API)
    check("version 1 is kept, version 2 is the current one", code == 200 and [(v["version"], v["current"]) for v in listed] == [(1, False), (2, True)], listed)  # fmt: skip
    task = make_task(a, agent, 1, "after-publish")
    check("a new task is pinned to version 2", get(a, task).get("agent_version") == 2, get(a, task))
    check(
        "and it runs to completion", bool(wait(lambda: get(a, task)["status"] == "completed", 90))
    )
    code, made = call(url, staff, {**body, "token_limit": 1}, method="POST", base=API)
    check(
        "staff publish version 3 with a token limit of 1",
        code == 201 and made.get("version") == 3,
        (code, made),
    )
    limited = make_task(a, agent, 1, "limited")
    ended = wait(lambda: get(a, limited)["status"] in ("completed", "failed"), 90)
    now = get(a, limited)
    check(
        "with that limit the task cannot complete", bool(ended) and now["status"] == "failed", now
    )
    print("   limited task:", now.get("status"), now.get("error_code"))
    code, made = call(url, staff, {**body, "clear_token_limit": True}, method="POST", base=API)
    check(
        "staff publish version 4 and clear the limit",
        code == 201 and made.get("version") == 4,
        (code, made),
    )
    freed = make_task(a, agent, 1, "freed")
    check(
        "the task now completes again",
        bool(wait(lambda: get(a, freed)["status"] == "completed", 90)),
    )
    check("another workspace's owner cannot read it", call(f"{TENANT}/agents/{agent}/versions", b, base=API)[0] in (403, 404))  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
