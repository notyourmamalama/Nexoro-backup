# ruff: noqa: E501
r"""S5-T10 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in --fake-mail``, real
PostgreSQL, loopback): a client's owner makes tasks that really fail in the worker (a model that is not allowed, a step
kind the worker does not run); staff read the client's overview and the failed task's trace. Only metadata reaches
staff: none of the client's words. Non-staff and the other client's owner are refused. Exit code 1 on a failure.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t10_check.py"""

import time

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

MARK = "PRIVATE-WORDS-5T10"


def main() -> int:
    staff, owner, other = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.TEST_EMAILS[0], two.TEST_EMAILS[1])
    )
    tenant = str(stack.TENANT)
    admin = f"/api/v1/admin/tenants/{tenant}"
    agent = next(a["id"] for a in call("/agents", owner)[1] if a["name"] == "Operations Agent")
    made = {}
    for label, step in (("model", {"model": {"model": "no-such-model", "prompt": MARK}}), ("step", {"tool": {"name": "x", "arguments": {"k": MARK}}})):  # fmt: skip
        code, task = call("/tasks", owner, {"title": f"{MARK} {label}", "description": MARK, "agent_id": agent, "max_attempts": 1, "steps": [{"title": MARK, "input": step}]})  # fmt: skip
        check(f"the owner makes the '{label}' task", code == 201, (code, task))
        made[label] = task.get("id", "")
    for task in made.values():
        for _ in range(40):
            if call(f"/tasks/{task}", owner)[1].get("status") in ("failed", "completed"):
                break
            time.sleep(1)
    failed = made["model"]
    code, seen = call(f"{admin}/monitoring?window=50", staff, base=API)
    check("staff read the overview: 200", code == 200, (code, seen))
    check("the overview lists the failed task with its error code", any(t["id"] == failed and t["status"] == "failed" and t["error_code"] == "model_not_allowed" for t in seen.get("recent", [])), seen.get("recent"))  # fmt: skip
    check("the queue and errors count the failures", seen.get("queue", {}).get("failed", 0) >= 2 and seen.get("errors", {}).get("model_not_allowed", 0) >= 1, (seen.get("queue"), seen.get("errors")))  # fmt: skip
    check(
        "the agent is listed",
        any(a["id"] == agent for a in seen.get("agents", [])),
        seen.get("agents"),
    )
    check("the window limits the list", len(call(f"{admin}/monitoring?window=1", staff, base=API)[1].get("recent", [])) == 1)  # fmt: skip
    code, trace = call(f"{admin}/tasks/{failed}", staff, base=API)
    check("staff read the failed task's trace: 200, failed, with its code", code == 200 and trace.get("task", {}).get("status") == "failed" and trace["task"].get("error_code") == "model_not_allowed", (code, trace))  # fmt: skip
    check("the trace has its steps and events", len(trace.get("steps", [])) >= 1 and any(e.get("type") == "task.created" for e in trace.get("events", [])), trace)  # fmt: skip
    check("none of the client's words reach staff", MARK not in str(seen) + str(trace) and "no-such-model" not in str(trace))  # fmt: skip
    check("an unknown task is refused", call(f"{admin}/tasks/00000000-0000-4000-8000-000000000001", staff, base=API)[0] in (404, 409, 422))  # fmt: skip
    check("a window of 0 or 101 is refused: 422", all(call(f"{admin}/monitoring?window={w}", staff, base=API)[0] == 422 for w in (0, 101)))  # fmt: skip
    check("the owner is refused on the staff routes: 403", call(f"{admin}/monitoring", owner, base=API)[0] == 403 and call(f"{admin}/tasks/{failed}", owner, base=API)[0] == 403)  # fmt: skip
    check(
        "another client's owner is refused: 403",
        call(f"{admin}/monitoring", other, base=API)[0] == 403,
    )
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
