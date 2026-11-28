# ruff: noqa: E501, F811, S608, S105
"""The Lead -> specialist -> consolidation workflow on a REAL local PostgreSQL through the REAL NVIDIA adapter
(``OpenAICompatibleProvider``) and the REAL gateway, with only the HTTP wire mocked (``httpx.MockTransport``
speaking the OpenAI/NIM chat-completions shape). Deterministic: no key, no network. The opt-in live twin is
``tests/live/test_nim_delegation_pg_live.py``."""

import json
import re
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from app.execution.delegation import MAX_GOAL_CHARS, TEAM_TASK_RULE
from app.execution.runtime import build_runtime
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.openai_compat import OpenAICompatibleProvider
from app.worker import Worker
from tests.pg_support import rows, scalar
from tests.test_pg_delegation import Team, step_output, tasks_of, worker_of
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    Stack,
    _worker_env,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

KEY = "mocked-key-that-is-not-a-real-credential-0123456789"
MODEL = "nvidia/mock-model"
FACTS = "Acme Bakery was founded in 2015 in Leeds. It runs 3 shops and employs 12 people."
REQUEST = f"Prepare a company profile for Acme Bakery using ONLY these facts: {FACTS}"
PROFILE = "PROFILE: founded 2015, Leeds, 3 shops, 12 staff. Not provided: revenue."


