# ruff: noqa: E501, S101
"""S4-T12: ONE bounded live run of the email-draft workflow on the LOCAL dev stack (nothing hosted).

    preflight   read-only SQL only: the ledger, the tasks, the events. No network.
    run         ONE sync (POST .../sync), ONE assign, wait for the worker, then read everything back, including
                ONE read-only thread read and ONE read-only ``mail.sent`` events read at the provider. It never
                retries, never sends, never reconciles, and stops at the first unexpected result.
                Needs NEXORO_S4T12_APPROVED=1, a dev stack started with ``--model nim`` and the guard
                (NEXORO_S4T12_GUARD=<log>, see ``tools/s4_t12_guard.py``), and the owner's new test email in the mailbox.

The model call and the create-draft request are made by the stack's own worker (production path); this
script only drives the two owner actions through the real API and verifies the stored result. The provider
key is opened in memory for the two verification reads and is never printed or stored. Evidence is written to
docs/evidence and never overwrites a file."""

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import psycopg

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # `app` and `tools` when run as a script

DB = {"host": "127.0.0.1", "user": "postgres", "dbname": "nexoro_it"}
API, AUTH = "http://127.0.0.1:8000", "http://127.0.0.1:8001"
PROVIDER = "https://api.agent-identity.dev/v1"
TENANT = "0980e9ee-c80d-58a4-9e12-7d183223270c"
SEND_TOOL, DRAFT_TOOL = "agentidentity.send_message", "agentidentity.create_draft"
MAX_GETS, OUTPUT_CEILING = 14, 3000  # = tools/s4_t12_guard.py
EVIDENCE = Path(__file__).resolve().parents[2] / "docs" / "evidence"
WAIT_SECONDS = 150
KNOWN_GOOD = {  # the state Gate 0 found; the run refuses to start from anything else
    "draft": "01a225f6-e3a9-7b06-8a00-22f571a88ddc",
    "event": "0d022950-a28b-4f62-a326-6e5ec35e7bb5",
    "task": "4d76d28d-b442-47f4-aa37-14b8da36249a",
}


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


def rows(conn: psycopg.Connection[Any], sql: str, *args: Any) -> list[dict[str, Any]]:
    cur = conn.execute(sql, args)
    names = [d.name for d in cur.description or []]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def connect(port: int) -> psycopg.Connection[Any]:
    conn = psycopg.connect(
        host=DB["host"], user=DB["user"], dbname=DB["dbname"], port=port, autocommit=True
    )
    conn.execute(
        "SET default_transaction_read_only = on"
    )  # this script never writes to the database
    return conn


def counts(conn: psycopg.Connection[Any]) -> dict[str, int]:
    out = {}
    for name, sql in {
        "tasks": "select count(*) from nexoro.tasks",
        "events": "select count(*) from nexoro.channel_events",
        "drafts": "select count(*) from nexoro.channel_drafts",
        "usage": "select count(*) from nexoro.usage_records",
        "executions": "select count(*) from nexoro.tool_executions",
        "uncertain": "select count(*) from nexoro.channel_drafts where state in ('uncertain','creating')",
        "sends": "select count(*) from nexoro.tool_executions where tool_id = 'agentidentity.send_message'",
    }.items():
        out[name] = int(rows(conn, sql)[0]["count"])
    return out


def preflight(conn: psycopg.Connection[Any]) -> list[Check]:
    [led] = rows(
        conn,
        "select * from nexoro.channel_drafts where provider_draft_id = %s",
        KNOWN_GOOD["draft"],
    ) or [{}]
    replay = rows(conn, "select status from nexoro.tasks where id::text like %s", "908af995%")
    c = counts(conn)
    return [
        Check(
            "historic draft row is created and linked to its event and task",
            led.get("state") == "created"
            and str(led.get("event_id")) == KNOWN_GOOD["event"]
            and str(led.get("task_id")) == KNOWN_GOOD["task"],
            f"state={led.get('state')} source={led.get('source')}",
        ),
        Check("replayed task 908af995 is terminal", [r["status"] for r in replay] == ["completed"]),
        Check("zero uncertain or creating ledger rows", c["uncertain"] == 0, str(c["uncertain"])),
        Check("no send execution has ever been recorded", c["sends"] == 0, str(c["sends"])),
    ]


