# ruff: noqa: E501, S101
"""S4-T12a: ONE live replay check of the draft ledger on the LOCAL dev stack. Zero NVIDIA, zero mailbox requests.

A second task for the SAME inbound email must replay the stored draft (ledger row ``created``) instead of creating
a new one. The stack must run the SCRIPTED model and the guard with ``NEXORO_S4T12_MAX_GETS=0`` and
``NEXORO_S4T12_MAX_DRAFT_POSTS=0``: any provider request would trip it and be refused before leaving the process.

    preflight   read-only SQL: the ledger row, the draft id, the counts. No network.
    run         create ONE copy of the spent draft task under a new key, assign it, wait, read everything back.
                Needs NEXORO_S4T12_APPROVED=1. Never retries; evidence is written to docs/evidence, never overwritten."""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.s4_t12_live import (  # noqa: E402
    API,
    AUTH,
    DRAFT_TOOL,
    TENANT,
    Check,
    connect,
    counts,
    fresh_spec,
    guard_summary,
    rows,
    write,
)  # fmt: skip

DRAFT_ID = "01a22a7e-301d-7122-b459-24c9c1ae4874"
LEDGER_ID = "595d13ab-0473-4728-abec-afbc3d0d80f6"
EVENT_ID = "657ee68c-56a6-4fa0-8b35-3a9d850fd04e"
SOURCE_TASK = "478c9d61-c4a2-413f-ad8b-c5837617dbd7"  # the original, completed task (never re-run)
STRAY_TASK = "fc8a136b-c21c-4ef3-971c-55774e967a46"
WAIT_SECONDS = 90


def state(conn: Any) -> dict[str, Any]:
    """Everything the replay must leave exactly as it is, plus the counts it may change."""
    [ledger] = rows(conn, "select * from nexoro.channel_drafts where id = %s", LEDGER_ID)
    return {
        "counts": counts(conn),
        "ledger": ledger,
        "nvidia_usage_rows": rows(
            conn, "select count(*) from nexoro.usage_records where provider = 'nvidia'"
        )[0]["count"],
        "source_task": rows(
            conn,
            "select id, status, attempts, updated_at from nexoro.tasks where id = %s",
            SOURCE_TASK,
        )[0],
        "stray_task": rows(
            conn, "select id, status, agent_id from nexoro.tasks where id = %s", STRAY_TASK
        )[0],
    }


def evaluate(
    before: dict[str, Any], after: dict[str, Any], new: dict[str, Any], guard: dict[str, Any]
) -> list[Check]:
    """Pure: the replay verdict from stored facts only (tested offline)."""
    task, ex, usage = new["task"], new["executions"], new["usage"]
    b, a = before["counts"], after["counts"]
    models = [
        u for u in usage if str(u.get("category", "")).startswith("model")
    ]  # not the tool row
    replayed = [e for e in ex if e["tool_id"] == DRAFT_TOOL and e["status"] == "succeeded"]
    return [
        Check(
            "the new task is a second task for the same email, completed on its first attempt",
            str(task["idempotency_key"]).startswith(f"email-draft:{EVENT_ID}:")
            and task["status"] == "completed"
            and task["attempts"] == 1,
            f"{task['status']} attempts={task['attempts']} err={task['error_code']}",
        ),
        Check("it ran as the Research Agent", str(task["agent_id"]) == new["agent_id"]),
        Check(
            "exactly one create_draft execution succeeded for it (the replay) and nothing else ran",
            len(replayed) == 1 and len(ex) == 1 and replayed[0]["output_bytes"] > 0,
        ),
        Check(
            "the ledger row is byte-for-byte unchanged (state, draft id, thread, task, source, updated_at)",
            before["ledger"] == after["ledger"]
            and str(after["ledger"]["provider_draft_id"]) == DRAFT_ID
            and after["ledger"]["state"] == "created",
            f"{after['ledger']['state']} {after['ledger']['provider_draft_id']}",
        ),
        Check(
            "the ledger still names the ORIGINAL task, not the replaying one",
            str(after["ledger"]["task_id"]) == SOURCE_TASK,
        ),
        Check("no new draft row exists", a["drafts"] == b["drafts"]),
        Check(
            "zero provider requests: the guard (limits 0 and 0) saw and refused nothing",
            guard["installed"]
            and not guard["http"]
            and not guard["trips"]
            and guard["gets"] == 0
            and not guard["posts"],
            f"http={len(guard['http'])} trips={guard['trips']}",
        ),
        Check(
            "zero NVIDIA: the scripted model answered and no NVIDIA usage row was added",
            before["nvidia_usage_rows"] == after["nvidia_usage_rows"]
            and bool(models)
            and {u["provider"] for u in models} == {"scripted"},
            f"model rows by provider: {sorted({u['provider'] for u in models})}",
        ),
        Check("zero sends", a["sends"] == b["sends"] == 0),
        Check("no uncertain or creating ledger row", a["uncertain"] == 0),
        Check(
            "exactly one new task and no new event",
            a["tasks"] - b["tasks"] == 1 and a["events"] == b["events"],
        ),
        Check("the original task is untouched", before["source_task"] == after["source_task"]),
        Check(
            "the stray task is untouched: still pending and unassigned",
            before["stray_task"] == after["stray_task"]
            and after["stray_task"]["status"] == "pending",
        ),
    ]


