"""FastAPI application factory and ASGI entrypoint (``app.main:app``)."""

import logging
from collections.abc import Callable, Mapping, Sequence
from uuid import UUID

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.admin.invites import SupabaseInviter
from app.admin.postgres import AdminTenantRepository
from app.agents.postgres import PostgresAgentRepository
from app.agents.repository import AgentRepository
from app.api import health, me
from app.api.admin import router as admin_router
from app.api.auth_errors import register_auth_error_handlers
from app.api.client import channels as channel_routes
from app.api.client import phone as phone_routes
from app.api.client import router as client_router
from app.comms.drafts import DraftLedger
from app.comms.pubsub import KeySource, PushConfig
from app.comms.replies import ReplyRepository
from app.comms.repository import ChannelRepository
from app.connectors.crypto import CredentialCipher
from app.connectors.postgres import PostgresConnectorRepository
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.continuity.postgres import PostgresHandoverRepository
from app.continuity.repository import HandoverRepository
from app.core.config import Settings, get_settings
from app.core.security.redaction import install_redaction
from app.core.security.service_identity import ServicePrincipal
from app.db.errors import DatabaseConfigError
from app.db.wiring import Directories, require_postgres_backed
from app.entitlements import register_entitlement_handler
from app.evaluation.criteria import EvaluationProvider
from app.evaluation.postgres import PostgresEvaluationRepository
from app.evaluation.repository import EvaluationRepository
from app.files.postgres import PostgresFileRepository
from app.files.service import FileSettings
from app.files.storage import FileStorage
from app.knowledge.extractors import FactExtractor, RuleExtractor
from app.knowledge.postgres import PostgresKnowledgeRepository
from app.knowledge.repository import KnowledgeRepository
from app.members import Members
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.memory.repository import MemoryRepository
from app.notices import Notices
from app.people import People
from app.sandbox.postgres import PostgresSandboxRepository
from app.sandbox.repository import SandboxRepository
from app.sandbox.screen_view import ScreenClient
from app.skills.errors import register_domain_error_handlers
from app.skills.postgres import PostgresSkillRepository
from app.skills.repository import SkillRepository
from app.tasks.evidence import Evidence
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.repository import TaskRepository
from app.usage.postgres import PostgresUsageRepository
from app.usage.repository import UsageRepository
from app.workspace_names import WorkspaceNames


