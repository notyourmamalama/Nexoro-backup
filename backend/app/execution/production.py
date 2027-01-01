"""The ONE place a production ``TaskRunner`` is built.

Production components never construct ``TaskRunner`` themselves; the composition root calls
``build_production_runner``. It insists on a complete, production-grade boundary and returns a
runner that re-checks it on every ``run_once``:

- the sandbox manager is enabled and its backend declares the ``production`` profile with a durable
  audit store (a local or test profile, or an in-memory store, is refused);
- the tool executor is the manager's own and ENFORCES sandbox contexts from the manager's registry,
  so nothing can call a tool on it without a valid, active, task-bound context.

Everything that executes work reaches ``run_once`` through here: the dispatcher claims tasks (new,
retried and delegated children alike) and runs them. No scheduler or manual-run entry point exists.
"""

from app.connectors.executor import ToolExecutor
from app.continuity.service import AgentStateService, HandoverService
from app.execution.conversation import ConversationRecorder
from app.execution.delegation import DelegationPolicy
from app.execution.escalation import EscalationPolicy
from app.execution.lease import DEFAULT_HEARTBEAT_SECONDS, DEFAULT_LEASE_SECONDS
from app.execution.runner import TaskRunner
from app.files.context import DocumentServices
from app.llm.contracts import ModelProvider
from app.sandbox.service import SandboxManager
from app.tasks.evidence import Evidence
from app.tasks.service import TaskService
from app.usage.service import UsageService


def build_production_runner(
    tasks: TaskService,
    executor: ToolExecutor,
    sandbox: SandboxManager,
    handovers: HandoverService | None = None,
    state: AgentStateService | None = None,
    usage: UsageService | None = None,
    model: ModelProvider | None = None,
    escalation: EscalationPolicy | None = None,
    conversations: ConversationRecorder | None = None,
    token_budget: int | None = None,
    platform_token_limit: int | None = None,
    delegation: DelegationPolicy | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
    documents: DocumentServices | None = None,
    evidence: Evidence | None = None,
) -> TaskRunner:
    """``model`` is the central ``ModelGateway`` (never a vendor adapter directly)."""
    return TaskRunner(
        tasks, executor, sandbox, handovers, state, usage,
        production=True, model=model, escalation=escalation, conversations=conversations,
        token_budget=token_budget, platform_token_limit=platform_token_limit,
        delegation=delegation, lease_seconds=lease_seconds, heartbeat_seconds=heartbeat_seconds,
        documents=documents, evidence=evidence,
    )  # fmt: skip
