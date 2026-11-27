# ruff: noqa: E501
"""An in-memory world for the orchestration tests: the real Nexoro services over in-memory stores.

Test support only (nothing under ``app/`` imports it). Agents, tasks, conversations, the sandbox and
the task runner are the SAME code the production worker runs; this module only supplies in-memory
repositories, three seeded tenants (each with a Lead Agent and specialists) and, when a provider key
and model are given, a model gateway over a provider the test chooses.

Model: the offline tests replace the provider adapter with a scripted one. The gated live tests need
``<PROVIDER>_API_KEY`` and ``NEXORO_LIVE_MODEL`` (and ``NEXORO_LIVE_PROVIDER`` to choose anthropic).
Without a key and a model there is no gateway, and a task fails honestly with ``model_unavailable``.
Nothing is simulated."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from app.agents.models import AgentCreate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.connectors.executor import ToolExecutor
from app.connectors.provider import ToolRegistry
from app.connectors.repository import InMemoryRepository as InMemoryConnectorRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope
from app.execution.delegation import DelegationPolicy
from app.execution.runner import TaskRunner
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelProvider, Tier
from app.llm.gateway import EnvKeyStore, ModelGateway, Route
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.memory.turns import TurnService
from app.sandbox.backend import InProcessBackend
from app.sandbox.context import ActiveSandboxes
from app.sandbox.repository import InMemoryRepository as InMemorySandboxRepository
from app.sandbox.service import SandboxManager
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.models import TaskStatus
from app.tasks.repository import InMemoryRepository as InMemoryTaskRepository
from app.tasks.service import TaskService

PROVIDER_VARIABLE = "NEXORO_LIVE_PROVIDER"  # nvidia (default) or anthropic
MODEL_VARIABLE = "NEXORO_LIVE_MODEL"
# provider -> the environment variable that holds its key (the NAME only; the key is never read here)
PROVIDER_KEYS = {"nvidia": "NVIDIA_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


def _id(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"nexoro-test-world:{name}")


OWNER_USER = _id("user:owner")

SPECIALISTS = (
    (
        "Social Media Agent",
        "Content & campaigns",
        "You write and plan social media content for the business: concise, on-brand, ready to review.",
    ),
    (
        "Customer Support Agent",
        "Enquiries & after-sales",
        "You answer customer enquiries politely and accurately and say clearly when you need a human.",
    ),
    (
        "Sales & Leads Agent",
        "Lead qualification & follow-up",
        "You qualify inbound leads and draft follow-ups. You never invent facts about the customer.",
    ),
    (
        "Operations Agent",
        "Orders, stock & scheduling",
        "You help with orders, stock levels and scheduling. State assumptions explicitly.",
    ),
    (
        "Research Agent",
        "Market & competitor insight",
        "You research and summarise. Separate facts from assumptions and say what you could not verify.",
    ),
)
LEAD = (
    "Lead Agent",
    "Plans, routes and reviews work across your team",
    "You are the Lead Agent of this business's AI workforce. Talk with the owner, clarify what they need, "
    "answer directly when you can, and say plainly when something needs a specialist or is not yet possible. "
    "When a specialist is better placed, use list_workforce and delegate_task, then tell the owner what you "
    "delegated; the real results come back to you afterwards. Never state a specialist's result before you have it. "
    "Be honest about what you did and did not do; never claim an action you did not take.",
)
# (name, specialists it gets): the first tenant has them all, the others a subset
ORGS = (
    ("Tenant A", ("all",)),
    ("Tenant B", ("Customer Support Agent", "Operations Agent", "Research Agent")),
    ("Tenant C", ("Sales & Leads Agent", "Social Media Agent")),
)


def tenant_id(name: str) -> UUID:
    return _id(f"tenant:{name}")


@dataclass
class Org:
    name: str
    tenant_id: UUID


class OrchestrationWorld:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        env = dict(os.environ if environ is None else environ)
        self.orgs = [Org(n, tenant_id(n)) for n, _ in ORGS]
        self.agent_repo = InMemoryAgentRepository()
        self.skill_repo = InMemorySkillRepository()
        self.task_repo = InMemoryTaskRepository()
        self.connector_repo = InMemoryConnectorRepository()
        holds = self._holds
        self.memory_repo = InMemoryMemoryRepository(claim_check=holds)
        self.sandbox_repo = InMemorySandboxRepository(claim_check=holds)
        memory = MemoryService(self.memory_repo, self.agent_repo)
        self.memory = memory
        self.agents = AgentService(self.agent_repo)
        self.tasks = TaskService(self.task_repo, self.agent_repo, self.skill_repo, memory)
        self.turns = TurnService(memory, self.tasks)
        registry = ToolRegistry([])
        self.registry = registry
        active = ActiveSandboxes()
        connections = ConnectionService(self.connector_repo, registry, None, agents=self.agent_repo)
        executor = ToolExecutor(
            self.connector_repo, registry, connections, self.agent_repo, self.skill_repo,
            self.task_repo, sandboxes=active,
        )  # fmt: skip
        sandbox = SandboxManager(
            self.sandbox_repo, executor, InProcessBackend(profile="test"), registry=active
        )
        self.model_name = env.get(MODEL_VARIABLE, "").strip()
        self.provider = env.get(PROVIDER_VARIABLE, "nvidia").strip().lower()
        if self.provider not in PROVIDER_KEYS or self.provider not in SUPPORTED_PROVIDERS:
            raise RuntimeError(f"{PROVIDER_VARIABLE} must be one of {sorted(PROVIDER_KEYS)}")
        self.key_variable = PROVIDER_KEYS[self.provider]
        self.gateway: ModelGateway | None = None
        self.tier_aliases: dict[str, str] = {}
        if env.get(self.key_variable) and self.model_name:
            routes = {
                t: [Route(self.provider, self.model_name, t)] for t in ("nano", "worker", "boss")
            }
            everyone = {o.tenant_id for o in self.orgs}
            self.gateway = ModelGateway(
                routes,
                EnvKeyStore({self.provider: self.key_variable}, env),
                {self.provider: SUPPORTED_PROVIDERS[self.provider]},
                lambda tenant: set(routes) if tenant in everyone else None,
            )
            self.tier_aliases = {t: t for t in routes}
        model: ModelProvider | None = self.gateway
        self.runner = TaskRunner(
            self.tasks,
            executor,
            sandbox,
            model=model,
            conversations=self.turns,
            delegation=self._policy() if self.gateway else None,
        )
        self.seed()

    def _policy(self, max_children: int = 5) -> DelegationPolicy:
        aliases: dict[Tier, str] = {"nano": "nano", "worker": "worker", "boss": "boss"}
        return DelegationPolicy(tier_aliases=aliases, max_children=max_children)

    def owner(self, tenant: UUID) -> TenantPrincipal:
        return TenantPrincipal(user_id=OWNER_USER, tenant=TenantScope(tenant, TenantRole.OWNER))

    def seed(self) -> None:
        for (_name, only), org in zip(ORGS, self.orgs, strict=True):
            who = self.owner(org.tenant_id)
            self.agents.create(
                who,
                AgentCreate(
                    name=LEAD[0],
                    description=LEAD[1],
                    instructions=LEAD[2],
                    tier="worker",
                    coordinator=True,
                ),
            )
            for agent_name, description, instructions in SPECIALISTS:
                if only == ("all",) or agent_name in only:
                    self.agents.create(
                        who,
                        AgentCreate(
                            name=agent_name,
                            description=description,
                            instructions=instructions,
                            tier="nano",
                        ),
                    )

    def _holds(self, principal: TenantPrincipal, fence: object) -> bool:
        task = self.task_repo.get_task(principal, fence.task_id)  # type: ignore[attr-defined]
        return bool(
            task is not None
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker  # type: ignore[attr-defined]
            and task.attempts == fence.attempt  # type: ignore[attr-defined]
            and task.claim_expires_at is not None
            and task.claim_expires_at > datetime.now(UTC)
        )