def stack_is_scripted() -> bool:
    import subprocess

    out = subprocess.run(
        ["wmic", "process", "where", "name like '%python%'", "get", "CommandLine"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout  # noqa: S607
    lines = [ln for ln in out.splitlines() if "dev_stack.py" in ln]
    return bool(lines) and not any("--model nim" in ln for ln in lines)


def run(args: argparse.Namespace) -> int:
    conn = connect(args.port)
    log = Path(args.guard_log)
    start = guard_summary(log)
    before = state(conn)
    if (
        os.environ.get("NEXORO_S4T12_APPROVED") != "1"
        or not stack_is_scripted()
        or not start["installed"]
        or start["http"]
        or start["trips"]
        or before["ledger"]["state"] != "created"
        or str(before["ledger"]["provider_draft_id"]) != DRAFT_ID
    ):
        print(
            "REFUSED: approval, a scripted stack with a fresh zero-limit guard, or the created ledger row is missing"
        )
        return 2
    [agent] = rows(conn, "select id from nexoro.agents where name = 'Research Agent'")
    [old] = rows(conn, "select * from nexoro.tasks where id = %s", SOURCE_TASK)
    steps = rows(
        conn,
        "select title, input from nexoro.task_steps where task_id = %s order by step_order",
        SOURCE_TASK,
    )
    http = httpx.Client(timeout=60)
    headers = {
        "Authorization": "Bearer " + http.post(f"{AUTH}/token", json={}).json()["access_token"]
    }
    base = f"{API}/api/v1/client/tenants/{TENANT}"
    made = http.post(
        f"{base}/tasks", headers=headers, json=fresh_spec(old, steps, EVENT_ID, args.suffix)
    )
    print("replay task", made.status_code)
    if made.status_code != 201:
        print("ABORT", made.text[:200])
        return 3
    task_id = made.json()["id"]
    assign = http.post(
        f"{base}/tasks/{task_id}/assign", headers=headers, json={"agent_id": str(agent["id"])}
    )
    print("assign", assign.status_code)
    if assign.status_code != 200:
        print("ABORT", assign.text[:200])
        return 4
    deadline, status = time.time() + WAIT_SECONDS, "pending"
    while time.time() < deadline and status not in ("completed", "failed", "cancelled", "dead"):
        time.sleep(1)
        status = rows(conn, "select status from nexoro.tasks where id = %s", task_id)[0]["status"]
    after = state(conn)
    new = {
        "task": rows(conn, "select * from nexoro.tasks where id = %s", task_id)[0],
        "executions": rows(
            conn, "select * from nexoro.tool_executions where task_id = %s", task_id
        ),
        "usage": rows(conn, "select * from nexoro.usage_records where task_id = %s", task_id),
        "steps": rows(
            conn, "select status, output from nexoro.task_steps where task_id = %s", task_id
        ),
        "agent_id": str(agent["id"]),
    }
    guard = guard_summary(log)
    checks = evaluate(before, after, new, guard)
    data = {
        "kind": "s4-t12a-replay",
        "title": "S4-T12a replay of the created draft",
        "summary": "Local dev stack, scripted model, guard limits 0 and 0: a second task for the same email replays the stored draft. No NVIDIA, no mailbox request, nothing sent.",
        "at": datetime.now(UTC).isoformat(),
        "before": before,
        "after": after,
        "new_task": new,
        "guard": guard,
        "provider_requests": {
            "nvidia": 0,
            "mailbox_gets": len(guard["http"]),
            "draft_posts": len(guard["posts"]),
        },
        "checks": [c.__dict__ for c in checks],
    }
    md, js = write("s4-t12a", data, checks)
    for c in checks:
        print("PASS" if c.ok else "FAIL", c.name, c.detail)
    print("evidence:", md, js)
    return 0 if all(c.ok for c in checks) else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("preflight", "run"))
    p.add_argument("--port", type=int, default=64116)
    p.add_argument("--guard-log", default="")
    p.add_argument("--suffix", default="r3", help="the new idempotency-key suffix")
    args = p.parse_args()
    if args.mode == "preflight":
        s = state(connect(args.port))
        print(
            json.dumps(
                {
                    "ledger": {k: str(v) for k, v in s["ledger"].items()},
                    "counts": s["counts"],
                    "nvidia_usage_rows": s["nvidia_usage_rows"],
                },
                indent=1,
            )
        )
        return 0
    if not args.guard_log:
        sys.exit("run needs --guard-log")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
