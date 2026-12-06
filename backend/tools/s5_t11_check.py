# ruff: noqa: E501
r"""S5-T11 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in --delay 4``, real PostgreSQL,
scripted model, no network): staff stop ALL execution while a task runs, new work waits, the running task ends with its
own code, the resume restores work; then one agent is stopped while another keeps working. Loopback only. Exit code 1 if
any check failed. Run it on a stack whose dispatcher is running (it is part of the stack).

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t11_check.py"""

import time
from typing import Any

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s5_t01_check import API, status
from tools.s6_t07_dry_run import FAILED, call, check, sign_in, wait

ADMIN = f"{API}/api/v1/admin"
TENANT = f"/api/v1/client/tenants/{stack.TENANT}"
HOLD_SECONDS = 12  # how long a refused claim is watched (several dispatcher passes)


def post(path: str, token: str, body: dict[str, Any]) -> int:
    return call(path, token, body, method="POST", base=API)[0]


def make_agent(token: str, name: str) -> str:
    code, agent = call(f"{TENANT}/agents", token, {"name": name, "instructions": "Answer briefly.", "tier": "nano"}, base=API)  # fmt: skip
    if code != 201:
        raise SystemExit(f"could not create the agent: {code} {agent}")
    return str(agent["id"])


def make_task(token: str, agent: str, steps: int, title: str) -> str:
    body = {"title": title, "agent_id": agent, "steps": [{"title": f"s{i}", "input": {"model": {"model": "nano", "prompt": f"{title} {i}", "max_tokens": 50}}} for i in range(steps)]}  # fmt: skip
    code, task = call(f"{TENANT}/tasks", token, body, method="POST", base=API)
    if code != 201:
        raise SystemExit(f"could not create the task: {code} {task}")
    return str(task["id"])


def get(token: str, task: str) -> dict[str, Any]:
    return dict(call(f"{TENANT}/tasks/{task}", token, base=API)[1])


def state(token: str) -> object:
    return call("/api/v1/admin/execution", token, base=API)[1]


def stays_queued(token: str, task: str) -> bool:
    end = time.monotonic() + HOLD_SECONDS
    while time.monotonic() < end:
        if get(token, task)["status"] != "queued":
            return False
        time.sleep(1)
    return True


def main() -> int:
    staff, a, b = (sign_in(e) for e in (two.STAFF_EMAIL, *two.TEST_EMAILS))
    reason = {"stopped": True, "reason": "s5-t11 check"}
    check("a client owner cannot read or change the stop", status(f"{ADMIN}/execution", a) == 403 and post("/api/v1/admin/execution/stop", a, reason) == 403 and post("/api/v1/admin/execution/stop", b, reason) == 403)  # fmt: skip
    check("a stop without a reason is refused: 422", post("/api/v1/admin/execution/stop", staff, {"stopped": True}) == 422)  # fmt: skip
    check("before: execution is running", state(staff) == {"stopped": False}, state(staff))
    x, y = make_agent(a, "stop-x"), make_agent(a, "stop-y")

    long_task = make_task(a, x, 4, "long")
    check("a task is running", bool(wait(lambda: get(a, long_task)["status"] == "running", 60)))
    check(
        "staff stop ALL execution: 204", post("/api/v1/admin/execution/stop", staff, reason) == 204
    )
    check("the state says stopped", state(staff) == {"stopped": True}, state(staff))
    ended = wait(lambda: get(a, long_task)["status"] in ("failed", "completed"), 60)
    now = get(a, long_task)
    check("the running task stopped at a boundary with its own code", ended and now["status"] == "failed" and now.get("error_code") == "execution_stopped", now)  # fmt: skip
    waiting = make_task(a, y, 1, "waits")
    check("new work is not claimed while stopped", stays_queued(a, waiting))
    check(
        "staff resume: 204",
        post(
            "/api/v1/admin/execution/stop", staff, {"stopped": False, "reason": "s5-t11 check done"}
        )
        == 204,
    )
    check("the state says running", state(staff) == {"stopped": False}, state(staff))
    check("the waiting task now runs to completion", bool(wait(lambda: get(a, waiting)["status"] == "completed", 90)), get(a, waiting)["status"])  # fmt: skip
    check("the stopped task was not retried", get(a, long_task)["status"] == "failed" and get(a, long_task).get("error_code") == "execution_stopped")  # fmt: skip

    check(
        "staff stop ONE agent: 204",
        post(f"/api/v1/admin/tenants/{stack.TENANT}/agents/{x}/stop", staff, reason) == 204,
    )
    held, free = make_task(a, x, 1, "held"), make_task(a, y, 1, "free")
    check("the other agent keeps working", bool(wait(lambda: get(a, free)["status"] == "completed", 90)), get(a, free)["status"])  # fmt: skip
    check("the stopped agent's task waits", stays_queued(a, held))
    check("staff resume the agent: 204", post(f"/api/v1/admin/tenants/{stack.TENANT}/agents/{x}/stop", staff, {"stopped": False, "reason": "s5-t11 check done"}) == 204)  # fmt: skip
    check("its task now runs to completion", bool(wait(lambda: get(a, held)["status"] == "completed", 90)), get(a, held)["status"])  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
