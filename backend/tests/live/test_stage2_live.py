# ruff: noqa: E501, S101, F811
"""LIVE Stage 2 validation: ONE bounded NVIDIA NIM session through the PRODUCTION worker composition
(``build_runtime``: dispatcher, task runner, escalation policy, token reservations, the real ``ModelGateway``
and the real NVIDIA adapter) on a DISPOSABLE local PostgreSQL. No E2B, no browser, no mailbox, no tools.

SKIPPED unless NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1 are set in your own shell.

The session (planned: 3 paid provider calls; hard ceiling 4):

  1. a NANO-tier agent's task at alias ``nano``                      -> real call 1 (route ``s2-nano``)
  2. a BOSS-tier agent's task at alias ``boss``                      -> real call 2 (route ``s2-boss``)
  3. a NANO-tier agent's task at alias ``nano`` whose nano route is made to fail TWICE without any provider
     call (two attempts: the first is the ordinary retry, the second is the failure that qualifies under the
     real policy: ``failure_after_attempts=2``, retryable ``provider_unavailable``); the real escalation policy
     then creates a child task for the WORKER-tier agent, which makes real call 3 (route ``s2-worker``).

The injected failures sit behind the real gateway and policy and cost nothing. This validates policy-controlled
escalation with real worker inference, NOT recovery from an actual NVIDIA outage.

Hard limits, enforced at the provider boundary and by the tenant token budget (not merely observed):
the 5th paid request is refused; no further paid call is made after ANY real failure; output is capped at 512
tokens per call (the route cap); the total of reported tokens is capped at 4,000. Nothing here retries a real
failure. Evidence: a Markdown report and a JSON file in ``docs/evidence`` (never overwritten: a timestamp is
added if the file exists).

    pytest tests/live/test_stage2_live.py -s"""

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.execution.runtime import build_runtime
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelError, ModelProvider, ModelRequest, ModelResponse
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from app.tasks.models import TaskCreate
from app.usage.budgets import BudgetScope
from app.worker import Worker
from tests.live.test_browser_agent_live import nim_ready
from tests.pg_support import Member, principal_of, rows, scalar
from tests.test_pg_integration import Stack, _worker_env, pg_cluster, stack  # noqa: F401 - the fixtures
from tests.test_pg_usage_api import production_client

TIERS = ("nano", "worker", "boss")
PLANNED_CALLS, MAX_CALLS, MAX_OUTPUT_TOKENS, TOKEN_CAP, INJECTED_FAILURES = 3, 4, 512, 4000, 2
PROMPT = "Reply with exactly one word: READY. Do not use any tool."
KEY_VARIABLE = "NVIDIA_API_KEY"
EVIDENCE_DIR = Path(__file__).resolve().parents[3] / "docs" / "evidence"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Session:
    """Everything the provider boundary knows: the hard ceilings, the injected failures and what happened."""

    max_calls: int = MAX_CALLS
    token_cap: int = TOKEN_CAP
    inject_nano: int = 0  # nano requests still to fail WITHOUT reaching the provider
    stopped: bool = False  # set by the first real failure: no further paid request, ever
    calls: list[dict[str, Any]] = field(
        default_factory=list
    )  # requests that reached the real provider
    injected: list[dict[str, Any]] = field(default_factory=list)
    refused: list[dict[str, Any]] = field(default_factory=list)  # blocked by OUR ceilings

    def tokens(self) -> int:
        return sum(
            int(c.get("input_tokens", 0)) + int(c.get("output_tokens", 0)) for c in self.calls
        )


def stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class RouteProvider:
    """One per tier route (``s2-nano`` ...): the real provider behind the hard limits and, for the nano route
    only, the injected failures. It sees what the GATEWAY sends it, so it is the true provider boundary."""

    def __init__(self, route: str, real: ModelProvider, session: Session) -> None:
        self.name, self._real, self._s = route, real, session

    def complete(self, request: ModelRequest) -> ModelResponse:
        s = self._s
        if self.name == "s2-nano" and s.inject_nano > 0:
            s.inject_nano -= 1
            s.injected.append(
                {
                    "at": stamp(),
                    "route": self.name,
                    "code": "provider_unavailable",
                    "retryable": True,
                }
            )
            raise ModelError("provider_unavailable", retryable=True)  # nothing was sent anywhere
        for why, hit in (
            ("session_stopped", s.stopped),
            ("call_ceiling", len(s.calls) >= s.max_calls),
            ("token_cap", s.tokens() >= s.token_cap),
            ("per_call_cap", request.max_tokens > MAX_OUTPUT_TOKENS),
        ):
            if hit:
                s.refused.append({"at": stamp(), "route": self.name, "reason": why})
                raise ModelError(why)  # not retryable: the runner must not ask again
        record: dict[str, Any] = {
            "seq": len(s.calls) + 1,
            "at": stamp(),
            "route": self.name,
            "model_id_sent": request.model,
            "max_tokens": request.max_tokens,
            "turns_in_request": len(request.turns),
            "tools_offered": sorted(t.name for t in request.tools),
            "prompt": request.turns[0].text[:300],
        }
        s.calls.append(record)
        began = time.monotonic()
        try:
            reply = self._real.complete(request)
        except ModelError as failed:
            record.update(
                error_code=failed.code,
                retryable=failed.retryable,
                seconds=round(time.monotonic() - began, 3),
            )
            s.stopped = True  # a real failure ends the session: nothing else is sent
            raise
        record.update(
            seconds=round(time.monotonic() - began, 3),
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
            stop_reason=reply.stop_reason,
            response_model=reply.model,
            response_text=reply.text[:300],
            tool_uses=[u.name for u in reply.tool_uses],
        )
        return reply


def real_provider() -> ModelProvider:
    return OpenAICompatibleProvider(
        SecretStr(os.environ[KEY_VARIABLE]), options=request_options(os.environ)
    )


def stage2_env(stack: Stack, svc: Member, worker_agent: UUID, model_id: str) -> dict[str, str]:
    """The worker's environment: three routes, one per tier, each a distinct provider NAME so the evidence shows
    which route served a call; all three point at the SAME model id, as in the current configuration."""
    env = _worker_env(stack.cluster, [svc], [svc], {str(svc.tenant): {"worker": str(worker_agent)}})
    env["NEXORO_MODEL_ROUTES"] = json.dumps(
        {
            t: [
                {
                    "provider": f"s2-{t}",
                    "model": model_id,
                    "tier": t,
                    "max_output_tokens": MAX_OUTPUT_TOKENS,
                }
            ]
            for t in TIERS
        }
    )
    env["NEXORO_PROVIDER_KEY_VARIABLES"] = json.dumps({f"s2-{t}": "S2_PLACEHOLDER" for t in TIERS})
    env["S2_PLACEHOLDER"] = "the-real-key-lives-only-inside-the-real-provider-object"
    return env


def drain(runtime: Any, limit: int = 8) -> int:
    done = 0
    for _ in range(limit):
        if not Worker(runtime.dispatcher, 0.1).run_once():
            break
        done += 1
    return done


def jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def collect(stack: Stack, tenant: UUID, task_ids: list[UUID]) -> dict[str, Any]:
    """The persisted facts, read straight from PostgreSQL (the repository's actual schema)."""
    c = stack.cluster
    usage = rows(
        c,
        "SELECT u.id, u.task_id, u.tenant_id, u.category, u.provider, u.resource_id, u.quantity::int, u.unit, "
        "u.agent_id, u.agent_version, v.tier, u.provenance::text, u.created_at "
        "FROM nexoro.usage_records u JOIN nexoro.agent_versions v "
        "ON (v.agent_id, v.version, v.tenant_id) = (u.agent_id, u.agent_version, u.tenant_id) "
        "WHERE u.task_id = ANY(%s) AND u.category LIKE 'model_%%' ORDER BY u.created_at, u.category",
        [task_ids],
    )
    return {
        "usage_records": [
            {
                "id": r[0],
                "task_id": r[1],
                "tenant_id": r[2],
                "category": r[3],
                "provider": r[4],
                "model_id": r[5],
                "quantity": r[6],
                "unit": r[7],
                "agent_id": r[8],
                "agent_version": r[9],
                "agent_tier": r[10],
                "provenance": json.loads(r[11]),
                "created_at": r[12],
            }
            for r in usage
        ],  # fmt: skip
        "reservations": [
            dict(
                zip(
                    (
                        "task_id",
                        "attempt",
                        "turn",
                        "status",
                        "tokens",
                        "actual_tokens",
                        "platform",
                        "created_at",
                        "settled_at",
                        "release_reason",
                    ),
                    r,
                    strict=True,
                )
            )
            for r in rows(
                c,
                "SELECT task_id, attempt, turn, status, tokens, actual_tokens, platform, created_at, settled_at, release_reason "
                "FROM nexoro.token_reservations WHERE tenant_id = %s ORDER BY created_at",
                [tenant],
            )
        ],
        "tasks": [
            dict(
                zip(
                    (
                        "id",
                        "parent_task_id",
                        "agent_id",
                        "agent_version",
                        "status",
                        "attempts",
                        "max_attempts",
                        "depth",
                        "origin",
                        "error_code",
                    ),
                    r,
                    strict=True,
                )
            )
            for r in rows(
                c,
                "SELECT id, parent_task_id, agent_id, agent_version, status, attempts, max_attempts, depth, origin, error_code "
                "FROM nexoro.tasks WHERE id = ANY(%s) ORDER BY created_at",
                [task_ids],
            )
        ],
        "budget": rows(
            c, "SELECT scope, token_limit FROM nexoro.token_budgets WHERE tenant_id = %s", [tenant]
        ),
    }


@dataclass
class Result:
    checks: list[Check]
    data: dict[str, Any]
    markdown: Path
    json_path: Path