def guard_summary(path: Path) -> dict[str, Any]:
    """What the in-process guards recorded: every provider HTTP request (method, path, status), the thread
    read-states, every inference (model, tokens) and any trip. Empty if the guard is not installed."""
    out: dict[str, Any] = {
        "installed": False,
        "http": [],
        "list_states": [],
        "thread_states": [],
        "models": [],
        "trips": [],
    }
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        row = json.loads(line)
        kind = row.get("kind")
        if kind == "installed":
            out["installed"] = True
        elif kind == "http":
            out["http"].append(row)
        elif kind == "list_state":
            out["list_states"].append(row)
        elif kind == "thread_state":
            out["thread_states"].append(row)
        elif kind == "model":
            out["models"].append(row)
        elif kind == "trip":
            out["trips"].append(row["why"])
    out["gets"] = sum(1 for r in out["http"] if r["method"] == "GET")
    out["posts"] = [r for r in out["http"] if r["method"] == "POST"]
    return out


def read_state(guard: dict[str, Any], verify: dict[str, Any], message_id: str) -> dict[str, Any]:
    """The test message's provider-reported state fields at three points: the initial mailbox listing (baseline),
    the sync's own thread read, and the verification read. Only fields the provider returns can be compared; a
    point that does not show the message or any state field is reported unobservable, never guessed."""

    def find(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
        return next((m for m in messages if m.get("id") == message_id), None)

    listing = find([m for s in guard["list_states"] for m in s["messages"]])
    sync_read = find([m for s in guard["thread_states"] for m in s["messages"]])
    verified = find(verify.get("messages", []))
    fields = sorted({k for p in (listing, sync_read) for k in (p or {}) if k != "id"})
    points = {
        "listing": listing,
        "after_sync_thread_read": sync_read,
        "after_verification_read": verified,
    }
    shown = {
        name: {k: p.get(k) for k in fields} if p is not None else None for name, p in points.items()
    }
    seen = [v for v in shown.values() if v is not None]
    return {
        "fields": fields,
        "points": shown,
        "listing_effect_observable": bool(listing)
        and bool(fields),  # False: the list GET's effect on read state is unobservable
        "changed": any(v != seen[0] for v in seen[1:]) if fields else False,
        "observable": bool(fields) and len(seen) >= 2,
    }


def addresses(value: Any) -> list[str]:
    return sorted(
        str(a.get("address", "")).lower() if isinstance(a, dict) else str(a).lower()
        for a in (value or [])
    )


def evaluate(
    snap: dict[str, Any],
    before: dict[str, int],
    after: dict[str, int],
    must: list[str],
    guard: dict[str, Any],
    verify: dict[str, Any],
    new: int = 1,
    new_tasks: int | None = None,
) -> list[Check]:
    """Every acceptance and negative assertion, from stored and provider-returned facts only. Pure: tested offline."""
    task, ledger, ev = snap["task"], snap["ledger"], snap["event"]
    ex = snap["executions"]
    inputs = task.get("input") or {}
    ok_tool = [e for e in ex if e["tool_id"] == DRAFT_TOOL and e["status"] == "succeeded"]
    used = {r["category"]: r for r in snap["usage"]}
    tin, tout = used.get("model_input_tokens"), used.get("model_output_tokens")

    def total(category: str) -> int:  # one usage row per model call: the task's total is their sum
        return sum(int(r["quantity"]) for r in snap["usage"] if r["category"] == category)

    models, posts = guard["models"], guard["posts"]
    done = [m for m in models if "error" not in m]
    thread_msgs = verify.get("messages", [])
    draft = next(
        (m for m in thread_msgs if ledger and m.get("id") == str(ledger["provider_draft_id"])), None
    )
    body = str((draft or {}).get("text_body") or "")
    sent = (posts[0].get("sent") or {}) if len(posts) == 1 else {}
    drafts = [
        m for m in thread_msgs if m.get("direction") == "outbound" and m.get("status") == "draft"
    ]
    sent_out = [
        m for m in thread_msgs if m.get("direction") == "outbound" and m.get("status") != "draft"
    ]
    words = len(body.split())
    return [
        Check(
            f"{new} new event(s) and {new if new_tasks is None else new_tasks} new task(s) against the baseline",
            after["events"] - before["events"] == new
            and after["tasks"] - before["tasks"] == (new if new_tasks is None else new_tasks),
        ),
        Check("task was created pending and unassigned", snap["created_pending"], "by the planner"),
        Check(
            "task idempotency key is email-draft:<event>",
            str(task["idempotency_key"]).startswith(f"email-draft:{ev['id']}"),
        ),
        Check(
            "task input names the event, the intended agent and the nano tier",
            (inputs.get("inbound") or {}).get("event_id") == str(ev["id"])
            and inputs.get("intended_agent_id") == snap["agent_id"]
            and inputs.get("intended_tier") == "nano",
        ),
        Check(
            "task assigned to the intended Research Agent and completed",
            str(task["agent_id"]) == snap["agent_id"] and task["status"] == "completed",
            f"{task['status']} attempts={task['attempts']} err={task['error_code']}",
        ),
        Check(
            "exactly one successful create_draft execution, on this task and agent",
            len(ok_tool) == 1
            and str(ok_tool[0]["task_id"]) == str(task["id"])
            and str(ok_tool[0]["agent_id"]) == snap["agent_id"],
        ),
        Check("no other tool was executed by the task", len(ex) == len(ok_tool)),
        Check(
            "ledger row created by this task and stores the provider draft id",
            ledger is not None
            and ledger["state"] == "created"
            and bool(ledger["provider_draft_id"])
            and ledger["source"] != "reconciled"
            and str(ledger["task_id"]) == str(task["id"]),
            str(ledger and ledger["state"]),
        ),
        Check(
            "ledger links event, channel and agent",
            ledger is not None
            and str(ledger["event_id"]) == str(ev["id"])
            and str(ledger["channel_id"]) == str(ev["channel_id"])
            and str(ledger["agent_id"]) == snap["agent_id"],
        ),
        Check(
            "ledger thread equals the inbound thread",
            ledger is not None and ledger["thread_id"] == ev["thread_id"],
            str(ledger and ledger["thread_id"]),
        ),
        Check(
            "exactly one ledger row exists for this event",
            snap["ledger_rows_for_event"] == 1 and after["drafts"] - before["drafts"] == 1,
        ),
        Check(
            "usage: input and output token rows for this task, tenant and agent",
            tin is not None
            and tout is not None
            and str(tin["tenant_id"]) == TENANT
            and str(tin["task_id"]) == str(task["id"])
            and str(tin["agent_id"]) == snap["agent_id"],
            json.dumps({k: str(v["quantity"]) for k, v in used.items()}),
        ),
        Check(
            "usage provider/model/alias are the real NIM route",
            tin is not None
            and tin["provider"] == "nvidia"
            and bool(tin["resource_id"])
            and (tin["provenance"] or {}).get("alias") == "nano",
            f"{tin and tin['provider']} {tin and tin['resource_id']} {tin and (tin['provenance'] or {}).get('alias')}",
        ),
        Check(
            "guard installed and never tripped",
            guard["installed"] and not guard["trips"],
            "; ".join(guard["trips"]),
        ),
        Check(
            "provider reads by the stack stayed within 14",
            guard["gets"] <= MAX_GETS,
            f"{guard['gets']} GET",
        ),
        Check(
            "only allowed requests: GET reads and exactly one POST /mail/drafts",
            len(posts) == 1
            and posts[0]["path"].endswith("/mail/drafts")
            and posts[0]["status"] in (200, 201)
            and all(r["method"] in ("GET", "POST") for r in guard["http"]),
        ),
        Check(
            "inference count within 3 (2 expected) and none failed",
            1 <= len(done) <= 3 and len(done) == len(models),
            f"{len(done)} calls",
        ),
        Check(
            "aggregate output tokens within the 3,000 ceiling",
            sum(m["output_tokens"] for m in done) <= OUTPUT_CEILING,
            str(sum(m["output_tokens"] for m in done)),
        ),
        Check(
            "provider-reported tokens equal the usage rows and one model id throughout",
            bool(done)
            and tin is not None
            and tout is not None
            and sum(m["input_tokens"] for m in done) == total("model_input_tokens")
            and sum(m["output_tokens"] for m in done) == total("model_output_tokens")
            and {m["model"] for m in done} == {tin["resource_id"]},
            json.dumps([[m["model"], m["input_tokens"], m["output_tokens"]] for m in done]),
        ),
        Check(
            "provider returned the draft in the inbound thread under the ledger's draft id",
            draft is not None and draft.get("thread_id") == ev["thread_id"],
            str(ledger and ledger["provider_draft_id"]),
        ),
        Check(
            "exactly one draft exists in the thread and it is unsent",
            len(drafts) == 1
            and draft is not None
            and draft.get("direction") == "outbound"
            and draft.get("status") == "draft",
        ),
        Check(
            "draft recipient is exactly the stored sender",
            draft is not None
            and addresses(draft.get("to")) == [ev["sender"].lower()]
            and addresses(sent.get("to")) == [ev["sender"].lower()],
        ),
        Check(
            "draft subject is non-empty and answers the inbound subject",
            draft is not None
            and bool(str(draft.get("subject") or "").strip())
            and ev["subject"].strip().lower() in str(draft.get("subject")).lower(),
            str(draft and draft.get("subject")),
        ),
        Check(
            "reply target as sent to the provider equals the stored message id",
            sent.get("in_reply_to_message_id") == ev["message_id"],
            str(sent.get("in_reply_to_message_id")),
        ),
        Check(
            "draft body read back from the provider equals the body that was sent",
            bool(body) and hashlib.sha256(body.encode()).hexdigest() == sent.get("text_sha256"),
            f"{len(body)} chars; an unreadable body leaves content UNPROVEN",
        ),
        Check(
            "draft body is a real reply: long enough and mentions every required fact",
            words >= 15 and all(m.lower() in body.lower() for m in must),
            f"{words} words; required: {', '.join(must)}",
        ),
        Check(
            "no outbound message in the thread other than drafts (nothing was sent)", not sent_out
        ),
        Check("zero send executions", after["sends"] == before["sends"]),
        Check("no uncertain or creating ledger row", after["uncertain"] == 0),
        Check(
            "no other task or event changed",
            after["tasks"] - before["tasks"] == (new if new_tasks is None else new_tasks)
            and after["events"] - before["events"] == new,
        ),
        Check(
            "only the expected executions were added",
            after["executions"] - before["executions"] == len(ex),
        ),
    ]


def snapshot(
    conn: psycopg.Connection[Any], event: dict[str, Any], agent_id: str, task_id: Any
) -> dict[str, Any]:
    [task] = rows(conn, "select * from nexoro.tasks where id = %s", task_id)
    steps = rows(
        conn,
        "select output from nexoro.task_steps where task_id = %s order by step_order",
        task["id"],
    )
    ledger = rows(conn, "select * from nexoro.channel_drafts where event_id = %s", event["id"])
    return {
        "event": event,
        "task": task,
        "agent_id": agent_id,
        "created_pending": True,
        "step_output": steps[0]["output"] if steps else None,
        "executions": rows(
            conn, "select * from nexoro.tool_executions where task_id = %s", task["id"]
        ),
        "usage": rows(conn, "select * from nexoro.usage_records where task_id = %s", task["id"]),
        "ledger": ledger[0] if ledger else None,
        "ledger_rows_for_event": len(ledger),
        "reservations": rows(
            conn, "select * from nexoro.token_reservations where task_id = %s", task["id"]
        ),
    }


def stack_uses_nim() -> bool:
    import subprocess

    out = subprocess.run(
        ["wmic", "process", "where", "name like '%python%'", "get", "CommandLine"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return any("dev_stack.py" in line and "--model nim" in line for line in out.splitlines())


def provider_key(conn: psycopg.Connection[Any], channel: dict[str, Any]) -> str:
    """The channel's Agent Identity key, opened IN MEMORY with the dev stack's own credential key. Never printed."""
    from app.connectors.crypto import CredentialCipher, CredentialKey, SealedSecret
    from tools.dev_stack import CREDENTIAL_KEY_ID, CREDENTIAL_SECRET

    [cred] = rows(
        conn,
        "select * from nexoro.connection_credentials where connection_id = %s",
        channel["connection_id"],
    )
    raw = CredentialCipher(CredentialKey(CREDENTIAL_KEY_ID, CREDENTIAL_SECRET)).open(
        SealedSecret(cred["key_id"], bytes(cred["nonce"]), bytes(cred["ciphertext"])),
        purpose="connection",
        tenant_id=channel["tenant_id"],
        record_id=str(channel["connection_id"]),
    )
    return str(json.loads(raw)["access_token"])


def provider_read(key: str, path: str, params: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """ONE read-only GET. No retry; a failure is returned, not repeated."""
    try:
        r = httpx.get(
            PROVIDER + path,
            params=params,
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
                "User-Agent": "Nexoro-s4t12-verify",
            },
            timeout=30,
            follow_redirects=False,
        )
    except httpx.HTTPError:
        return 0, {}  # no answer: reported as unobservable, never repeated
    try:
        body = r.json()
    except ValueError:
        body = {}
    return r.status_code, body if isinstance(body, dict) else {}


def write(stem: str, data: dict[str, Any], checks: list[Check]) -> tuple[Path, Path]:
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    name = f"{stem}-{day}"
    while (EVIDENCE / f"{name}.md").exists() or (EVIDENCE / f"{name}.json").exists():
        name = f"{stem}-{day}-{datetime.now(UTC).strftime('%H%M%S')}"
    js, md = EVIDENCE / f"{name}.json", EVIDENCE / f"{name}.md"
    js.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    lines = [
        f"# {data.get('title', 'S4-T12 live run')} - {day}",
        "",
        data.get(
            "summary",
            "Local dev stack, real NVIDIA NIM through the production worker, one real mailbox draft. Nothing sent.",
        ),
        "",
        "## Checks",
        "",
    ]
    lines += [
        f"- {'PASS' if c.ok else 'FAIL'} - {c.name}" + (f" ({c.detail})" if c.detail else "")
        for c in checks
    ]
    lines += ["", "## Provider requests", "", json.dumps(data.get("provider_requests"), indent=2)]
    if "read_state" in data:
        lines += [
            "",
            "## Read state of the test message",
            "",
            json.dumps(data["read_state"], indent=2, default=str),
        ]
    lines += ["", "Full structured evidence: `" + js.name + "`"]
    md.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    return md, js


def fresh_spec(
    old: dict[str, Any], steps: list[dict[str, Any]], event_id: str, suffix: str
) -> dict[str, Any]:
    """An exact copy of a spent draft task under a new idempotency key: the same pending, unassigned shape the
    planner makes (no agent, no skill), one attempt only (a failure is reported, never repeated)."""
    return {
        "title": old["title"],
        "description": old["description"],
        "input": old["input"],
        "priority": old["priority"],
        "max_attempts": 1,
        "idempotency_key": f"email-draft:{event_id}:{suffix}",
        "tool_scope": old["tool_scope"],
        "steps": [{"title": st["title"], "input": st["input"]} for st in steps],
    }


def run(args: argparse.Namespace) -> int:
    conn = connect(args.port)
    gate = preflight(conn)
    log = Path(args.guard_log)
    start = guard_summary(log)
    if (
        not all(c.ok for c in gate)
        or os.environ.get("NEXORO_S4T12_APPROVED") != "1"
        or not stack_uses_nim()
        or not start["installed"]
        or start["trips"]
        or ((start["posts"] or start["models"]) and not args.verify_task)
        or (
            start["http"]
            if (not args.resume_task or args.fresh_from_task) and not args.verify_task
            else start["gets"] > MAX_GETS
        )
    ):
        print(
            "REFUSED: preflight, approval, NIM stack or a fresh guard log is missing",
            [c for c in gate if not c.ok],
            {k: start[k] for k in ("installed",)},
        )
        return 2
    before = json.loads(args.before_json) if args.before_json else counts(conn)
    known = {str(r["id"]) for r in rows(conn, "select id from nexoro.channel_events")}
    [agent] = rows(conn, "select id from nexoro.agents where name = 'Research Agent'")
    [chan] = rows(conn, "select * from nexoro.channels where provider = 'agentidentity'")
    http = httpx.Client(timeout=90)
    token = http.post(f"{AUTH}/token", json={}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    base = f"{API}/api/v1/client/tenants/{TENANT}"
    if (
        args.resume_task or args.fresh_from_task or args.verify_task
    ):  # the ONE sync already ran (and stopped the first attempt): it is NOT repeated
        found = rows(conn, "select * from nexoro.channel_events where id = %s", args.resume_event)
        event = found[0] if found else {}
        if (
            len(found) != 1
            or args.sender.lower() not in str(event["sender"]).lower()
            or not all(m.lower() in str(event["subject"]).lower() for m in args.must_mention)
        ):
            print("ABORT: the named event is not the one from the owner with the required fact")
            return 3
        if (
            args.fresh_from_task
        ):  # the old task's idempotency key is spent: an exact COPY under a new key
            [old] = rows(conn, "select * from nexoro.tasks where id = %s", args.fresh_from_task)
            steps = rows(
                conn,
                "select title, input from nexoro.task_steps where task_id = %s order by step_order",
                old["id"],
            )
            if (
                old["status"] != "failed"
                or old["idempotency_key"] != f"email-draft:{event['id']}"
                or counts(conn)["drafts"] != 1
                or not steps
            ):
                print("ABORT: the source task is not the failed draft task of this event")
                return 3
            spec = fresh_spec(old, steps, str(event["id"]), args.fresh_suffix)
            made = http.post(f"{base}/tasks", headers=headers, json=spec)
            print("fresh task", made.status_code)
            if made.status_code != 201:
                print("ABORT: the fresh task was not created", made.text[:200])
                return 3
            args.resume_task = made.json()["id"]
        if (
            args.verify_task
        ):  # the run already happened: only READ it back (no create, no assign, no wait)
            args.resume_task = args.verify_task
        task_rows = rows(
            conn,
            "select id, status, agent_id from nexoro.tasks where id = %s and idempotency_key like %s",
            args.resume_task,
            f"email-draft:{event['id']}%",
        )
    else:
        sync = http.post(
            f"{base}/channels/{chan['id']}/sync", headers=headers
        )  # the ONE sync: never repeated
        after_sync = guard_summary(log)
        print(
            "sync",
            sync.status_code,
            sync.text[:300],
            "GETs",
            after_sync["gets"],
            "trips",
            after_sync["trips"],
        )
        new = [
            r
            for r in rows(conn, "select * from nexoro.channel_events order by created_at")
            if str(r["id"]) not in known
        ]
        if (
            after_sync["trips"]
            or after_sync["gets"] > MAX_GETS
            or after_sync["posts"]
            or sync.status_code != 200
            or len(new) != 1
            or args.sender.lower() not in str(new[0]["sender"]).lower()
        ):
            print(
                "ABORT after sync: guard trips/GETs/posts or not exactly one new event",
                after_sync["trips"],
                after_sync["gets"],
                len(new),
            )
            return 3
        event = new[0]
        task_rows = rows(
            conn,
            "select id, status, agent_id from nexoro.tasks where idempotency_key = %s",
            f"email-draft:{event['id']}",
        )
    pending = (
        len(task_rows) == 1
        and task_rows[0]["status"] == "pending"
        and task_rows[0]["agent_id"] is None
    )
    if (
        args.verify_task
    ):  # created pending and unassigned, then assigned: read from the task's own event trail
        trail = rows(
            conn,
            "select type, agent_id from nexoro.task_events where task_id = %s order by seq",
            task_rows[0]["id"],
        )
        pending = (
            len(trail) >= 2
            and (trail[0]["type"], trail[0]["agent_id"]) == ("task.created", None)
            and trail[1]["type"] == "task.assigned"
        )
    stray_before = (
        rows(conn, "select id, status, agent_id from nexoro.tasks where id = %s", args.stray_task)
        if args.stray_task
        else []
    )
    if not pending or (
        args.stray_task
        and not (
            len(stray_before) == 1
            and stray_before[0]["status"] == "pending"
            and stray_before[0]["agent_id"] is None
        )
    ):
        print(
            "ABORT: the target (and stray) task is not exactly one pending, unassigned task",
            task_rows,
            stray_before,
        )
        return 4
    status = "completed"
    if not args.verify_task:
        assign = http.post(
            f"{base}/tasks/{task_rows[0]['id']}/assign",
            headers=headers,
            json={"agent_id": str(agent["id"])},
        )
        print("assign", assign.status_code)
        if assign.status_code != 200:
            print("ABORT: assign refused", assign.text[:200])
            return 5
        deadline, status = time.time() + WAIT_SECONDS, "pending"
        while time.time() < deadline and status not in ("completed", "failed", "cancelled", "dead"):
            time.sleep(2)
            status = rows(
                conn, "select status from nexoro.tasks where id = %s", task_rows[0]["id"]
            )[0]["status"]
    snap = snapshot(conn, event, str(agent["id"]), task_rows[0]["id"])
    status = snap["task"]["status"]
    snap["created_pending"] = pending
    guard = guard_summary(log)
    verify: dict[str, Any] = {}
    sent_events: dict[str, Any] = {}
    ledger = snap["ledger"]
    if (
        status == "completed"
        and ledger
        and ledger["state"] == "created"
        and ledger["provider_draft_id"]
        and not guard["trips"]
    ):
        reused = (
            json.loads(Path(args.reuse_reads).read_text(encoding="utf-8"))
            if args.reuse_reads
            else None
        )
        key = "" if reused else provider_key(conn, chan)
        code, verify = (
            (reused["verification_thread"].get("http_status"), reused["verification_thread"])
            if reused
            else provider_read(
                key,
                f"/identities/{quote(chan['external_id'], safe='')}/mail/threads/{quote(event['thread_id'], safe='')}",
                {"mark_read": "false"},
            )
        )  # the ONE verification read
        verify["http_status"] = code
        code, sent_events = (
            (reused["sent_events"].get("http_status"), reused["sent_events"])
            if reused
            else provider_read(key, "/events", {"types": "mail.sent", "limit": "50"})
        )  # the ONE sent-events read
        sent_events["http_status"] = code
        del key
    after = counts(conn)
    checks = evaluate(
        snap,
        before,
        after,
        args.must_mention,
        guard,
        verify,
        new=0 if args.resume_task else 1,
        new_tasks=1 if (args.fresh_from_task or args.verify_task) else None,
    )
    if args.stray_task:
        stray_after = rows(
            conn, "select id, status, agent_id from nexoro.tasks where id = %s", args.stray_task
        )
        checks.append(
            Check(
                "the stray email's task is untouched: still pending and unassigned",
                stray_after == stray_before,
                str(stray_after[0]["status"]) if stray_after else "missing",
            )
        )
    sent_items = [
        e
        for e in sent_events.get("items", [])
        if isinstance(e, dict) and e.get("identity_id") == chan["external_id"]
    ]
    observable = sent_events.get("http_status") == 200
    checks.append(
        Check(
            "provider reports no mail.sent event for this mailbox (unobservable if the filter is unsupported)",
            not (observable and sent_items),
            f"http {sent_events.get('http_status')}; {len(sent_items)} events; {'observed' if observable else 'UNOBSERVABLE, not retried'}",
        )
    )
    prior = guard_summary(Path(args.prior_guard_log)) if args.prior_guard_log else guard
    state = read_state(
        {
            "list_states": prior["list_states"] + guard["list_states"],
            "thread_states": prior["thread_states"] + guard["thread_states"],
        },
        verify,
        event["message_id"],
    )
    data = {
        "kind": "s4-t12-live",
        "at": datetime.now(UTC).isoformat(),
        "before": before,
        "after": after,
        "event": event,
        "snapshot": snap,
        "guard": guard,
        "verification_thread": verify,
        "sent_events": sent_events,
        "sent_events_observable": observable,
        "read_state": state,
        "provider_requests": {
            "stack_gets": guard["gets"],
            "stack_posts": [p["path"] for p in guard["posts"]],
            "inference_calls": len(guard["models"]),
            "driver_reads": ["thread (mark_read=false)", "events?types=mail.sent"],
            "sync_posts": 0 if args.resume_task else 1,
            "earlier_sync_gets": prior["gets"] if args.prior_guard_log else None,
            "assign_posts": 1,
        },
        "checks": [c.__dict__ for c in checks],
        "preflight": [c.__dict__ for c in gate],
    }
    md, js = write("s4-t12", data, checks)
    for c in checks:
        print("PASS" if c.ok else "FAIL", c.name, c.detail)
    print("read state:", state)
    print("evidence:", md, js)
    return 0 if all(c.ok for c in checks) else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("preflight", "run"))
    p.add_argument("--port", type=int, default=64116)
    p.add_argument("--sender", default="", help="the owner's address that sent the test email")
    p.add_argument(
        "--must-mention",
        action="append",
        default=[],
        help="a fact from the email the draft body must contain (repeatable)",
    )
    p.add_argument("--resume-event", default="", help="skip the sync: the already-stored event id")
    p.add_argument(
        "--resume-task", default="", help="skip the sync: its already-planned pending task id"
    )
    p.add_argument(
        "--fresh-from-task",
        default="",
        help="with --resume-event: copy this FAILED task under a new key and run the copy",
    )
    p.add_argument(
        "--verify-task",
        default="",
        help="read back an already-run fresh task (with --resume-event): no create, assign or wait",
    )
    p.add_argument(
        "--reuse-reads",
        default="",
        help="re-evaluate from the provider reads saved in this evidence file: no new provider request",
    )
    p.add_argument(
        "--before-json", default="", help="the before-state counts captured before that run"
    )
    p.add_argument("--fresh-suffix", default="r2", help="the new idempotency-key suffix")
    p.add_argument(
        "--prior-guard-log", default="", help="the earlier guard log that holds the sync's reads"
    )
    p.add_argument("--stray-task", default="", help="a pending task that must stay untouched")
    p.add_argument(
        "--guard-log", default="", help="the NEXORO_S4T12_GUARD file the stack was started with"
    )
    args = p.parse_args()
    if args.mode == "preflight":
        checks = preflight(connect(args.port))
        for c in checks:
            print("PASS" if c.ok else "FAIL", c.name, c.detail)
        print("counts", counts(connect(args.port)))
        return 0 if all(c.ok for c in checks) else 1
    if not args.sender or not args.must_mention or not args.guard_log:
        sys.exit("run needs --sender, --guard-log and at least one --must-mention")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
