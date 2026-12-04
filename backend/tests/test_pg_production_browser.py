# ruff: noqa: E501, S101, F401, F811, S608
"""S4-T16 through the REAL production composition (``build_runtime``) on a REAL PostgreSQL 17 (skipped unless
NEXORO_IT_PG_BIN is set).

Production wiring under test: the dispatcher, the production task runner with its delegation policy (from the model tier
aliases), the model gateway (alias routing, allow-list, key lookup), the tool executor and connection service with the
production connector catalog, the PostgreSQL repositories as the ``nexoro_app`` role under signed tenant contexts, the
sandbox manager over the PostgreSQL sandbox repository, and the E2B backend. The browser connector exists in the catalog
ONLY with ``NEXORO_SANDBOX_BACKEND=e2b`` (the in-process backend has no browser), so that is the backend used here.

Doubles (and only these): the model provider behind the gateway, and the provider SDK behind ``E2BBackend`` (a recording
fake that runs the REAL ``BrowserDriver`` over a dictionary of pages, as in ``test_e2b_wiring.py``). One more seam: the
DNS resolver the backend uses for egress hosts, so nothing resolves a name. No network, no E2B, no paid model."""

import base64
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.service import AgentService
from app.connectors.browser import TOOLS, BrowserProvider
from app.connectors.computer import PLACEHOLDER_KEY
from app.connectors.crypto import CredentialCipher
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.execution import runtime as production
from app.execution.delegation import DelegationPolicy
from app.execution.intake import submit_task
from app.execution.runtime import build_runtime
from app.sandbox.e2b_backend import E2BBackend
from app.skills.models import SkillCreate
from app.worker import Worker
from tests.browser_agent_world import GOAL, HIDDEN, INDEX, ReactiveModel, synthetic_site
from tests.pg_support import Member, principal_of, rows, scalar
from tests.test_connectors import CONTRACT, K1
from tests.test_delegated_browser import SCOPE, Team
from tests.test_e2b_wiring import ENV as E2B_ENV
from tests.test_e2b_wiring import DriverSdk
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    Stack,
    _scripted,
    _worker_env,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

POLICY = DelegationPolicy(
    tier_aliases={"nano": "nano", "worker": "worker", "boss": "boss"}
)  # the gateway's own aliases
IDS = [t.id for t in TOOLS]
CREDENTIAL_ENV = {
    "NEXORO_CREDENTIAL_KEY_ID": K1.key_id,
    "NEXORO_CREDENTIAL_KEY": base64.urlsafe_b64encode(K1.secret).decode(),
}


class Tenant:
    """One disposable tenant: a service identity (what the worker serves), an owner, a Lead, the browser specialist
    (skill, browser connection limited to docs.example.com, grant) and a tool-less decoy."""

    def __init__(self, stack: Stack, connections: ConnectionService) -> None:
        self.svc: Member = stack.member(role="member")
        self.owner: Member = stack.member(self.svc.tenant)
        self.po = principal_of(self.owner)
        agents = AgentService(stack.agents)
        self.lead = agents.create(
            self.po,
            AgentCreate(name="Lead Agent", instructions="lead", tier="worker", coordinator=True),
        ).id
        self.browser = agents.create(
            self.po, AgentCreate(name="Web Researcher", instructions="research", tier="nano")
        ).id
        self.decoy = agents.create(
            self.po, AgentCreate(name="Archivist", instructions="archive", tier="nano")
        ).id
        skill = stack.skills.create_skill(
            self.po,
            SkillCreate(
                name="Browse", instructions="Use the browser.",
                required_tools=[{"name": t} for t in IDS], input_schema=CONTRACT, output_schema=CONTRACT,
            ),
        )  # fmt: skip
        stack.skills.assign(self.po, self.browser, skill.id, 1)
        conn = connections.connect_api_key(
            self.po,
            "browser",
            "web",
            PLACEHOLDER_KEY,
            metadata={"allowed_domains": "docs.example.com"},
        )
        connections.grant(self.po, conn.id, self.browser)
        self.goal: UUID | None = None