def run_stage2(
    stack: Stack,
    monkeypatch: pytest.MonkeyPatch,
    real: ModelProvider,
    *,
    model_id: str,
    out_dir: Path,
    max_calls: int = MAX_CALLS,
    token_cap: int = TOKEN_CAP,
    tenant_budget: int = TOKEN_CAP,
) -> Result:
    session = Session(max_calls=max_calls, token_cap=token_cap)

    def factory(route: str) -> Callable[[SecretStr], ModelProvider]:
        return lambda key: RouteProvider(route, real, session)

    for tier in TIERS:  # three routes, one provider NAME each, all wrapping the one real provider
        monkeypatch.setitem(SUPPORTED_PROVIDERS, f"s2-{tier}", factory(f"s2-{tier}"))
    svc = stack.member(role="member")
    owner = stack.member(svc.tenant)
    other = stack.member(role="owner")  # another tenant, for isolation
    agents = AgentService(stack.agents)
    made = {
        tier: agents.create(
            principal_of(owner),
            AgentCreate(name=f"stage2-{tier}", instructions="You work. Be brief.", tier=tier),
        ).id
        for tier in TIERS
    }
    stack.usage.set_token_budget(principal_of(owner), BudgetScope.TENANT, None, tenant_budget)
    env = stage2_env(stack, svc, made["worker"], model_id)
    before = {
        "reservations": collect(stack, owner.tenant, [])["reservations"],
        "budget": collect(stack, owner.tenant, [])["budget"],
    }
    runtime = build_runtime(env, stack.cluster.app_engine(), worker="stage2-live")
    task_ids: dict[str, UUID] = {}
    notes: list[str] = []

    def submit(label: str, agent: UUID, alias: str, attempts: int = 2) -> UUID:
        step = {
            "title": "reply",
            "input": {
                "model": {
                    "model": alias,
                    "prompt": PROMPT,
                    "max_tokens": MAX_OUTPUT_TOKENS,
                    "max_turns": 1,
                }
            },
        }
        task = stack.tasks.create(
            principal_of(owner),
            TaskCreate(
                title=f"stage2 {label}", agent_id=agent, steps=[step], max_attempts=attempts
            ),
        )
        task_ids[label] = task.id
        return task.id

    def status(task_id: UUID) -> str:
        return str(
            scalar(stack.cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task_id])
        )

    child_id: UUID | None = None
    try:
        t1 = submit("1-nano", made["nano"], "nano")
        drain(runtime)
        notes.append(f"call 1 task status: {status(t1)}")
        if status(t1) == "completed" and not session.stopped:
            t2 = submit("2-boss", made["boss"], "boss")
            drain(runtime)
            notes.append(f"call 2 task status: {status(t2)}")
            if status(t2) == "completed" and not session.stopped:
                session.inject_nano = INJECTED_FAILURES
                t3 = submit("3-nano-escalation", made["nano"], "nano")
                drain(runtime)  # attempt 1: the injected failure is retried the ordinary way
                notes.append(f"call 3 parent after attempt 1: {status(t3)}")
                with (
                    stack.cluster.admin() as conn
                ):  # the retry backoff on a disposable cluster: open it now
                    conn.execute(
                        "UPDATE nexoro.tasks SET available_at = pg_catalog.now() WHERE id = %s AND status = 'retrying'",
                        [t3],
                    )
                drain(
                    runtime
                )  # attempt 2: the failure qualifies, the real policy escalates, the child runs
                notes.append(f"call 3 parent after attempt 2: {status(t3)}")
                found = rows(
                    stack.cluster, "SELECT id FROM nexoro.tasks WHERE parent_task_id = %s", [t3]
                )
                child_id = found[0][0] if len(found) == 1 else None
                if child_id is not None:
                    task_ids["3b-worker-child"] = child_id
    finally:
        runtime.close()
    ids = list(task_ids.values())
    persisted = collect(stack, owner.tenant, ids)
    escalation = (
        rows(
            stack.cluster,
            "SELECT output->'escalation' FROM nexoro.task_steps WHERE task_id = %s",
            [task_ids["3-nano-escalation"]],
        )
        if "3-nano-escalation" in task_ids
        else []
    )
    client, token, url = production_client(stack, monkeypatch)
    api: dict[str, Any] = {}
    for category in ("model_input_tokens", "model_output_tokens"):
        api[f"summary_{category}"] = client.get(
            url(owner, "summary") + f"?category={category}", headers=token(owner)
        ).json()
    api["records"] = client.get(url(owner, "records") + "?limit=100", headers=token(owner)).json()
    api["other_tenant_summary"] = client.get(
        url(other, "summary") + "?category=model_input_tokens", headers=token(other)
    ).json()
    api["other_tenant_records"] = client.get(
        url(other, "records") + "?limit=100", headers=token(other)
    ).json()
    api["other_reads_this_tenant"] = client.get(
        url(owner, "records"), headers=token(other)
    ).status_code
    api["no_token"] = client.get(url(owner, "records")).status_code

    ok_calls = [c for c in session.calls if "error_code" not in c]
    usage = persisted["usage_records"]
    per_task: dict[str, dict[str, int]] = {}
    for u in usage:
        per_task.setdefault(str(u["task_id"]), {})[u["category"]] = u["quantity"]
    escalation_json = escalation[0][0] if escalation and escalation[0][0] else None
    expected = (
        ("1-nano", "s2-nano", "nano", "nano"),
        ("2-boss", "s2-boss", "boss", "boss"),
        ("3b-worker-child", "s2-worker", "worker", "worker"),
    )
    checks: list[Check] = []
    for seq, (label, provider_name, alias, tier) in enumerate(expected):
        task_id = task_ids.get(label)
        mine = [
            u
            for u in usage
            if task_id is not None
            and u["task_id"] == task_id
            and u["category"] == "model_input_tokens"
        ]
        call = ok_calls[seq] if seq < len(ok_calls) else None
        tokens = per_task.get(str(task_id), {})
        checks.append(
            Check(
                f"call {seq + 1} ({tier}) persisted one usage record on the right task, tenant, tier, route, alias and model",
                bool(
                    call
                    and len(mine) == 1
                    and mine[0]["tenant_id"] == owner.tenant
                    and mine[0]["provider"] == provider_name
                    and mine[0]["agent_tier"] == tier
                    and mine[0]["provenance"].get("alias") == alias
                    and mine[0]["model_id"] == call["response_model"]
                    and tokens.get("model_input_tokens") == call["input_tokens"]
                    and tokens.get("model_output_tokens") == call["output_tokens"]
                ),
                f"task={task_id} route={provider_name}",
            )
        )
    checks += [
        Check("exactly the planned number of paid provider calls", len(session.calls) == PLANNED_CALLS and len(ok_calls) == PLANNED_CALLS, f"calls={len(session.calls)} ceiling={session.max_calls}"),
        Check("no call was refused by the session ceilings and no real call failed", not session.refused and not session.stopped, f"refused={len(session.refused)}"),
        Check("the nano route failed exactly twice WITHOUT a provider call (attempt 1 retried, attempt 2 escalated)", len(session.injected) == INJECTED_FAILURES, f"injected={len(session.injected)}"),
        Check("the escalation was recorded by the real policy as a failure-triggered child for the worker tier",
              bool(escalation_json and escalation_json.get("trigger") == "failure" and escalation_json.get("from_tier") == "nano" and escalation_json.get("to_tier") == "worker" and str(child_id) == escalation_json.get("child_task_id")),
              json.dumps(escalation_json)[:200] if escalation_json else "none"),  # fmt: skip
        Check("every reservation was committed with the actual tokens", bool(persisted["reservations"]) and all(r["status"] == "committed" or r["release_reason"] for r in persisted["reservations"]) and sum(int(r["actual_tokens"] or 0) for r in persisted["reservations"] if r["status"] == "committed") == session.tokens(),
              f"reservations={len(persisted['reservations'])} tokens={session.tokens()}"),  # fmt: skip
        Check("total reported tokens stayed within the cap", 0 < session.tokens() <= session.token_cap, f"tokens={session.tokens()} cap={session.token_cap}"),
        Check("every per-call output stayed within the cap", all(int(c.get("output_tokens", 0)) <= MAX_OUTPUT_TOKENS and c["max_tokens"] <= MAX_OUTPUT_TOKENS for c in session.calls)),
        Check("the API reports the same totals as PostgreSQL", sum(int(Decimal(r["quantity"])) for r in api["summary_model_input_tokens"]) == sum(u["quantity"] for u in usage if u["category"] == "model_input_tokens") and sum(int(Decimal(r["quantity"])) for r in api["summary_model_output_tokens"]) == sum(u["quantity"] for u in usage if u["category"] == "model_output_tokens") and sum(r["records"] for r in api["summary_model_input_tokens"]) == len(ok_calls)),
        Check("the API record ids are the PostgreSQL record ids", {r["id"] for r in api["records"] if r["category"].startswith("model_")} == {str(u["id"]) for u in usage}),
        Check("another tenant sees none of it, and cannot read this tenant", api["other_tenant_summary"] == [] and api["other_tenant_records"] == [] and api["other_reads_this_tenant"] in (403, 404) and api["no_token"] == 401),
    ]  # fmt: skip
    data = {
        "kind": "stage2-live",
        "started": notes and stamp(),
        "model_id": model_id,
        "configuration": {
            "tiers": {
                t: {
                    "alias": t,
                    "route_provider": f"s2-{t}",
                    "model_id": model_id,
                    "route_output_cap": MAX_OUTPUT_TOKENS,
                }
                for t in TIERS
            },
            "escalation_policy": {
                "escalating_tiers": ["nano"],
                "failure_codes": ["rate_limited", "provider_unavailable"],
                "failure_after_attempts": 2,
                "target_worker_agent": str(made["worker"]),
                "note": "policy defaults; only the worker target is configured",
            },
            "limits": {
                "planned_calls": PLANNED_CALLS,
                "max_calls": max_calls,
                "max_output_tokens": MAX_OUTPUT_TOKENS,
                "token_cap": token_cap,
                "tenant_token_budget": tenant_budget,
            },
            "agents": {t: str(a) for t, a in made.items()},
            "tenant": str(owner.tenant),
        },
        "sequence_notes": notes,
        "calls": session.calls,
        "injected_failures": session.injected,
        "refused_by_ceilings": session.refused,
        "total_tokens_reported": session.tokens(),
        "tasks": {label: str(i) for label, i in task_ids.items()},
        "persisted": persisted,
        "before": before,
        "escalation_record": escalation_json,
        "api": api,
        "checks": [c.__dict__ for c in checks],
        "estimated_cost": "not computed: no price book is configured and the provider's price is not established in the repository; the token cap is the enforced bound",
        "not_proven": [
            "different capability per tier (all three routes use the same model id)",
            "recovery from a real NVIDIA outage (the nano failures are injected behind the real gateway and policy)",
            "concurrent budget contention with real calls, load, 429 handling, model-initiated escalation",
        ],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    base = out_dir / f"stage2-live-{day}"
    if base.with_suffix(".md").exists() or base.with_suffix(".json").exists():
        base = out_dir / f"stage2-live-{day}-{datetime.now(UTC).strftime('%H%M%S')}"
    md_path, json_path = base.with_suffix(".md"), base.with_suffix(".json")
    with json_path.open("x", encoding="utf-8") as sink:
        json.dump(jsonable(data), sink, indent=2)
    with md_path.open("x", encoding="utf-8") as sink:
        sink.write(render(jsonable(data)))
    for c in checks:
        print(f"RESULT {'PASS' if c.ok else 'FAIL':5} {c.name} {c.detail}")
    print("STAGE2 EVIDENCE:", md_path, json_path)
    return Result(checks, data, md_path, json_path)


def render(d: dict[str, Any]) -> str:
    """The human-readable trace. Facts only: every number comes from the provider's report or from PostgreSQL."""
    out = [
        "# Stage 2 live validation",
        "",
        f"Model id (all three tiers): `{d['model_id']}`",
        f"Tenant: `{d['configuration']['tenant']}`",
        "",
    ]
    out += [
        "## Limits",
        "",
        "```json",
        json.dumps(d["configuration"]["limits"], indent=2),
        "```",
        "",
        "## Calls that reached the provider",
        "",
    ]
    out += [
        "| # | route | tokens in/out | seconds | stop | response |",
        "|---|---|---|---|---|---|",
    ]
    for c in d["calls"]:
        out.append(
            f"| {c['seq']} | {c['route']} | {c.get('input_tokens', '-')}/{c.get('output_tokens', '-')} | {c.get('seconds', '-')} | {c.get('stop_reason', c.get('error_code', '-'))} | {str(c.get('response_text', ''))[:60]!r} |"
        )
    out += [
        "",
        f"Injected failures (no provider call): {len(d['injected_failures'])}. Refused by our ceilings: {len(d['refused_by_ceilings'])}. Total tokens: {d['total_tokens_reported']}.",
        "",
    ]
    out += [
        "## PostgreSQL usage records",
        "",
        "| task | tier | route | alias | model | category | quantity | record id |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for u in d["persisted"]["usage_records"]:
        out.append(
            f"| {u['task_id']} | {u['agent_tier']} | {u['provider']} | {u['provenance'].get('alias')} | {u['model_id']} | {u['category']} | {u['quantity']} | {u['id']} |"
        )
    out += [
        "",
        "## Reservations",
        "",
        "| task | attempt | turn | status | reserved | actual |",
        "|---|---|---|---|---|---|",
    ]
    for r in d["persisted"]["reservations"]:
        out.append(
            f"| {r['task_id']} | {r['attempt']} | {r['turn']} | {r['status']} | {r['tokens']} | {r['actual_tokens']} |"
        )
    out += [
        "",
        "## Escalation",
        "",
        "```json",
        json.dumps(d["escalation_record"], indent=2),
        "```",
        "",
        "## Checks",
        "",
    ]
    out += [f"- {'PASS' if c['ok'] else 'FAIL'}: {c['name']} {c['detail']}" for c in d["checks"]]
    out += (
        ["", "## Not proven", ""]
        + [f"- {n}" for n in d["not_proven"]]
        + ["", f"Cost: {d['estimated_cost']}", ""]
    )
    return "\n".join(out)


needs_nim = pytest.mark.skipif(
    not nim_ready(os.environ),
    reason="live NIM test: needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1",
)


@needs_nim
@pytest.mark.pgreal
def test_the_stage2_session_runs_once_against_real_nvidia_on_a_disposable_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = os.environ["NEXORO_LIVE_MODEL"].strip()
    result = run_stage2(stack, monkeypatch, real_provider(), model_id=model, out_dir=EVIDENCE_DIR)
    assert [c.name for c in result.checks if not c.ok] == []
