"""TEST-only composition root: the PostgreSQL-backed directories for the app on nexoro-test.

    from app.db.composition import build_test_directories
    app = create_app(directories=build_test_directories())

Everything comes from ``backend/.env.test`` behind the Part C guard (``require_test_database``): the
admin settings for the project and pooler, the ``nexoro_app`` password and the principal signing key
(``generate`` and ``load`` in ``app.db.context_keys``). It reads only those names, builds no engine
until called, refuses the transaction pooler and a missing or half-set key, and names no value in
its errors. There is no production composition root: no approved source for production secrets
exists (DS-1 compatibility notes), and none is guessed here.
"""

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI

from app.agents.postgres import PostgresAgentRepository
from app.comms.draft_postgres import PostgresDraftLedger
from app.comms.drafts import DraftJournal, LedgerDraftGate
from app.comms.postgres import PostgresChannelRepository
from app.comms.pubsub import (
    AUDIENCE_VARIABLE,
    SERVICE_ACCOUNT_VARIABLE,
    TOPIC_VARIABLE,
    GoogleKeys,
    KeySource,
    PushConfig,
    load_push_config,
)
from app.comms.reply_postgres import PostgresReplyRepository
from app.comms.service import ChannelService, channel_guards
from app.connectors import agentidentity, agentmail, crypto, gmail
from app.connectors.executor import ToolExecutor
from app.connectors.postgres import PostgresConnectorRepository
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.continuity.postgres import PostgresHandoverRepository
from app.continuity.service import AgentStateService, HandoverService
from app.core.config import Settings
from app.core.env_files import BACKEND_DIR, env_file_path, read_env_file
from app.core.security import service_identity
from app.core.security.service_identity import ServiceIdentities, ServicePrincipal
from app.db.bootstrap_config import app_role_settings_from_mapping
from app.db.engine import create_app_engine
from app.db.errors import DatabaseConfigError
from app.db.guard import require_test_database
from app.db.tenant_context import TenantContextSigner
from app.db.wiring import (
    DISPATCHER_KEY_ID_VARIABLE,
    DISPATCHER_KEY_VARIABLE,
    KEY_ID_VARIABLE,
    KEY_VARIABLE,
    Directories,
    build_directories,
    load_context_key,
    load_dispatcher_key,
)
from app.evaluation.postgres import PostgresEvaluationRepository
from app.execution.dispatcher import TARGETS_VARIABLE, Dispatcher, StaticTargetSource
from app.execution.production import build_production_runner
from app.knowledge.postgres import PostgresKnowledgeRepository
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.memory.service import MemoryService
from app.sandbox.backend import InProcessBackend
from app.sandbox.context import ActiveSandboxes
from app.sandbox.postgres import PostgresSandboxRepository
from app.sandbox.service import SandboxManager
from app.skills.postgres import PostgresSkillRepository
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.service import TaskService
from app.usage.postgres import PostgresUsageRepository
from app.usage.service import UsageService

APP_PASSWORD_VARIABLE = "NEXORO_APP_DB_PASSWORD"  # noqa: S105 - a variable name, not a credential


def build_test_services(
    backend_dir: Path | None = None,
) -> tuple[
    Directories,
    PostgresAgentRepository,
    PostgresSkillRepository,
    PostgresMemoryRepository,
    PostgresTaskRepository,
    PostgresConnectorRepository,
    PostgresEvaluationRepository,
    PostgresKnowledgeRepository,
    PostgresHandoverRepository,
    PostgresUsageRepository,
    PostgresSandboxRepository,
    PostgresChannelRepository,
    PostgresReplyRepository,
]:
    """The directories and the agent, skill, memory and task repositories over ONE engine (TEST)."""
    bdir = backend_dir or BACKEND_DIR
    settings = require_test_database(bdir)
    values = read_env_file("test", bdir, (APP_PASSWORD_VARIABLE, KEY_ID_VARIABLE, KEY_VARIABLE))
    key = load_context_key(values)
    if key is None:
        raise DatabaseConfigError(f"{KEY_ID_VARIABLE} and {KEY_VARIABLE} are not set")
    engine = create_app_engine(settings, app_role_settings_from_mapping(values), bdir)
    directories = build_directories(engine, key)  # refuses the transaction pooler
    signer = TenantContextSigner(key)
    return (
        directories,
        PostgresAgentRepository(engine, signer),
        PostgresSkillRepository(engine, signer),
        PostgresMemoryRepository(engine, signer),
        PostgresTaskRepository(engine, signer),
        PostgresConnectorRepository(engine, signer),
        PostgresEvaluationRepository(engine, signer),
        PostgresKnowledgeRepository(engine, signer),
        PostgresHandoverRepository(engine, signer),
        PostgresUsageRepository(engine, signer),
        PostgresSandboxRepository(engine, signer),
        PostgresChannelRepository(engine, signer),
        PostgresReplyRepository(engine, signer),
    )


