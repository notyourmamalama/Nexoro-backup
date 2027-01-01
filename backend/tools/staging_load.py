# ruff: noqa: T201, E501 - a command-line tool
"""S8-T08 step 2: several clients' tasks at once on hosted staging. No model, no email, no tool call.

    python -m tools.staging_load run    --run A --workers 1 --api https://<staging api> --state <file>
    python -m tools.staging_load run    --run B --workers 2 --api https://<staging api> --state <file>
    python -m tools.staging_load finish --api https://<staging api> --state <file>

``run`` creates 5 test clients the first time (their ids go into the state file), queues 4 tasks for
each through the API, then watches the staging database READ-ONLY and prints PASS or FAIL per rule.
A task's steps are ``proposal`` steps: the worker stores a short note marked with its client and task.
The first step only gives the others something to cite, so the platform refuses its note on purpose.
``check --run A --workers 1`` only watches and judges again, for example after a lost connection.
``finish`` suspends the test clients; nothing can delete a client yet.

You sign in as the platform admin, with the 6-digit code, at hidden prompts. No password, key or token is printed or kept.
"""

import argparse
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from pathlib import Path
from typing import Any

import httpx
import psycopg

from app.core.env_files import BACKEND_DIR
from app.db.guard import KNOWN_STAGING_PROJECT_REFS, require_staging_database
from app.db.inspection import connection_kwargs
from tools.staging_smoke import SmokeError, Transport, _expect, check_url, http

CLIENTS, TASKS, NOTES = 5, 4, 3
STALL_SECONDS = 180.0
_MARK = re.compile(r"\[load ([A-Z]) c(\d+) t(\d+) n(\d+)\]")
Connection = psycopg.Connection[Any]


def connect() -> Connection:
    """Staging, read-only: every read is its own READ ONLY transaction (``_read``)."""
    conn = psycopg.connect(**connection_kwargs(require_staging_database(), BACKEND_DIR))
    conn.autocommit = True
    conn.read_only = True
    return conn


