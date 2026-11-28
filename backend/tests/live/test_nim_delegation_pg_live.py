# ruff: noqa: E501, S101, F811
"""LIVE: a REAL NVIDIA NIM model drives the Lead -> specialist -> consolidation workflow through the
production composition (``build_runtime``: dispatcher, task runner, sandbox manager, model GATEWAY and the
Postgres repositories as ``nexoro_app`` under signed tenant contexts) on a disposable LOCAL PostgreSQL.

SKIPPED by default. It makes PAID provider calls, so it runs only when ALL of these are set in your own
shell (nothing here prints a credential):

    NVIDIA_API_KEY
    NEXORO_LIVE_MODEL          the NIM model id used for every tier alias
    NEXORO_LIVE_ALLOW_PAID=1   you accept the model calls below
    NEXORO_LIVE_MAX_CALLS      hard cap on model calls for the session (default 12)
    NEXORO_NVIDIA_OPTIONS      optional, e.g. {"chat_template_kwargs":{"enable_thinking":false}}
    NEXORO_IT_PG_BIN           a local PostgreSQL 17 (initdb, pg_ctl, postgres)

What is real: the model (NIM), the gateway and adapter, the runner, dispatcher, two worker processes'
dispatchers, the sandbox manager, every Postgres repository. What is not: no E2B, no browser, no remote
database. Evidence: one NEW json file in the temp folder per run (no secrets: ids, statuses, latency,
tokens). Run: pytest tests/live/test_nim_delegation_pg_live.py -s"""

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.agents.models import AgentCreate
from app.execution.runtime import build_runtime
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelError, ModelRequest, ModelResponse
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from app.worker import Worker
from tests.conftest import REAL_TEMP
from tests.orchestration_world import LEAD, SPECIALISTS
from tests.pg_support import principal_of, rows
from tests.test_pg_delegation import Team, step_output, tasks_of, worker_of
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    Stack,
    _worker_env,
    pg_cluster,
    stack,
)

KEY_VARIABLE = "NVIDIA_API_KEY"
MODEL = os.environ.get("NEXORO_LIVE_MODEL", "").strip()
MAX_CALLS = int(os.environ.get("NEXORO_LIVE_MAX_CALLS", "12"))
CONFIGURED = bool(
    os.environ.get(KEY_VARIABLE) and MODEL and os.environ.get("NEXORO_LIVE_ALLOW_PAID") == "1"
)

pytestmark = [
    pytest.mark.pgreal,
    pytest.mark.skipif(
        not CONFIGURED,
        reason="live NIM test: needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1",
    ),
]

FACTS = (
    "Acme Bakery was founded in 2015 in Leeds. It runs 3 shops and employs 12 people. "
    "Its specialty is sourdough bread. Its owner is Maria Lopez."
)
REQUEST = (
    "Please prepare a short, structured company profile for Acme Bakery for our sales team. "
    f"Use ONLY these facts, which come from the customer: {FACTS} "
    "Anything not stated here (revenue, customers, competitors) must be marked as not provided."
)


def ascii_(text: str) -> str:
    """A Windows console cannot print every character a model returns (for example a non-breaking hyphen)."""
    return text.encode("ascii", "replace").decode("ascii")