def build_test_webhook_identities(
    backend_dir: Path, directories: Directories
) -> Callable[[UUID], ServicePrincipal | None]:
    """One service identity per opted-in tenant from ``NEXORO_WEBHOOK_TARGETS`` in ``.env.test``
    (none listed: no webhook is ever accepted). The dispatcher's own service users are refused, so
    one identity never both runs tasks and receives webhooks."""
    values = read_env_file(
        "test", backend_dir, (service_identity.TARGETS_VARIABLE, TARGETS_VARIABLE)
    )
    dispatcher = frozenset(
        t.service_user_id for t in StaticTargetSource.from_environ(values).targets()
    )
    return ServiceIdentities(
        service_identity.parse_targets(values),
        directories.users,
        directories.memberships,
        forbidden_users=dispatcher,
    ).resolve


def build_test_connector_settings(
    backend_dir: Path | None = None,
) -> tuple[crypto.CredentialCipher | None, ToolRegistry]:
    """The credential cipher and the provider catalog from ``backend/.env.test``.

    Both are optional: with no credential key the cipher is ``None`` and no account can be
    connected (503); with no Google OAuth application the Gmail provider is listed but reports
    ``configured: false``. Half-set values raise, naming the variable and never its value.
    """
    bdir = backend_dir or BACKEND_DIR
    names = (
        crypto.KEY_ID_VARIABLE,
        crypto.KEY_VARIABLE,
        crypto.RETIRED_KEY_ID_VARIABLE,
        crypto.RETIRED_KEY_VARIABLE,
        gmail.CLIENT_ID_VARIABLE,
        gmail.CLIENT_SECRET_VARIABLE,
        gmail.REDIRECT_URI_VARIABLE,
    )
    values = read_env_file("test", bdir, names)
    return crypto.load_cipher(values), ToolRegistry(
        [
            gmail.GmailProvider(gmail.load_config(values)),
            agentmail.AgentMailProvider(),
            agentidentity.AgentIdentityProvider(),
        ]
    )


def build_test_gmail_push(backend_dir: Path) -> tuple[PushConfig, KeySource] | None:
    """Gmail push settings from ``.env.test`` (none set: Gmail push is off, its route says 503)."""
    values = read_env_file(
        "test", backend_dir, (AUDIENCE_VARIABLE, SERVICE_ACCOUNT_VARIABLE, TOPIC_VARIABLE)
    )
    config = load_push_config(values)
    return (config, GoogleKeys()) if config is not None else None