def _read(conn: Connection, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with conn.transaction():
        return conn.execute(sql.encode(), params).fetchall()


def sign_in(post: Callable[..., httpx.Response] = httpx.post) -> tuple[str, str]:
    """(token, user id) of the platform admin on staging."""
    (ref,) = KNOWN_STAGING_PROJECT_REFS
    key = getpass("Publishable key of the STAGING project (hidden): ")
    email = input("Platform admin email: ")
    reply = post(
        f"https://{ref}.supabase.co/auth/v1/token?grant_type=password",
        headers={"apikey": key.strip()},
        json={"email": email.strip(), "password": getpass("Password (hidden): ")},
        timeout=30,
    )
    if reply.status_code != 200:
        raise SmokeError(f"sign-in refused: HTTP {reply.status_code}")
    body = reply.json()
    token, user = body["access_token"], body["user"]
    ready = [f["id"] for f in user.get("factors") or [] if f["status"] == "verified"]
    if not ready:
        raise SmokeError("this admin has no sign-in code yet: set it up at /login/studio first")
    base = f"https://{ref}.supabase.co/auth/v1/factors/{ready[0]}"
    headers = {"apikey": key.strip(), "Authorization": f"Bearer {token}"}
    asked = post(f"{base}/challenge", headers=headers, json={}, timeout=30)
    if asked.status_code != 200:
        raise SmokeError(f"code request refused: HTTP {asked.status_code}")
    code = {"challenge_id": asked.json()["id"], "code": getpass("6-digit code (hidden): ").strip()}
    done = post(f"{base}/verify", headers=headers, json=code, timeout=30)
    if done.status_code != 200:
        raise SmokeError(f"code refused: HTTP {done.status_code}")
    return done.json()["access_token"], user["id"]


def wake(base: str, call: Transport, sleep: Callable[[float], None] = time.sleep) -> None:
    """The free API sleeps when idle and needs up to a minute or two to answer."""
    for _ in range(12):
        try:
            if call(base, "GET", "/health", "")[0] == 200:
                return
        except SmokeError:
            pass
        sleep(10)
    raise SmokeError("the API did not wake up")


def ensure_clients(base: str, token: str, owner: str, call: Transport, state: Path) -> list[Any]:
    clients = json.loads(state.read_text("utf-8")) if state.exists() else []
    while len(clients) < CLIENTS:
        status, made = call(
            base,
            "POST",
            "/api/v1/admin/tenants",
            token,
            {"owner_user_id": owner, "name": "Load test"},
        )
        _expect(status, 201, "create a test client")
        clients.append({"tenant": made["tenant_id"]})
        state.write_text(json.dumps(clients), "utf-8")  # at once: a client is never made twice
    for client in clients:
        if "agent" not in client:
            path = f"/api/v1/client/tenants/{client['tenant']}/agents"
            status, agents = call(base, "GET", path, token)
            _expect(status, 200, "read the Lead Agent")
            client["agent"] = agents[0]["id"]
            state.write_text(json.dumps(clients), "utf-8")
    return list(clients)


def queue_tasks(base: str, token: str, run: str, clients: list[Any], call: Transport) -> None:
    def one_client(number: int) -> None:
        client = clients[number - 1]
        for task in range(1, TASKS + 1):
            steps = [
                {
                    "title": f"note {note}",
                    "input": {
                        "proposal": {
                            "kind": "learning",
                            "key": f"load-{run.lower()}-t{task}-n{note}",
                            "content": f"Synthetic note [load {run} c{number} t{task} n{note}]",
                            "evidence": ["step:#1" if note else "task:none"],
                        }
                    },
                }
                for note in range(NOTES + 1)
            ]
            body = {
                "title": f"load {run} c{number} t{task}",
                "agent_id": client["agent"],
                "idempotency_key": f"load-{run}-c{number}-t{task}",
                "steps": steps,
            }
            path = f"/api/v1/client/tenants/{client['tenant']}/tasks"
            _expect(call(base, "POST", path, token, body)[0], 201, "queue a task")

    with ThreadPoolExecutor(CLIENTS) as pool:  # all clients at the same time
        list(pool.map(one_client, range(1, len(clients) + 1)))


def _tasks(conn: Connection, run: str) -> list[tuple[Any, ...]]:
    return _read(
        conn,
        "SELECT id, tenant_id::text, status, attempts, claimed_by, created_at, started_at, "
        "completed_at FROM nexoro.tasks WHERE idempotency_key LIKE %s",
        [f"load-{run}-%"],
    )


def watch(conn: Connection, run: str, *, poll: float = 3.0, stall: float = STALL_SECONDS) -> int:
    """Until every task has ended, one has failed, or nothing changes. Returns the most connections
    the application held at once."""
    most, seen, changed = 0, "", time.monotonic()
    while True:
        tasks = _tasks(conn, run)
        sql = "SELECT count(*) FROM pg_stat_activity WHERE usename = 'nexoro_app'"
        most_now = int(_read(conn, sql)[0][0])
        most = max(most, most_now)
        now = " ".join(
            f"{status}={n}" for status, n in sorted(Counter(t[2] for t in tasks).items())
        )
        if now != seen:
            seen, changed = now, time.monotonic()
            print(f"  {now}", flush=True)
        if any(t[2] in ("failed", "cancelled") for t in tasks):
            print("stopped watching: a task did not complete")
            return most
        if len(tasks) == CLIENTS * TASKS and all(t[2] == "completed" for t in tasks):
            return most
        if time.monotonic() - changed > stall:
            print(f"stopped watching: nothing changed for {stall:.0f} s")
            return most
        time.sleep(poll)


def judge(conn: Connection, run: str, clients: list[Any], workers: int, most: int) -> bool:
    """Every rule of the plan, from the database's own rows."""
    tasks = _tasks(conn, run)
    owner = {str(number): c["tenant"] for number, c in enumerate(clients, start=1)}
    ids = [t[0] for t in tasks]
    runs = _read(
        conn,
        "SELECT worker, count(*) FROM nexoro.sandbox_executions WHERE task_id = ANY(%s) "
        "GROUP BY worker",
        [ids],
    )
    # every client's notes, not only the test clients': a note in the wrong place must show
    notes = _read(
        conn,
        "SELECT tenant_id::text, content FROM nexoro.memories WHERE content LIKE %s",
        [f"%[load {run} c%"],
    )
    marks = Counter(
        (tenant, *found.groups()) for tenant, text in notes if (found := _MARK.search(text))
    )
    expected = {
        (owner[str(c)], run, str(c), str(t), str(n))
        for c in range(1, CLIENTS + 1)
        for t in range(1, TASKS + 1)
        for n in range(1, NOTES + 1)
    }
    total = CLIENTS * TASKS
    done = sum(t[2] == "completed" for t in tasks)
    rules = [
        ("every task completed", done == total == len(tasks), f"{done} of {total}"),
        ("one attempt each", all(t[3] == 1 for t in tasks), ""),
        ("no claim left", all(t[4] is None for t in tasks), ""),
        ("each task ran once", sum(n for _, n in runs) == total, f"{sum(n for _, n in runs)} runs"),
        ("each note once, in its own client",
         set(marks) == expected and set(marks.values()) == {1},
         f"{sum(marks.values())} of {len(expected)}"),
        ("all workers took part", len(runs) == workers, f"runs per worker {[n for _, n in runs]}"),
    ]  # fmt: skip
    for name, ok, detail in rules:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}{f' ({detail})' if detail else ''}")
    if done == total == len(tasks):
        first, last = min(t[5] for t in tasks), max(t[7] for t in tasks)
        waits = max((t[6] - t[5]).total_seconds() for t in tasks)
        work = sorted((t[7] - t[6]).total_seconds() for t in tasks)
        print(
            f"total {(last - first).total_seconds():.0f} s, longest wait {waits:.0f} s, "
            f"one task {work[0]:.0f} to {work[-1]:.0f} s, most app connections {most}"
        )
    return all(ok for _, ok, _ in rules)