def test_the_production_runtime_runs_lead_to_browser_specialist_and_persists_the_trace(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk = DriverSdk()
    sdk.site = synthetic_site()
    team = Team(ReactiveModel().complete)
    _scripted(monkeypatch, team)  # the model PROVIDER behind the real gateway
    real = (
        production.build_sandbox_backend
    )  # keep production's own construction, only fix the DNS resolver
    monkeypatch.setattr(
        production,
        "build_sandbox_backend",
        lambda env, sdk_=None: real(env, sdk_, lambda host: ["93.184.216.34"]),
    )
    connections = ConnectionService(
        stack.connectors,
        ToolRegistry([BrowserProvider()]),
        CredentialCipher(K1),
        agents=stack.agents,
    )
    a, b = Tenant(stack, connections), Tenant(stack, connections)
    env = _worker_env(stack.cluster, [a.svc, b.svc], [a.svc, b.svc], {})
    env.update(E2B_ENV)
    env.update(CREDENTIAL_ENV)
    env["NEXORO_WORKER_MAX_RUNS"] = "1"
    rt = build_runtime(env, stack.cluster.app_engine(), worker="s4t16-production", sandbox_sdk=sdk)
    try:
        assert (
            production.build_connector_catalog(env)[1].provider("browser") is not None
        )  # the production catalog lists the browser
        for t in (a, b):  # 1: a natural-language goal, through the Lead
            t.goal = submit_task(
                stack.tasks, POLICY, t.po, "Look something up", GOAL, tool_scope=SCOPE[:-1]
            ).id
        worker = Worker(rt.dispatcher, 0.1)
        for _ in range(40):
            if not worker.run_once():
                break
        for t in (a, b):
            tasks = rows(
                stack.cluster,
                "SELECT id, parent_task_id, agent_id, status, origin, delegated_by_agent_id, input FROM nexoro.tasks WHERE tenant_id = %s ORDER BY created_at, id",
                [t.svc.tenant],
            )
            goal = next(r for r in tasks if r[0] == t.goal)
            assert goal[2] == t.lead and goal[3] == "completed" and goal[6]["intake"] == "team"
            [child] = [
                r for r in tasks if r[1] == t.goal
            ]  # 2: delegated to the browser specialist, not the decoy
            assert (child[2], child[3], child[4], child[5]) == (
                t.browser,
                "completed",
                "delegation",
                t.lead,
            )
            synth = next(r for r in tasks if r[6].get("synthesis_of") == str(t.goal))
            assert synth[2] == t.lead and synth[3] == "completed" and len(tasks) == 3

            def out(task_id: Any) -> dict[str, Any]:
                found = scalar(
                    stack.cluster,
                    "SELECT output FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order LIMIT 1",
                    [task_id],
                )
                assert isinstance(found, dict)
                return found

            assert [c["tool_id"] for c in out(child[0])["tool_calls"]] == [
                "browser.navigate",
                "browser.click",
            ]  # 3
            assert out(child[0])["text"] == HIDDEN  # 5: answered from the observation
            assert HIDDEN in out(synth[0])["text"] and out(synth[0])["text"].startswith(
                "CONSOLIDATED"
            )  # 6
            ex = rows(
                stack.cluster,
                "SELECT tool_id, status, task_id, agent_id FROM nexoro.tool_executions WHERE tenant_id = %s ORDER BY created_at, id",
                [t.svc.tenant],
            )
            assert [
                (r[0], r[1], r[2], r[3]) for r in ex
            ] == [  # 4 + 7: dispatched by the worker, persisted
                ("browser.navigate", "succeeded", child[0], t.browser),
                ("browser.click", "succeeded", child[0], t.browser),
            ]
            runs = rows(
                stack.cluster,
                "SELECT backend, status, cleanup FROM nexoro.sandbox_executions WHERE tenant_id = %s",
                [t.svc.tenant],
            )
            assert (
                sorted(runs) == [("e2b", "completed", "done")] * 3
            )  # Lead, specialist, consolidation: each in its own sandbox
            assert t.decoy not in {r[2] for r in tasks}
        # 5: the observations returned to the specialist's model through the gateway, on both tenants
        spec = [r for r in team.requests if any(x.name == "browser_navigate" for x in r.tools)]
        assert len(spec) == 6 and all(INDEX in r.turns[-1].text for r in spec[1::3])
        offered = {
            x.name for x in spec[0].tools
        }  # production also offers its escalation tool to a nano agent
        assert offered == {
            "browser_navigate",
            "browser_snapshot",
            "browser_click",
            "browser_type",
            "browser_back",
            "request_escalation",
        }
        # the provider side: six sandboxes created, every one killed, the real driver ran exactly the chosen actions
        assert (
            len(sdk.created) == 6
            and sorted(sdk.killed) == sorted(f"sbx{i}" for i in range(1, 7))
            and sdk.acts == 4
        )
        # 8: isolation across the whole path
        assert (
            scalar(
                stack.cluster,
                "SELECT count(*) FROM nexoro.tasks k JOIN nexoro.tasks p ON p.id = k.parent_task_id WHERE k.tenant_id <> p.tenant_id",
            )
            == 0
        )
        with pytest.raises(Exception):  # noqa: B017 - not visible to the other tenant
            stack.tasks.get(b.po, a.goal)
        assert (
            scalar(
                stack.cluster,
                "SELECT count(*) FROM nexoro.tool_executions WHERE tenant_id = %s AND agent_id = ANY(%s)",
                [b.svc.tenant, [a.browser, a.lead]],
            )
            == 0
        )
        # no credential or environment key reached the model, the stored outputs or the sandbox executions
        blob = " ".join(str(r) for r in team.requests) + str(
            rows(stack.cluster, "SELECT output FROM nexoro.task_steps", [])
        )
        assert (
            PLACEHOLDER_KEY not in blob
            and K1.secret.hex() not in blob
            and "e2b-key-do-not-leak" not in blob
        )
    finally:
        rt.close()
