# ruff: noqa: E501
"""Stage 3 M1 (offline): fail-closed isolation, the environment-bound action credential, and a real
task driving a scripted environment through the real executor, sandbox and runner."""

import time
from typing import Any
from uuid import uuid4

import pytest

from app.connectors.computer import PLACEHOLDER_KEY, TOOLS, ComputerProvider
from app.connectors.executor import ToolExecutor
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.execution.runner import RunReport, TaskRunner
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.sandbox.context import ActiveSandboxes
from app.sandbox.environment import CredentialRejected, environment_key, issue, verify
from app.sandbox.isolation import meets, strongest
from app.sandbox.repository import InMemoryRepository as InMemorySandbox
from app.sandbox.service import SandboxManager
from app.tasks.models import TaskCreate, TaskStatus
from app.tasks.service import TaskService
from tests.fake_environment import FakeEnvironmentBackend
from tests.sandbox_support import claim_holds
from tests.test_connectors import OWNER, Env

MASTER = bytes(range(32))
TOOL_IDS = [t.id for t in TOOLS]
SHOT, CLICK, TYPE = "computer.screenshot", "computer.click", "computer.type"


class Rig:
    def __init__(self, backend: Any) -> None:
        self.env = e = Env()
        self.backend = backend
        registry = ToolRegistry([e.provider, ComputerProvider()])
        self.service = ConnectionService(e.repo, registry, e.cipher, e.clock.now, agents=e.agents)
        active = ActiveSandboxes()
        self.executor = executor = ToolExecutor(
            e.repo, registry, self.service, e.agents, e.skills, e.task_repo, sandboxes=active
        )
        store = InMemorySandbox(e.clock.now, claim_check=claim_holds(e.task_repo, e.clock.now))
        self.sandbox = SandboxManager(
            store, executor, backend, registry=active, environment_key=MASTER
        )
        memory = MemoryService(InMemoryMemoryRepository(e.clock.now), e.agents, e.clock.now)
        self.tasks = TaskService(e.task_repo, e.agents, e.skills, memory)
        self.runner = TaskRunner(self.tasks, executor, self.sandbox)
        self.agent = e.agent()
        self.connection = self.service.connect_api_key(OWNER, "computer", "desk", PLACEHOLDER_KEY)
        self.service.grant(OWNER, self.connection.id, self.agent)
        self.skill = e.skill(self.agent, TOOL_IDS)

    def step(self, tool: str, **args: Any) -> dict[str, Any]:
        return {
            "tool_call": {
                "tool_id": tool,
                "connection_id": str(self.connection.id),
                "skill_id": str(self.skill),
                "input": args,
            }
        }

    def task(self, steps: list[dict[str, Any]], **kw: Any) -> Any:
        body = TaskCreate(
            title="t",
            agent_id=self.agent,
            tool_scope=TOOL_IDS,
            steps=[{"title": f"s{i}", "input": s} for i, s in enumerate(steps)],
            **kw,
        )
        return self.tasks.create(OWNER, body)

    def run(self) -> RunReport:
        return self.runner.run_once(OWNER, "w1")


def desktop() -> Rig:
    return Rig(FakeEnvironmentBackend(MASTER))


# ---------------------------------------------------------------------------- isolation levels


def test_isolation_never_passes_with_less_or_an_unknown_level() -> None:
    assert meets("microvm", "microvm") and meets("microvm", "logical")
    assert not meets("logical", "microvm") and not meets("container", "userspace_kernel")
    assert not meets("vm-ish", "logical") and not meets("microvm", "vm-ish")  # unknown fails closed
    assert strongest([]) == "logical" and strongest(["logical", "microvm"]) == "microvm"
    assert strongest(["logical", "typo"]) == "unknown"


def test_a_computer_task_on_a_weaker_backend_is_refused_never_downgraded() -> None:
    rig = Rig(FakeEnvironmentBackend(MASTER, isolation="logical"))
    task = rig.task([rig.step(SHOT)], max_attempts=2)
    first = rig.run()
    assert (first.outcome, first.error_code) == ("retrying", "isolation_unavailable")
    rig.env.clock.advance(seconds=3600)
    last = rig.run()  # the retry meets the same refusal, and the attempts run out
    assert (last.outcome, last.error_code) == ("failed", "isolation_unavailable")
    assert rig.backend.provisioned == 0 and rig.backend.executed == []  # nothing was ever created
    assert rig.sandbox.list_executions(OWNER, task.id) == []
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED


def test_a_logical_tool_still_runs_on_the_in_process_boundary() -> None:
    from tests.test_task_runner import Rig as GmailRig

    rig = GmailRig()  # the existing offline world: in-process, logical, Gmail tools
    task = rig.task([rig.call("gmail.search_messages", {"query": "x"})])
    assert rig.run().outcome == "completed"
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED


# ---------------------------------------------------------------------------- a real task end to end