def build_test_dispatcher(
    backend_dir: Path | None = None, worker: str = "dispatcher-1"
) -> Dispatcher:
    """The unattended dispatcher on nexoro-test (TEST only, synthetic data).

    Everything is signed with the DISPATCHER's own key (``NEXORO_DISPATCHER_KEY_ID`` and
    ``NEXORO_DISPATCHER_KEY``), never the API's: the API secret is not read, only its key id, to
    prove the two differ. Targets come from the explicit ``NEXORO_DISPATCH_TARGETS`` allow-list
    until the registry-only discovery exists. Builds nothing that connects; every refusal raises
    first.
    """
    bdir = backend_dir or BACKEND_DIR
    settings = require_test_database(bdir)  # Part C guard first
    names = (
        APP_PASSWORD_VARIABLE,
        KEY_ID_VARIABLE,
        DISPATCHER_KEY_ID_VARIABLE,
        DISPATCHER_KEY_VARIABLE,
        TARGETS_VARIABLE,
    )
    values = read_env_file("test", bdir, names)
    key = load_dispatcher_key(values, values.get(KEY_ID_VARIABLE))
    if key is None:
        raise DatabaseConfigError(
            f"{DISPATCHER_KEY_ID_VARIABLE} and {DISPATCHER_KEY_VARIABLE} are not set"
        )
    targets = StaticTargetSource.from_environ(values)
    engine = create_app_engine(settings, app_role_settings_from_mapping(values), bdir)
    directories = build_directories(engine, key)  # refuses the transaction pooler
    signer = TenantContextSigner(key)
    agents = PostgresAgentRepository(engine, signer)
    skills = PostgresSkillRepository(engine, signer)
    tasks = PostgresTaskRepository(engine, signer)
    connectors = PostgresConnectorRepository(engine, signer)
    memory = MemoryService(PostgresMemoryRepository(engine, signer), agents)
    cipher, registry = build_test_connector_settings(bdir)
    connection_service = ConnectionService(connectors, registry, cipher, agents=agents)
    usage = UsageService(PostgresUsageRepository(engine, signer), tasks)
    active = (
        ActiveSandboxes()
    )  # shared by the executor (which enforces) and the manager (which writes)
    channel_repository = PostgresChannelRepository(engine, signer)
    draft_ledger = PostgresDraftLedger(engine, signer)
    agentidentity.bind_draft_gate(registry, LedgerDraftGate(channel_repository, draft_ledger))
    channel_service = ChannelService(channel_repository, connection_service, registry, agents)
    executor = ToolExecutor(
        connectors,
        registry,
        connection_service,
        agents,
        skills,
        tasks,
        usage=usage,
        sandboxes=active,
        resource_guards={
            agentmail.CONNECTOR_ID: channel_service.guard,
            agentidentity.CONNECTOR_ID: channel_service.guard,
            gmail.SEND_TOOL: channel_service.guard,  # only the send tool is mailbox-bound
            **channel_guards(registry, channel_service.guard),
        },
        journal=DraftJournal(channel_repository, draft_ledger),
    )
    sandbox = SandboxManager(
        PostgresSandboxRepository(engine, signer),
        executor,
        InProcessBackend(profile="production"),  # logical isolation: the only backend there is
        registry=active,
    )
    memories = PostgresMemoryRepository(engine, signer)
    handover_repo = PostgresHandoverRepository(engine, signer)
    runner = build_production_runner(
        TaskService(tasks, agents, skills, memory),
        executor,
        sandbox,
        HandoverService(handover_repo, tasks),
        AgentStateService(memory, tasks, memories, connectors),
        usage,
    )
    return Dispatcher(targets, directories.users, directories.memberships, runner, worker=worker)


def build_test_directories(backend_dir: Path | None = None) -> Directories:
    """The user and membership directories over a ``nexoro_app`` engine for nexoro-test."""
    return build_test_services(backend_dir)[0]


def create_test_app(backend_dir: Path | None = None) -> FastAPI:
    """The API on nexoro-test: ``uvicorn app.db.composition:create_test_app --factory``.

    Settings come from ``backend/.env.test`` (never the dev file) and must say ENVIRONMENT=test.
    Every refusal (guard, key, settings) raises before an app exists: there is no fallback to an
    app without directories. Building connects to nothing.
    """
    from app.main import create_app  # local: importing app.main builds the default app

    bdir = backend_dir or BACKEND_DIR
    (
        directories,
        agents,
        skills,
        memory,
        tasks,
        connectors,
        evaluations,
        knowledge,
        handovers,
        usage_repo,
        sandbox_repo,
        channel_repo,
        reply_repo,
    ) = build_test_services(bdir)  # guard first
    settings = Settings(_env_file=env_file_path("test", bdir))
    if settings.environment != "test":
        raise DatabaseConfigError("ENVIRONMENT in backend/.env.test must be 'test'")
    cipher, registry = build_test_connector_settings(bdir)
    return create_app(
        settings,
        directories=directories,
        agents=agents,
        skills=skills,
        memory=memory,
        tasks=tasks,
        connectors=connectors,
        tool_registry=registry,
        credential_cipher=cipher,
        evaluations=evaluations,
        knowledge=knowledge,
        handovers=handovers,
        usage=usage_repo,
        sandbox=sandbox_repo,
        channels=channel_repo,
        replies=reply_repo,
        webhook_identities=build_test_webhook_identities(bdir, directories),
        gmail_push=build_test_gmail_push(bdir),
    )