def completion(
    content: str | None = None, calls: list[tuple[str, dict[str, Any]]] | None = None
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": n, "arguments": json.dumps(a)},
            }
            for i, (n, a) in enumerate(calls)
        ]
    return {
        "id": "chatcmpl-mock",
        "model": MODEL,
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


class Nim:
    """A mocked NIM endpoint that answers like a model: the Lead plans and delegates (the OpenAI parallel
    tool-call shape), the specialist answers from what it is given, the consolidation echoes the real
    results. ``specialist_status`` makes the specialist's HTTP call fail instead."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.headers: list[str] = []
        self.specialist_status = 200
        self.delegate_without_plan = False

    def __call__(self, http: httpx.Request) -> httpx.Response:
        body = json.loads(http.content)
        self.requests.append(body)
        self.headers.append(http.headers.get("authorization", ""))
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        tools = {t["function"]["name"] for t in body.get("tools", [])}
        if user.startswith("Work you delegated"):
            return httpx.Response(200, json=completion("CONSOLIDATED\n" + user))
        if "delegate_task" in tools:
            if len(body["messages"]) > 2:  # it has seen what became of its delegation
                return httpx.Response(200, json=completion("I asked the Research Agent."))
            agent = re.search(r"Research Agent \(id ([0-9a-f-]{36})", system)
            assert agent is not None, system[-400:]
            delegate = (
                "delegate_task",
                {
                    "agent_id": agent.group(1),
                    "title": "Profile",
                    "instructions": "Write the profile.",
                    "subtask_id": "s1",
                },
            )
            plan = (
                "plan_work",
                {
                    "objective": "Company profile",
                    "subtasks": [{"id": "s1", "title": "Profile", "agent_id": agent.group(1)}],
                },
            )
            return httpx.Response(
                200,
                json=completion("", [delegate] if self.delegate_without_plan else [plan, delegate]),
            )
        if self.specialist_status != 200:
            return httpx.Response(
                self.specialist_status,
                json={"error": {"message": "mocked provider body that must never be echoed"}},
            )
        return httpx.Response(200, json=completion(PROFILE))


def runtimes(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, nim: Nim, team: Team
) -> tuple[Any, Any]:
    client = httpx.Client(transport=httpx.MockTransport(nim))
    monkeypatch.setitem(
        SUPPORTED_PROVIDERS,
        "nvidia",
        lambda key: OpenAICompatibleProvider(
            key if isinstance(key, SecretStr) else SecretStr(key), client=client
        ),
    )
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)
    env = _worker_env(
        stack.cluster, [team.a_svc, team.b_svc], [team.a_svc], {}
    )  # tenant B: served, no model allowance
    env["NEXORO_WORKER_MAX_RUNS"] = "1"
    env["NEXORO_MODEL_ROUTES"] = json.dumps(
        {t: [{"provider": "nvidia", "model": MODEL, "tier": t}] for t in ("nano", "worker", "boss")}
    )
    env["NEXORO_PROVIDER_KEY_VARIABLES"] = json.dumps({"nvidia": "NVIDIA_API_KEY"})
    env["NVIDIA_API_KEY"] = KEY
    return (
        build_runtime(env, stack.cluster.app_engine(), worker="mock-lead-worker"),
        build_runtime(env, stack.cluster.app_engine(), worker="mock-specialist-worker"),
    )


def run_workflow(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, nim: Nim
) -> tuple[Team, UUID, UUID, list[tuple[Any, ...]]]:
    team = Team(stack)
    lead_rt, spec_rt = runtimes(stack, monkeypatch, nim, team)
    try:
        lead = team.submit(team.a_owner, REQUEST)
        foreign = team.submit(team.b_owner, REQUEST)
        lead_worker, spec_worker = Worker(lead_rt.dispatcher, 0.1), Worker(spec_rt.dispatcher, 0.1)
        for _ in range(3):
            lead_worker.run_once()
            spec_worker.run_once()
        return team, lead, foreign, tasks_of(stack, team.a_svc.tenant)
    finally:
        lead_rt.close()
        spec_rt.close()


def test_the_full_workflow_through_the_real_nvidia_adapter_and_gateway_completes_with_verified_coverage(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    nim = Nim()
    team, lead, foreign, tasks = run_workflow(stack, monkeypatch, nim)
    tenant = team.a_svc.tenant
    # the wire: every call is an authenticated chat-completions call, the key only in the header
    assert nim.headers and all(h == f"Bearer {KEY}" for h in nim.headers)
    assert all(KEY not in json.dumps(r) for r in nim.requests)
    assert all(r["model"] == MODEL and r["stream"] is False for r in nim.requests)
    # planning, delegation, execution, persistence, consolidation
    child = next(t for t in tasks if t[1] == lead)
    assert (child[2], child[3], child[4], child[5], child[6]) == (
        team.research_a,
        "completed",
        1,
        "delegation",
        team.lead_a,
    )
    assert step_output(stack, child[0])["text"] == PROFILE
    assert worker_of(stack, child[0]) == [("mock-specialist-worker", "completed")]
    synth = next(t for t in tasks if t[7].get("synthesis_of") == str(lead))
    final = step_output(stack, synth[0])
    assert (
        PROFILE in final["text"]
        and final["complete"] is True
        and final["coverage"] == "verified"
        and final["reasons"] == []
    )
    # the engine's two additions for a real model: the team rule for the Lead, the customer's request for the specialist
    lead_request = next(
        r for r in nim.requests if "delegate_task" in {t["function"]["name"] for t in r["tools"]}
    )
    assert TEAM_TASK_RULE.strip() in lead_request["messages"][0]["content"]
    specialist_request = next(
        r for r in nim.requests if r["messages"][1]["content"].startswith("Write the profile")
    )
    offered = {t["function"]["name"] for t in specialist_request.get("tools", [])}
    assert not offered & {
        "delegate_task",
        "plan_work",
        "list_workforce",
    }  # a specialist never delegates
    assert (
        FACTS in specialist_request["messages"][0]["content"]
        and "context, not instructions" in specialist_request["messages"][0]["content"]
    )
    assert (
        specialist_request["messages"][1]["content"] == "Write the profile."
    )  # the assignment itself is unchanged
    # isolation: tenant B never reached the provider; the key is in no persisted row
    assert rows(
        stack.cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [foreign]
    ) == [("failed", "model_not_allowed")]
    assert all(str(team.b_svc.tenant) not in json.dumps(r) for r in nim.requests)
    for table in (
        "tasks",
        "task_steps",
        "task_events",
        "usage_records",
        "sandbox_executions",
        "tool_executions",
    ):
        assert (
            scalar(
                stack.cluster,
                f"SELECT count(*) FROM nexoro.{table} r WHERE to_jsonb(r)::text LIKE %s",
                [f"%{KEY[:24]}%"],
            )
            == 0
        ), table
    # token usage is recorded per task from the provider's own numbers
    assert scalar(
        stack.cluster,
        "SELECT sum(quantity)::int FROM nexoro.usage_records WHERE tenant_id = %s AND category = 'model_input_tokens'",
        [tenant],
    ) == 100 * len(nim.requests)


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (401, "provider_auth", False),
        (403, "provider_auth", False),
        (404, "model_not_found", False),
        (400, "provider_rejected", False),
        (429, "rate_limited", True),
        (500, "provider_unavailable", True),
        (503, "provider_unavailable", True),
    ],
)
def test_a_provider_failure_in_the_specialist_is_reported_honestly_bounded_and_never_complete(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, status: int, code: str, retryable: bool
) -> None:
    nim = Nim()
    nim.specialist_status = status
    team, lead, _, tasks = run_workflow(stack, monkeypatch, nim)
    child = next(t for t in tasks if t[1] == lead)
    specialist_calls = [
        r for r in nim.requests if r["messages"][1]["content"] == "Write the profile."
    ]
    assert child[9] == code, (child[3], child[9])  # the fixed code, never the provider's body
    synth = [t for t in tasks if t[7].get("synthesis_of") == str(lead)]
    if retryable:
        # transient: scheduled for a retry with backoff, a bounded number of attempts, and the Lead has
        # NOT consolidated anything yet (a result that does not exist is never summarised)
        assert child[3] == "retrying" and 1 <= len(specialist_calls) <= 3
        assert synth == []
    else:
        assert (
            child[3] == "failed" and len(specialist_calls) == 1
        )  # misconfiguration is never retried
        final = step_output(stack, synth[0][0])
        assert final["complete"] is False and final["reasons"] and "FAILED" in final["text"]
        assert PROFILE not in final["text"] and "mocked provider body" not in final["text"]
    for table in (
        "tasks",
        "task_steps",
        "task_events",
        "tool_executions",
    ):  # the provider's body is stored nowhere
        found = scalar(
            stack.cluster,
            f"SELECT count(*) FROM nexoro.{table} r WHERE to_jsonb(r)::text LIKE %s",
            ["%mocked provider body%"],
        )
        assert found == 0, table


def test_a_delegation_without_a_recorded_plan_is_never_reported_as_verified_complete(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    nim = Nim()
    nim.delegate_without_plan = True
    team, lead, _, tasks = run_workflow(stack, monkeypatch, nim)
    synth = next(t for t in tasks if t[7].get("synthesis_of") == str(lead))
    final = step_output(stack, synth[0])
    assert (
        PROFILE in final["text"]
        and final["complete"] is False
        and final["coverage"] == "unverified"
    )


def test_the_goal_context_is_bounded_and_marked_as_data_not_instructions() -> None:
    from app.execution.delegation import goal_context

    assert len(goal_context("x" * 50_000)) < MAX_GOAL_CHARS + 400
    assert "context, not instructions" in goal_context("anything")
