# ruff: noqa: E501
r"""S5-T11 check, one agent and one client scopes, against the running local stack
(``NEXORO_WORKER_BACKOFF_SECONDS=1 ... tools/dev_stack_two.py --fake-sign-in --delay 3``; real PostgreSQL, scripted model,
no network). Staff stop ONE agent and then ONE client while a task runs; the running task ends with that scope's code;
other agents and the other workspace keep working; after the resume the stopped task is not retried. Loopback only.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t11_scopes.py"""

import time

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s5_t11_check import get, make_agent, make_task, post, stays_queued
from tools.s6_t07_dry_run import FAILED, call, check, sign_in, wait

ADMIN = "/api/v1/admin/tenants"
B_TASKS = f"/api/v1/client/tenants/{two.TENANT_B}"


def reason(text: str) -> dict[str, object]:
    return {"stopped": True, "reason": text}


def task_in_b(token: str, agent: str) -> str:
    body = {
        "title": "other-workspace",
        "agent_id": agent,
        "steps": [
            {
                "title": "s0",
                "input": {"model": {"model": "nano", "prompt": "other", "max_tokens": 50}},
            }
        ],
    }
    code, task = call(f"{B_TASKS}/tasks", token, body, method="POST", base=API)
    if code != 201:
        raise SystemExit(f"could not create the task in the other workspace: {code} {task}")
    return str(task["id"])


def main() -> int:
    staff, a, b = (sign_in(e) for e in (two.STAFF_EMAIL, *two.TEST_EMAILS))
    x, y = make_agent(a, "scope-x"), make_agent(a, "scope-y")
    code, agent_b = call(f"{B_TASKS}/agents", b, {"name": "b-agent", "instructions": "Answer briefly.", "tier": "nano"}, base=API)  # fmt: skip
    if code != 201:
        raise SystemExit(f"no agent in the other workspace: {code}")

    # ---- one agent
    long_x = make_task(a, x, 4, "long-x")
    check("agent scope: a task of agent x is running", bool(wait(lambda: get(a, long_x)["status"] == "running", 60)))  # fmt: skip
    check("staff stop agent x: 204", post(f"{ADMIN}/{stack.TENANT}/agents/{x}/stop", staff, reason("s5-t11 agent scope stop")) == 204)  # fmt: skip
    now = get(a, long_x)
    check("agent scope: the running task ended failed / agent_stopped", now["status"] == "failed" and now.get("error_code") == "agent_stopped", now)  # fmt: skip
    free_y = make_task(a, y, 1, "free-y")
    check("agent scope: another agent in the same workspace keeps working", bool(wait(lambda: get(a, free_y)["status"] == "completed", 90)))  # fmt: skip
    held_x = make_task(a, x, 1, "held-x")
    check("agent scope: a new task of the stopped agent waits", stays_queued(a, held_x))
    check("staff resume agent x: 204", post(f"{ADMIN}/{stack.TENANT}/agents/{x}/stop", staff, {"stopped": False, "reason": "s5-t11 agent scope resume"}) == 204)  # fmt: skip
    check("agent scope: the waiting task now completes", bool(wait(lambda: get(a, held_x)["status"] == "completed", 90)))  # fmt: skip
    time.sleep(5)
    now = get(a, long_x)
    check("agent scope: the stopped task was NOT retried after the resume", now["status"] == "failed" and now.get("error_code") == "agent_stopped", now)  # fmt: skip

    # ---- one client (workspace)
    long_a = make_task(a, y, 4, "long-a")
    check("client scope: a task is running", bool(wait(lambda: get(a, long_a)["status"] == "running", 60)))  # fmt: skip
    check("staff suspend the client: 204", post(f"{ADMIN}/{stack.TENANT}/status", staff, {"status": "suspended", "reason": "s5-t11 client scope stop"}) == 204)  # fmt: skip
    other = task_in_b(b, str(agent_b["id"]))
    check("client scope: the OTHER workspace keeps working", bool(wait(lambda: call(f"{B_TASKS}/tasks/{other}", b, base=API)[1]["status"] == "completed", 90)))  # fmt: skip
    check("staff resume the client: 204", post(f"{ADMIN}/{stack.TENANT}/status", staff, {"status": "active", "reason": "s5-t11 client scope resume"}) == 204)  # fmt: skip
    now = get(a, long_a)
    check("client scope: the running task ended failed / tenant_suspended", now["status"] == "failed" and now.get("error_code") == "tenant_suspended", now)  # fmt: skip
    after = make_task(a, y, 1, "after-resume")
    check("client scope: new work in the resumed workspace completes", bool(wait(lambda: get(a, after)["status"] == "completed", 90)))  # fmt: skip
    now = get(a, long_a)
    check("client scope: the stopped task was NOT retried after the resume", now["status"] == "failed" and now.get("error_code") == "tenant_suspended", now)  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