class Meter:
    """A timing and counting proxy around the REAL provider: the gateway, the runner and the adapter are
    untouched. Never holds a key; records only ids, latency, tokens and fixed error codes."""

    def __init__(self, inner: OpenAICompatibleProvider) -> None:
        self.name = "meter"
        self._inner = inner
        self.calls: list[dict[str, Any]] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        if len(self.calls) >= MAX_CALLS:
            raise ModelError("provider_rejected")  # the cap: no more paid calls this session
        first = request.turns[0].text if request.turns else ""
        stage = (
            "consolidation"
            if first.startswith("Work you delegated")
            else "lead"
            if any(t.name == "delegate_task" for t in request.tools)
            else "specialist"
        )
        began = time.monotonic()
        record: dict[str, Any] = {
            "n": len(self.calls) + 1,
            "stage": stage,
            "tenant": str(request.tenant_id),
        }
        try:
            response: ModelResponse = self._inner.complete(request)
        except ModelError as failed:
            record.update(ms=int((time.monotonic() - began) * 1000), error=failed.code)
            self.calls.append(record)
            raise
        record.update(
            ms=int((time.monotonic() - began) * 1000),
            stop=response.stop_reason,
            tools=[u.name for u in response.tool_uses],
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
        self.calls.append(record)
        return response


def real_env(team: Team, stack: Stack) -> dict[str, str]:
    env = _worker_env(
        stack.cluster, [team.a_svc, team.b_svc], [team.a_svc], {}
    )  # tenant B is served but has NO model allowance
    env["NEXORO_WORKER_MAX_RUNS"] = "1"
    env["NEXORO_MODEL_ROUTES"] = json.dumps(
        {
            tier: [{"provider": "nvidia", "model": MODEL, "tier": tier}]
            for tier in ("nano", "worker", "boss")
        }
    )
    env["NEXORO_PROVIDER_KEY_VARIABLES"] = json.dumps({"nvidia": KEY_VARIABLE})
    env[KEY_VARIABLE] = os.environ[
        KEY_VARIABLE
    ]  # read at call time by the gateway's key store, never printed
    return env


class RealTeam(Team):
    """Tenant A: the Lead and a Research Agent with the product's own instructions; tenant B: a Lead."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.a_svc, self.b_svc = stack.member(role="member"), stack.member(role="member")
        self.a_owner, self.b_owner = (
            stack.member(self.a_svc.tenant),
            stack.member(self.b_svc.tenant),
        )
        from app.agents.service import AgentService

        self.agents = AgentService(stack.agents)
        research = next(s for s in SPECIALISTS if s[0] == "Research Agent")

        def make(
            who: Any,
            name: str,
            description: str,
            instructions: str,
            tier: Any,
            coordinator: bool = False,
        ) -> Any:
            body = AgentCreate(
                name=name,
                description=description,
                instructions=instructions,
                tier=tier,
                coordinator=coordinator,
            )
            return self.agents.create(principal_of(who), body).id

        # The Lead's standing instructions are the customer's own configuration of the agent. This one states a
        # business rule (research goes to the specialist); the engine, not this sentence, enforces every limit.
        rule = (
            os.environ.get("NEXORO_LIVE_NO_LEAD_RULE") != "1"
        )  # =1 measures the engine's own wording alone
        lead = LEAD[2] + (
            " Company research and profile requests are always done by the Research Agent: you delegate them "
            "with delegate_task, copying every fact the customer gave into the instructions, and you never "
            "write the profile yourself."
            if rule
            else ""
        )
        self.lead_a = make(self.a_owner, LEAD[0], LEAD[1], lead, "worker", True)
        self.research_a = make(self.a_owner, research[0], research[1], research[2], "nano")
        self.lead_b = make(self.b_owner, LEAD[0], LEAD[1], lead, "worker", True)
        self.research_b = make(self.b_owner, research[0], research[1], research[2], "nano")


def test_the_gateway_reports_a_bad_key_and_an_unknown_model_with_fixed_codes_and_no_secret() -> (
    None
):
    """Free calls (401/404): the error path against the real provider, nothing echoed."""
    bad = OpenAICompatibleProvider(SecretStr("nvapi-" + "x" * 40))
    request = ModelRequest(model=MODEL, system="s", turns=(), max_tokens=8)
    from app.llm.contracts import Turn

    request = request.model_copy(update={"turns": (Turn(role="user", text="hi"),)})
    with pytest.raises(ModelError) as auth:
        bad.complete(request)
    assert auth.value.code in ("provider_auth", "provider_rejected") and not auth.value.retryable
    assert "nvapi" not in repr(auth.value) and os.environ[KEY_VARIABLE] not in repr(auth.value)
    good = OpenAICompatibleProvider(
        SecretStr(os.environ[KEY_VARIABLE]), options=request_options(os.environ)
    )
    with pytest.raises(ModelError) as missing:
        good.complete(request.model_copy(update={"model": "nvidia/this-model-does-not-exist"}))
    assert (
        missing.value.code in ("model_not_found", "provider_rejected")
        and not missing.value.retryable
    )


def test_a_real_nim_model_plans_delegates_executes_and_consolidates_on_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = RealTeam(stack)
    meter = Meter(
        OpenAICompatibleProvider(
            SecretStr(os.environ[KEY_VARIABLE]), options=request_options(os.environ)
        )
    )
    monkeypatch.setitem(SUPPORTED_PROVIDERS, "nvidia", lambda key: meter)
    env = real_env(team, stack)
    lead_rt = build_runtime(env, stack.cluster.app_engine(), worker="nim-lead-worker")
    spec_rt = build_runtime(env, stack.cluster.app_engine(), worker="nim-specialist-worker")
    stages: dict[str, Any] = {}
    try:
        lead_task = team.submit(team.a_owner, REQUEST)
        foreign = team.submit(team.b_owner, REQUEST)  # tenant B: served, but not allowed any model
        lead_worker, spec_worker = Worker(lead_rt.dispatcher, 0.1), Worker(spec_rt.dispatcher, 0.1)
        tenant = team.a_svc.tenant

        began = time.monotonic()
        lead_worker.run_once()  # 1-4: the Lead plans with NIM and delegates
        stages["lead_ms"] = int((time.monotonic() - began) * 1000)
        children = [t for t in tasks_of(stack, tenant) if t[1] == lead_task]
        lead_row = next(t for t in tasks_of(stack, tenant) if t[0] == lead_task)
        lead_out = step_output(stack, lead_task)

        began = time.monotonic()
        spec_worker.run_once()  # a separate worker runs the specialist with NIM
        stages["specialist_ms"] = int((time.monotonic() - began) * 1000)

        began = time.monotonic()
        lead_worker.run_once()  # the Lead consolidates the persisted result
        stages["consolidation_ms"] = int((time.monotonic() - began) * 1000)
        stages["total_ms"] = (
            stages["lead_ms"] + stages["specialist_ms"] + stages["consolidation_ms"]
        )

        report: dict[str, Any] = {
            "model": MODEL,
            "provider": "nvidia",
            "stages": stages,
            "calls": meter.calls,
            "tokens": {
                "input": sum(c.get("input_tokens", 0) for c in meter.calls),
                "output": sum(c.get("output_tokens", 0) for c in meter.calls),
            },
            "cost": "not available: no NIM price book is configured; tokens are the reliable measure",
        }
        all_tasks = tasks_of(stack, tenant)
        report["lead_text"] = str(lead_out.get("text", ""))[
            :1500
        ]  # what the Lead itself said (no secrets)
        child_row = next((t for t in all_tasks if t[1] == lead_task), None)
        delegated = ""
        if child_row is not None:
            delegated = rows(
                stack.cluster,
                "SELECT input->'model'->>'prompt' FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order LIMIT 1",
                [child_row[0]],
            )[0][0]
        report["delegated_instructions"] = delegated  # what the Lead really told the specialist
        report["tasks"] = [
            {
                "id": str(t[0]),
                "parent": str(t[1]) if t[1] else None,
                "status": t[3],
                "depth": t[4],
                "origin": t[5],
                "error": t[9],
            }
            for t in all_tasks
        ]
        out = Path(REAL_TEMP) / f"nexoro-nim-live-{uuid4().hex[:12]}.json"
        out.write_text(json.dumps(report, indent=1), encoding="utf-8")  # a NEW file per run
        print("\nEVIDENCE:", out)
        print(json.dumps({k: report[k] for k in ("model", "stages", "tokens")}))
        for c in meter.calls:
            print(
                "  call",
                c["n"],
                c["stage"],
                c.get("ms"),
                "ms",
                c.get("stop", c.get("error")),
                c.get("tools", ""),
                c.get("input_tokens", ""),
                c.get("output_tokens", ""),
            )

        # --- 1-3: received, NIM planned (a real model made the tool calls), Nexoro validated and created the child
        assert lead_row[3] == "completed", (lead_row[3], lead_row[9], meter.calls)
        lead_calls = [c for c in meter.calls if c["stage"] == "lead"]
        assert lead_calls and any("delegate_task" in c.get("tools", []) for c in lead_calls), (
            lead_calls
        )
        assert (
            len(children) == 1
            and children[0][2] == team.research_a
            and children[0][5] == "delegation"
        ), children
        assert children[0][6] == team.lead_a and children[0][4] == 1
        assert lead_out.get("delegation", {}).get("children"), lead_out
        # --- 4-5: the specialist ran on the OTHER worker with a real model and its result is persisted
        child = next(t for t in tasks_of(stack, tenant) if t[1] == lead_task)
        assert child[3] == "completed" and child[9] is None, child
        result = step_output(stack, child[0])["text"]
        assert worker_of(stack, child[0]) == [("nim-specialist-worker", "completed")]
        facts = ("2015", "Leeds", "12", "sourdough", "Maria Lopez")
        in_instructions = {f: f.lower() in delegated.lower() for f in facts}
        in_result = {f: f.lower() in result.lower() for f in facts}
        report["facts"] = {
            f: {"delegated": in_instructions[f], "in_result": in_result[f]} for f in facts
        }
        report["delegated_instructions"] = delegated
        print("DELEGATED INSTRUCTIONS:", ascii_(delegated[:700]))
        print(
            "FACTS (delegated / in result):", {f: (in_instructions[f], in_result[f]) for f in facts}
        )
        assert sum(in_result.values()) >= 4, report[
            "facts"
        ]  # a model may compress, but not lose most of the brief
        assert "not provided" in result.lower() or "not stated" in result.lower(), result[
            :300
        ]  # unknowns are marked, not invented
        invented = {n for n in re.findall(r"\d{3,}", result) if n not in REQUEST}
        assert not invented, invented  # no invented year, revenue or headcount
        # --- 6-7: the Lead consolidated the ACTUAL persisted result into one answer
        synth = [t for t in all_tasks if t[7].get("synthesis_of") == str(lead_task)]
        assert len(synth) == 1 and synth[0][3] == "completed", synth
        final = step_output(stack, synth[0][0])
        assert final["text"].strip() and "Leeds" in final["text"], final["text"][:400]
        # --- 8-10: statuses, completion derived in code (never claimed without a plan), isolation, no false success
        assert isinstance(final["complete"], bool) and "reasons" in final and "coverage" in final
        print(
            "FINAL complete =",
            final["complete"],
            "| coverage =",
            final["coverage"],
            "| reasons =",
            final["reasons"],
        )
        print("SPECIALIST RESULT:\n", ascii_(result[:900]))
        print("FINAL ANSWER:\n", ascii_(final["text"][:900]))
        assert all(c.get("error") is None for c in meter.calls), meter.calls
        assert {c["tenant"] for c in meter.calls} == {
            str(tenant)
        }  # tenant B never reached the provider
        b_rows = rows(
            stack.cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [foreign]
        )
        assert b_rows == [("failed", "model_not_allowed")], b_rows
        assert rows(
            stack.cluster,
            "SELECT count(*) FROM nexoro.tasks k JOIN nexoro.tasks p ON p.id = k.parent_task_id WHERE k.tenant_id <> p.tenant_id",
        ) == [(0,)]
        assert len(meter.calls) <= MAX_CALLS
    finally:
        lead_rt.close()
        spec_rt.close()