def suspend(base: str, token: str, clients: list[Any], call: Transport) -> None:
    for client in clients:
        status, _ = call(
            base, "POST", f"/api/v1/admin/tenants/{client['tenant']}/status", token,
            {"status": "suspended", "reason": "S8-T08 load test finished"},
        )  # fmt: skip
        _expect(status, 204, "suspend a test client")
    print(f"{len(clients)} test clients suspended")


def main() -> int:
    parser = argparse.ArgumentParser(description="S8-T08 load run on staging")
    parser.add_argument("step", choices=("run", "check", "finish"))
    parser.add_argument("--api", default="")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--run", default="A")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    try:
        if not re.fullmatch("[A-Z]", args.run):
            raise SmokeError("--run is one capital letter")
        if args.step != "run" and not args.state.exists():
            raise SmokeError("the state file is missing (to finish: suspend the clients in Studio)")
        if args.step == "run":
            with connect() as conn:
                waiting = "SELECT count(*) FROM nexoro.tasks WHERE status IN ('queued', 'running')"
                if _read(conn, waiting)[0][0]:
                    raise SmokeError("refused: staging already has waiting or running tasks")
                if _tasks(conn, args.run):
                    raise SmokeError(
                        f"refused: run {args.run} was used before; take the next letter"
                    )
        if args.step != "check":
            base = check_url(args.api)
            token, owner = sign_in()
            wake(base, http)
            if args.step == "finish":
                suspend(base, token, json.loads(args.state.read_text("utf-8")), http)
                return 0
            clients = ensure_clients(base, token, owner, http, args.state)
            print(f"{len(clients)} test clients ready; queueing {CLIENTS * TASKS} tasks")
            queue_tasks(base, token, args.run, clients, http)
        clients = json.loads(args.state.read_text("utf-8"))
        with connect() as conn:
            most = watch(conn, args.run)
            passed = judge(conn, args.run, clients, args.workers, most)
        print("RESULT:", "PASS" if passed else "FAIL")
        return 0 if passed else 1
    except SmokeError as refused:
        print(f"STOPPED: {refused}")
    except (psycopg.Error, httpx.HTTPError) as error:
        print(f"STOPPED: {type(error).__name__}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