def test_a_scripted_task_observes_but_cannot_click_without_approval() -> None:
    rig = desktop()
    task = rig.task([rig.step(SHOT), rig.step(CLICK, x=10, y=20)])
    report = rig.run()
    assert (report.outcome, report.steps_run) == ("awaiting_approval", 1)
    outputs = [s.output["result"] for s in rig.tasks.steps(OWNER, task.id) if s.output]
    assert (outputs[0]["frame"], outputs[0]["width"], "image" in outputs[0]) == (1, 640, False)
    assert len(outputs) == 1 and {a["tool"] for a in rig.backend.executed} == {SHOT}
    [row] = rig.sandbox.list_executions(OWNER, task.id)
    assert (row.backend, row.isolation, row.cleanup) == ("scripted_fake", "microvm", "pending")
    assert row.status.value == "running" and rig.backend.live() == 1  # kept for the approver
    text = repr([s.output for s in rig.tasks.steps(OWNER, task.id)])
    assert "jti" not in text and "exp" not in text  # no credential reached a stored result


def test_the_model_cannot_supply_an_identity_or_any_extra_field() -> None:
    rig = desktop()
    task = rig.task([rig.step(CLICK, x=1, y=2, tenant_id=str(uuid4()))], max_attempts=1)
    report = rig.run()
    assert report.outcome == "failed" and rig.backend.executed == []  # refused by the input schema
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED


def test_an_agent_without_the_grant_never_reaches_the_environment() -> None:
    rig = desktop()
    other = rig.env.agent()
    task = TaskCreate(
        title="t",
        agent_id=other,
        tool_scope=TOOL_IDS,
        steps=[{"title": "s", "input": rig.step(SHOT)}],
    )
    rig.tasks.create(OWNER, task)
    report = rig.run()
    assert report.outcome == "failed" and rig.backend.executed == []


# ---------------------------------------------------------------------------- the credential


def claims_for(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        tenant=uuid4(), agent=uuid4(), task=uuid4(), attempt=1, env="h1", action={"tool": SHOT}
    )
    return {**base, **over}


def test_a_credential_verifies_only_with_its_own_key_unexpired_and_untampered() -> None:
    key, now = environment_key(MASTER, "h1"), 1_000_000.0
    token = issue(key, now=now, **claims_for())
    assert verify(key, token, now=now)["env"] == "h1"
    with pytest.raises(CredentialRejected) as wrong:
        verify(environment_key(MASTER, "h2"), token, now=now)  # another environment's key
    assert wrong.value.code == "credential_signature"
    with pytest.raises(CredentialRejected) as late:
        verify(key, token, now=now + 31)
    assert late.value.code == "credential_expired"
    body, sig = token.split(".")
    for forged in (f"{body}x.{sig}", f"{body}.{sig}x", "nonsense", body + "." + body):
        with pytest.raises(CredentialRejected):
            verify(key, forged, now=now)
    with pytest.raises(ValueError):
        environment_key(b"short", "h1")


def test_the_environment_refuses_a_credential_for_another_identity_action_or_use() -> None:
    backend = FakeEnvironmentBackend(MASTER)
    spec = _spec()
    handle = backend.provision(spec)
    key = environment_key(MASTER, handle)
    good = dict(
        tenant=spec.tenant_id, agent=spec.agent_id, task=spec.task_id, attempt=1, env=handle
    )
    action = {"tool": SHOT}

    def mint(**o: Any) -> str:
        return issue(key, now=time.time(), action=o.pop("action", action), **{**good, **o})

    assert backend.execute(handle, mint(), action)["frame"] == 1
    replay = mint()
    backend.execute(handle, replay, action)
    for token, why in [
        (replay, "credential_replayed"),
        (mint(tenant=uuid4()), "credential_binding"),
        (mint(agent=uuid4()), "credential_binding"),
        (mint(task=uuid4()), "credential_binding"),
        (
            mint(attempt=2),
            "credential_binding",
        ),  # a newer attempt's identity is not this environment's
        (mint(env="other"), "credential_binding"),
        (
            mint(action={"tool": CLICK, "x": 1, "y": 1}),
            "credential_binding",
        ),  # minted for another action
    ]:
        with pytest.raises(CredentialRejected) as refused:
            backend.execute(handle, token, action)
        assert refused.value.code == why
    other = backend.provision(spec)  # a second environment cannot accept the first one's credential
    with pytest.raises(CredentialRejected):
        backend.execute(other, mint(), action)
    backend.destroy(handle)
    with pytest.raises(CredentialRejected):
        backend.execute(handle, mint(), action)


def _spec() -> Any:
    from app.sandbox.models import Limits, SandboxSpec

    return SandboxSpec(
        tenant_id=uuid4(), task_id=uuid4(), attempt=1, agent_id=uuid4(), agent_version=1,
        tools=(SHOT,), limits=Limits(), isolation_required="microvm",
    )  # fmt: skip