def create_app(
    settings: Settings | None = None,
    *,
    directories: Directories | None = None,
    agents: AgentRepository | None = None,
    skills: SkillRepository | None = None,
    memory: MemoryRepository | None = None,
    tasks: TaskRepository | None = None,
    connectors: ConnectorRepository | None = None,
    tool_registry: ToolRegistry | None = None,
    credential_cipher: CredentialCipher | None = None,
    evaluations: EvaluationRepository | None = None,
    evaluation_providers: Sequence[EvaluationProvider] = (),
    knowledge: KnowledgeRepository | None = None,
    fact_extractors: Sequence[FactExtractor] | None = None,
    handovers: HandoverRepository | None = None,
    usage: UsageRepository | None = None,
    sandbox: SandboxRepository | None = None,
    files: PostgresFileRepository | None = None,
    file_storage: FileStorage | None = None,
    file_settings: FileSettings | None = None,
    uploads_allowed: bool = False,
    readiness: Mapping[str, Callable[[], None]] | None = None,
    tier_aliases: Mapping[str, str] | None = None,
    channels: ChannelRepository | None = None,
    replies: ReplyRepository | None = None,
    draft_ledger: DraftLedger | None = None,
    webhook_identities: Callable[[UUID], ServicePrincipal | None] | None = None,
    gmail_push: tuple[PushConfig, KeySource] | None = None,
    admin_tenants: AdminTenantRepository | None = None,
    owner_inviter: SupabaseInviter | None = None,
    screen_client: ScreenClient | None = None,
    evidence: Evidence | None = None,
    workspace_names: WorkspaceNames | None = None,
    members: Members | None = None,
    people: People | None = None,
    notices: Notices | None = None,
) -> FastAPI:
    """Build the API application. Tests pass explicit ``Settings``.

    ``directories`` is the ONLY way real user and membership directories reach the app (DS-1). The
    default, and the module-level ``app`` below, install none, so every request is refused until a
    composition root that holds approved database credentials and a signing key passes them in.
    In production only the PostgreSQL-backed directories are accepted.

    ``agents`` is the agent repository, installed the same way: none by default (the agent routes
    answer 503), and in production only the PostgreSQL one. ``skills``, ``memory`` and ``tasks``
    work the same way. ``connectors`` too; ``tool_registry`` and ``credential_cipher`` are the
    provider catalog and the credential key (none: connecting an account answers 503).
    """
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    is_production = settings.environment == "production"
    if directories is not None and is_production:
        require_postgres_backed(directories)
    if agents is not None and is_production and not isinstance(agents, PostgresAgentRepository):
        raise DatabaseConfigError("production requires the PostgreSQL-backed agent repository")
    if skills is not None and is_production and not isinstance(skills, PostgresSkillRepository):
        raise DatabaseConfigError("production requires the PostgreSQL-backed skill repository")
    postgres_memory = isinstance(memory, PostgresMemoryRepository)
    if memory is not None and is_production and not postgres_memory:
        raise DatabaseConfigError("production requires the PostgreSQL-backed memory repository")
    if tasks is not None and is_production and not isinstance(tasks, PostgresTaskRepository):
        raise DatabaseConfigError("production requires the PostgreSQL-backed task repository")
    if (
        connectors is not None
        and is_production
        and not isinstance(connectors, PostgresConnectorRepository)
    ):
        raise DatabaseConfigError("production requires the PostgreSQL-backed connector repository")
    if (
        evaluations is not None
        and is_production
        and not isinstance(evaluations, PostgresEvaluationRepository)
    ):
        raise DatabaseConfigError("production requires the PostgreSQL-backed evaluation repository")
    if (
        knowledge is not None
        and is_production
        and not isinstance(knowledge, PostgresKnowledgeRepository)
    ):
        raise DatabaseConfigError("production requires the PostgreSQL-backed knowledge repository")
    if (
        handovers is not None
        and is_production
        and not isinstance(handovers, PostgresHandoverRepository)
    ):
        raise DatabaseConfigError("production requires the PostgreSQL-backed handover repository")
    if usage is not None and is_production and not isinstance(usage, PostgresUsageRepository):
        raise DatabaseConfigError("production requires the PostgreSQL-backed usage repository")
    if sandbox is not None and is_production and not isinstance(sandbox, PostgresSandboxRepository):
        raise DatabaseConfigError("production requires the PostgreSQL-backed sandbox repository")
    app = FastAPI(
        title="Nexoro API",
        version=__version__,
        # Interactive API docs are disabled in production.
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    app.state.directories = directories
    app.state.agent_repository = agents
    app.state.skill_repository = skills
    app.state.memory_repository = memory
    app.state.task_repository = tasks
    app.state.connector_repository = connectors
    app.state.tool_registry = tool_registry
    app.state.credential_cipher = credential_cipher
    app.state.channel_repository = channels
    app.state.admin_tenants = admin_tenants  # none: staff cannot create clients (503)
    app.state.owner_inviter = owner_inviter  # none: inviting an owner by email answers 503
    app.state.reply_repository = replies
    app.state.draft_ledger = draft_ledger  # owner reconciliation; none: those routes answer 503
    app.state.webhook_identities = webhook_identities  # who a verified delivery acts as, per tenant
    app.state.gmail_push = gmail_push  # (audience/service account/topic, Google's key source)
    app.state.evaluation_repository = evaluations
    app.state.evaluation_providers = tuple(evaluation_providers)
    app.state.knowledge_repository = knowledge
    app.state.handover_repository = handovers
    app.state.usage_repository = usage
    app.state.sandbox_repository = sandbox
    app.state.evidence = evidence  # none: pictures of an agent's work are not kept
    app.state.workspace_names = workspace_names  # none: reading or changing the name answers 503
    app.state.members = members  # none: the team page answers 503
    app.state.notices = notices  # none: read marks answer 503 and the bell shows none
    app.state.people = people  # none: names answer 503 and screens show none
    app.state.screen_client = screen_client  # none: no computer action can be approved
    app.state.file_repository = files
    app.state.file_storage = file_storage
    app.state.file_settings = file_settings
    app.state.uploads_allowed = uploads_allowed  # off: every route that takes a file answers 403
    app.state.tier_aliases = (
        dict(tier_aliases) if tier_aliases else None
    )  # tier -> gateway alias for turns
    app.state.readiness = dict(readiness or {})  # name -> check that raises when not usable
    # the deterministic rule extractor is the default; a deployer adds model-backed ones
    app.state.fact_extractors = (
        tuple(fact_extractors) if fact_extractors is not None else (RuleExtractor(),)
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # Log redaction (SEC-C4): after the handlers exist (``basicConfig`` above), so tokens, cookies
    # and Authorization values never reach a log line. Idempotent.
    install_redaction()
    register_auth_error_handlers(app)
    register_domain_error_handlers(app)
    register_entitlement_handler(app)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(client_router)
    app.include_router(
        channel_routes.webhook_router
    )  # unauthenticated by design: signature-verified
    app.include_router(phone_routes.router)
    app.include_router(channel_routes.gmail_webhook_router)
    app.include_router(
        channel_routes.channel_webhook_router
    )  # unauthenticated by design: Google OIDC
    app.include_router(admin_router)
    return app


app = create_app()
