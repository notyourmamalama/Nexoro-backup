# ruff: noqa: E501
"""The production composition root of the worker: everything the dispatcher needs, built from an
environment MAPPING and one database engine. Reuses the existing parts unchanged: the PostgreSQL
repositories, the sandbox manager and tool executor, ``build_production_runner`` (which refuses a
non-production boundary), the dispatcher, and the model gateway and escalation policy.

Secrets: the database password, the dispatcher signing key, the credential-encryption key and every
provider API key arrive as environment values and live only in the objects that must hold them.
Nothing here logs, returns or puts a secret in a readiness answer; errors name variables only.

Honest limits (recorded, not hidden):
- Dispatch targets are the explicit ``NEXORO_DISPATCH_TARGETS`` allow-list: the registry-only
  discovery is blocked by recorded approval procedures (see ``app.execution.dispatcher``).
- Isolation is the logical in-process sandbox unless ``NEXORO_SANDBOX_BACKEND=e2b`` selects the E2B microVM
  backend (then, and only then, the ``browser`` connector exists). The E2B key and the environment master key
  live only in the backend object; nothing here calls E2B until a task actually opens a sandbox.
- Only staging and production environments are accepted by ``runtime_from_environ``; development
  and test keep their own guarded composition (``app.db.composition``)."""

import logging
import os
import re
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.agents.postgres import PostgresAgentRepository
from app.comms.automation import MailboxAutomation
from app.comms.draft_postgres import PostgresDraftLedger
from app.comms.drafts import DraftJournal, LedgerDraftGate
from app.comms.gmail_sync import GmailSync
from app.comms.inbound import DraftPlanner, InboundRouter
from app.comms.postgres import PostgresChannelRepository
from app.comms.pubsub import load_push_config
from app.comms.replies import ReplyService
from app.comms.reply_postgres import PostgresReplyRepository
from app.comms.service import ChannelService, channel_guards
from app.comms.worker import InboundWorker
from app.connectors import agentidentity, agentidentity_phone, agentmail, crypto, gmail, slack
from app.connectors.browser import BrowserProvider
from app.connectors.computer import ComputerProvider
from app.connectors.executor import ToolExecutor
from app.connectors.postgres import PostgresConnectorRepository
from app.connectors.provider import Provider, ToolRegistry
from app.connectors.service import ConnectionService
from app.continuity.postgres import PostgresHandoverRepository
from app.continuity.service import AgentStateService, HandoverService
from app.core.env_files import BACKEND_DIR
from app.core.security.contracts import TenantPrincipal
from app.core.security.service_identity import ServiceIdentities, parse_targets
from app.db.bootstrap_config import app_role_settings_from_mapping
from app.db.engine import create_app_engine
from app.db.errors import DatabaseConfigError
from app.db.guard import refuse_staging_collision
from app.db.settings import DATABASE_SETTING_KEYS, database_settings_from_mapping
from app.db.tenant_context import TenantContextSigner
from app.db.wiring import KEY_ID_VARIABLE, Directories, build_directories, load_dispatcher_key
from app.execution.delegation import policy_from_aliases
from app.execution.dispatcher import (
    TARGETS_VARIABLE,
    Dispatcher,
    StaticTargetSource,
    TargetSource,
)
from app.execution.lease import (
    DEFAULT_HEARTBEAT_SECONDS,
    DEFAULT_LEASE_SECONDS,
    MAX_LEASE_SECONDS,
    MIN_LEASE_SECONDS,
    validate_timing,
)
from app.execution.production import build_production_runner
from app.execution.targets_db import DatabaseTargetSource
from app.files.context import DocumentContext, DocumentServices
from app.files.postgres import PostgresFileRepository
from app.files.service import FileService
from app.files.wiring import limits_from_environ, settings_from_environ, storage_from_environ
from app.knowledge.postgres import PostgresKnowledgeRepository
from app.knowledge.retrieval import ContextBuilder
from app.llm.config import (
    ESCALATION_VARIABLE,
    ModelConfigError,
    ModelSettings,
    build_escalation,
    build_gateway,
    load_model_settings,
    missing_keys,
)
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.memory.service import MemoryService
from app.memory.turns import TurnService
from app.monitoring.alerts import Alerts, alerts_from_environ
from app.sandbox.backend import InProcessBackend, SandboxBackend
from app.sandbox.context import ActiveSandboxes
from app.sandbox.desktop_postgres import PostgresDesktopRepository
from app.sandbox.e2b_backend import (
    E2BBackend,
    E2BConfigError,
    E2BSettings,
    Resolver,
    Sdk,
    resolve_ipv4,
)
from app.sandbox.postgres import PostgresSandboxRepository
from app.sandbox.screen_view import ScreenServer, server_from_environ
from app.sandbox.service import SandboxManager
from app.skills.postgres import PostgresSkillRepository
from app.tasks.evidence import evidence_enabled, hourly
from app.tasks.evidence_postgres import PostgresEvidence
from app.tasks.models import Task
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.service import TaskService
from app.usage.postgres import PostgresUsageRepository
from app.usage.service import UsageService

# "database": serve the clients listed by nexoro_admin.dispatch_targets() (dp1_0001); unset: the explicit
# NEXORO_DISPATCH_TARGETS list. Setting both is refused.
logger = logging.getLogger("nexoro.worker")

SOURCE_VARIABLE = "NEXORO_DISPATCH_SOURCE"
WORKER_NAME_VARIABLE = "NEXORO_WORKER_NAME"
POLL_VARIABLE = "NEXORO_WORKER_POLL_SECONDS"
MAX_RUNS_VARIABLE = "NEXORO_WORKER_MAX_RUNS"
BACKOFF_VARIABLE = "NEXORO_WORKER_BACKOFF_SECONDS"
LEASE_VARIABLE = "NEXORO_TASK_LEASE_SECONDS"
HEARTBEAT_VARIABLE = "NEXORO_TASK_HEARTBEAT_SECONDS"
INBOUND_BATCH_VARIABLE = "NEXORO_INBOUND_BATCH"
INBOUND_LEASE_VARIABLE = "NEXORO_INBOUND_LEASE_SECONDS"
# S4-T21: pull Agent Identity mailboxes and plan their emails on a schedule. UNSET or empty = OFF (the default);
# a number of seconds (5 to 3600) between pulls of one mailbox turns it on. Needs NEXORO_WEBHOOK_TARGETS.
MAILBOX_PULL_VARIABLE = "NEXORO_MAILBOX_PULL_SECONDS"
APP_PASSWORD_VARIABLE = "NEXORO_APP_DB_PASSWORD"  # noqa: S105 - a variable name, not a credential
_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
RUNTIME_ENVIRONMENTS = frozenset({"staging", "production"})
SANDBOX_BACKEND_VARIABLE = "NEXORO_SANDBOX_BACKEND"  # unset or in_process (default) | e2b
SANDBOX_KEY_VARIABLE = "NEXORO_SANDBOX_ENV_KEY"  # the environment master key: 64+ hex characters
DESKTOPS_VARIABLE = (
    "NEXORO_DESKTOPS"  # on: agents may use a desktop (needs e2b, a template with a screen)
)
PLATFORM_EGRESS_VARIABLE = (
    "NEXORO_SANDBOX_PLATFORM_EGRESS"  # comma-separated hosts any tenant may allow
)
BACKENDS = ("in_process", "e2b")


class NotReadyError(Exception):
    """A readiness check failed. The message is never shown; only the check's name is."""


@dataclass
class Runtime:
    dispatcher: Dispatcher
    checks: dict[str, Callable[[], None]]
    worker: str
    poll_seconds: float
    engine: Engine
    inbound: InboundWorker | None = None  # present only when webhook identities are configured
    alerts: Alerts | None = None
    screens: ScreenServer | None = None  # present only when the approver's screen view is set up
    watch: Callable[[], object] | None = None  # ends overdue machines, deletes old pictures

    def close(self) -> None:
        if self.screens is not None:
            self.screens.stop()
        self.engine.dispose()


def _number(
    environ: Mapping[str, str], name: str, default: float, low: float, high: float
) -> float:
    raw = environ.get(name, "")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise DatabaseConfigError(f"{name} is not a number") from None
    if not low <= value <= high:
        raise DatabaseConfigError(f"{name} must be between {low} and {high}")
    return value


def worker_name(environ: Mapping[str, str]) -> str:
    """A distinct name per process (claims are fenced by it): configured, else host and pid."""
    name = environ.get(WORKER_NAME_VARIABLE) or f"{socket.gethostname()}-{os.getpid()}"
    name = re.sub(r"[^A-Za-z0-9._-]", "-", name)[:64]
    if not _NAME.fullmatch(name):
        raise DatabaseConfigError(f"{WORKER_NAME_VARIABLE} is not a valid worker name")
    return name


def sandbox_backend_name(environ: Mapping[str, str]) -> str:
    name = environ.get(SANDBOX_BACKEND_VARIABLE, "").strip().lower() or "in_process"
    if name not in BACKENDS:
        raise DatabaseConfigError(
            f"{SANDBOX_BACKEND_VARIABLE} must be one of {', '.join(BACKENDS)}"
        )
    return name


def desktops_enabled(environ: Mapping[str, str]) -> bool:
    value = environ.get(DESKTOPS_VARIABLE, "").strip().lower()
    if value not in ("", "off", "on"):
        raise DatabaseConfigError(f"{DESKTOPS_VARIABLE} must be on or off")
    if value == "on" and sandbox_backend_name(environ) != "e2b":
        raise DatabaseConfigError(f"{DESKTOPS_VARIABLE}=on needs {SANDBOX_BACKEND_VARIABLE}=e2b")
    return value == "on"


def build_sandbox_backend(
    environ: Mapping[str, str], sdk: Sdk | None = None, resolver: Resolver = resolve_ipv4
) -> tuple[SandboxBackend, bytes | None]:
    """(backend, environment master key). E2B only when asked for, and then fully configured or refused:
    a missing or malformed value raises naming the variable (never its value). Connects to nothing."""
    if sandbox_backend_name(environ) == "in_process":
        return InProcessBackend(profile="production"), None
    try:
        master = bytes.fromhex(environ.get(SANDBOX_KEY_VARIABLE, "").strip())
    except ValueError:
        raise DatabaseConfigError(f"{SANDBOX_KEY_VARIABLE} must be hexadecimal") from None
    if len(master) < 32:
        raise DatabaseConfigError(
            f"{SANDBOX_KEY_VARIABLE} must be at least 32 bytes (64 hex characters)"
        )
    try:
        settings = E2BSettings.from_environ(environ)
        backend = E2BBackend(
            settings, master, sdk=sdk, resolver=resolver, profile="production", environ=environ
        )
    except E2BConfigError as refused:
        raise DatabaseConfigError(f"{SANDBOX_BACKEND_VARIABLE}=e2b: {refused.code}") from None
    return backend, master


def build_connector_catalog(
    environ: Mapping[str, str],
) -> tuple[crypto.CredentialCipher | None, ToolRegistry]:
    """The credential cipher and the provider catalog from ``environ`` (half-set values raise,
    naming the variable). Shared by the worker and the API so both see the same providers. The ``browser``
    connector is listed only when a real environment backend (E2B) is selected, and ``computer`` only when
    desktops are switched on: a connector that cannot work must not appear to be available."""
    providers: list[Provider] = [
        gmail.GmailProvider(gmail.load_config(environ)),
        agentmail.AgentMailProvider(),
        agentidentity.AgentIdentityProvider(),
        slack.SlackProvider(),
        agentidentity_phone.AgentIdentityPhoneProvider(),
    ]
    if sandbox_backend_name(environ) == "e2b":
        providers.append(BrowserProvider())
    if desktops_enabled(environ):
        providers.append(ComputerProvider())
    return crypto.load_cipher(environ), ToolRegistry(providers)


def database_check(engine: Engine) -> Callable[[], None]:
    def database() -> None:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:
            raise NotReadyError from None  # the driver's message may name hosts: never kept

    return database


def dispatch_identity_check(dispatcher: Dispatcher) -> Callable[[], None]:
    """Ready only if every dispatch target resolves to a usable service identity through the database (which
    also proves the dispatcher's signing key is loaded and accepted there)."""

    def identities() -> None:
        try:
            unusable = dispatcher.unusable_targets()
        except Exception:  # the driver's message may name hosts or users: never kept
            raise NotReadyError from None
        if unusable:
            raise NotReadyError

    return identities


def model_keys_check(models: ModelSettings, environ: Mapping[str, str]) -> Callable[[], None]:
    def model_keys() -> None:
        if missing_keys(models, environ):
            raise NotReadyError

    return model_keys


def build_runtime(
    environ: Mapping[str, str],
    engine: Engine,
    *,
    worker: str | None = None,
    sandbox_sdk: Sdk | None = None,
) -> Runtime:
    """Wire the worker over ``engine`` (the ``nexoro_app`` identity). Connects to nothing."""
    key = load_dispatcher_key(environ, environ.get(KEY_ID_VARIABLE))
    if key is None:
        raise DatabaseConfigError("NEXORO_DISPATCHER_KEY_ID and NEXORO_DISPATCHER_KEY are not set")
    source = environ.get(SOURCE_VARIABLE, "").strip()
    if source not in ("", "database"):
        raise DatabaseConfigError(f"{SOURCE_VARIABLE} may only be 'database'")
    if source and environ.get(TARGETS_VARIABLE, "").strip():
        raise DatabaseConfigError(f"{SOURCE_VARIABLE} and {TARGETS_VARIABLE} are both set")
    targets: TargetSource = StaticTargetSource.from_environ(environ)
    if not source and not targets.targets():
        raise DatabaseConfigError(f"{TARGETS_VARIABLE} lists no tenant to serve")
    models = load_model_settings(environ)
    if models is None and environ.get(ESCALATION_VARIABLE, "").strip():
        raise ModelConfigError(f"{ESCALATION_VARIABLE} needs model routes to escalate between")
    if models is not None:  # numbers only: shows which limits this process really started with
        logger.info(
            "token limits: per request=%s, escalation=%s, platform=%s",
            models.token_budget,
            models.escalation.token_budget if models.escalation else None,
            models.platform_token_limit,
        )
    directories = build_directories(engine, key)  # refuses the transaction pooler
    signer = TenantContextSigner(key)
    if source:
        targets = DatabaseTargetSource(engine, signer)
    agents = PostgresAgentRepository(engine, signer)
    skills = PostgresSkillRepository(engine, signer)
    tasks = PostgresTaskRepository(engine, signer)
    connectors = PostgresConnectorRepository(engine, signer)
    memories = PostgresMemoryRepository(engine, signer)
    memory = MemoryService(memories, agents)
    cipher, registry = build_connector_catalog(environ)
    connection_service = ConnectionService(connectors, registry, cipher, agents=agents)
    usage = UsageService(
        PostgresUsageRepository(engine, signer),
        tasks,
        price_book=models.price_book if models is not None else None,
    )
    active = (
        ActiveSandboxes()
    )  # shared by the executor (which enforces) and the manager (which writes)
    channel_repository = PostgresChannelRepository(engine, signer)
    draft_ledger = PostgresDraftLedger(engine, signer)
    agentidentity.bind_draft_gate(registry, LedgerDraftGate(channel_repository, draft_ledger))
    channel_service = ChannelService(channel_repository, connection_service, registry, agents)
    # its manager exists only further down; nothing asks before the worker starts it
    screens = server_from_environ(
        environ,
        lambda *who: sandbox.view(*who),
        lambda *who: sandbox.watch(*who),
        lambda *who: sandbox.ask_pause(*who),
        lambda *what: sandbox.control(*what),
    )
    executor = ToolExecutor(
        connectors, registry, connection_service, agents, skills, tasks,
        usage=usage, sandboxes=active,
        resource_guards={
            agentmail.CONNECTOR_ID: channel_service.guard,
            agentidentity.CONNECTOR_ID: channel_service.guard,
            gmail.SEND_TOOL: channel_service.guard,
            **channel_guards(registry, channel_service.guard),
        },
        journal=DraftJournal(channel_repository, draft_ledger),
        screen_review=screens is not None,
    )  # fmt: skip
    backend, environment_key = build_sandbox_backend(environ, sandbox_sdk)
    sandbox = SandboxManager(
        PostgresSandboxRepository(engine, signer),
        executor,
        backend,
        registry=active,
        environment_key=environment_key,
        platform_egress=[
            h for h in environ.get(PLATFORM_EGRESS_VARIABLE, "").split(",") if h.strip()
        ],
        desktops=PostgresDesktopRepository(engine, signer) if desktops_enabled(environ) else None,
    )
    gateway = build_gateway(models, environ) if models is not None else None
    escalation = (
        build_escalation(models.escalation) if models is not None and models.escalation else None
    )
    file_repository = PostgresFileRepository(engine, signer)
    file_storage = storage_from_environ(environ)
    file_service = (
        FileService(file_repository, file_storage, memory, settings_from_environ(environ))
        if file_storage is not None
        else None
    )
    documents = (
        DocumentServices(
            DocumentContext(file_repository, limits_from_environ(environ)), file_service
        )
        if file_service is not None
        else None
    )
    turns = TurnService(memory, files=file_service)
    alerts = alerts_from_environ(environ)

    def on_failed(principal: TenantPrincipal, task: Task, code: str) -> None:
        """Failures found outside a run: a lapsed claim, a missing agent. A run reports its own."""
        alerts.failed(code)
        turns.record_failure(principal, task, code)

    # without the task records: a run's earlier steps and children already reach it in its prompts
    context = ContextBuilder(memories, PostgresKnowledgeRepository(engine, signer))
    task_service = TaskService(tasks, agents, skills, memory, context, on_failed=on_failed)
    lease_seconds = int(
        _number(
            environ, LEASE_VARIABLE, DEFAULT_LEASE_SECONDS, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )
    )
    heartbeat_seconds = _number(environ, HEARTBEAT_VARIABLE, DEFAULT_HEARTBEAT_SECONDS, 0.5, 1200)
    try:
        validate_timing(lease_seconds, heartbeat_seconds)
    except ValueError as error:  # names the variables, never values
        raise DatabaseConfigError(f"{HEARTBEAT_VARIABLE}/{LEASE_VARIABLE}: {error}") from None
    evidence, keeping = PostgresEvidence(engine, signer), evidence_enabled(environ)
    clean_up = hourly(evidence.purge, quiet=not keeping)
    runner = build_production_runner(
        task_service,
        executor,
        sandbox,
        HandoverService(PostgresHandoverRepository(engine, signer), tasks),
        AgentStateService(memory, tasks, memories, connectors),
        usage,
        model=gateway,
        escalation=escalation,
        conversations=turns,
        token_budget=models.token_budget if models is not None else None,
        platform_token_limit=models.platform_token_limit if models is not None else None,
        delegation=policy_from_aliases(models.tier_aliases) if models is not None else None,
        lease_seconds=lease_seconds,
        heartbeat_seconds=heartbeat_seconds,
        documents=documents,
        evidence=evidence if keeping else None,
    )

    def watch() -> int:
        clean_up()  # first: it never raises
        return runner.end_due()

    name = worker or worker_name(environ)
    dispatcher = Dispatcher(
        targets,
        directories.users,
        directories.memberships,
        runner,
        worker=name,
        max_runs_per_tenant=int(_number(environ, MAX_RUNS_VARIABLE, 3, 1, 50)),
        backoff_seconds=_number(environ, BACKOFF_VARIABLE, 300.0, 1, 3600),
        files=file_service.process_pending if file_service is not None else None,
        look=lambda principal: alerts.look(tasks, principal),
    )

    checks: dict[str, Callable[[], None]] = {
        "database": database_check(engine),
        "lease_timing": lambda: validate_timing(lease_seconds, heartbeat_seconds),
        "dispatch_identity": dispatch_identity_check(dispatcher),
    }
    if models is not None:
        checks["model_keys"] = model_keys_check(models, environ)
    inbound = _inbound_worker(
        environ, engine, signer, directories, targets, name, agents, task_service, models,
        tasks, skills, registry, connectors, connection_service, channel_service, executor,
    )  # fmt: skip
    return Runtime(
        dispatcher,
        checks,
        name,
        _number(environ, POLL_VARIABLE, 2.0, 0.1, 300),
        engine,
        inbound,
        alerts,
        screens,
        watch,
    )


def _inbound_worker(
    environ: Mapping[str, str],
    engine: Engine,
    signer: TenantContextSigner,
    directories: Directories,
    dispatch_targets: TargetSource,
    worker: str,
    agents: PostgresAgentRepository,
    tasks: TaskService,
    models: ModelSettings | None,
    task_repository: PostgresTaskRepository,
    skills: PostgresSkillRepository,
    registry: ToolRegistry,
    connectors: PostgresConnectorRepository,
    connection_service: ConnectionService,
    channel_service: ChannelService,
    executor: ToolExecutor,
) -> InboundWorker | None:
    """The scheduled inbound sweeper, or None when no webhook identity is configured. It uses the
    SAME router as the webhook route, the model aliases of the existing model configuration (none
    configured: events retry with backoff, never dropped), and per-tenant service identities that
    may not be the dispatcher's own."""
    targets = parse_targets(environ)
    if not targets:
        return None
    identities = ServiceIdentities(
        targets,
        directories.users,
        directories.memberships,
        # shortcut: only an explicit list is known at start-up; from the database the role check (a dispatcher
        # user is exactly `member`, a webhook identity `viewer`) is the guard. Upgrade: re-check each pass.
        forbidden_users=frozenset(
            t.service_user_id
            for t in (
                dispatch_targets.targets()
                if isinstance(dispatch_targets, StaticTargetSource)
                else ()
            )
        ),
    )
    channels = PostgresChannelRepository(engine, signer)
    replies = ReplyService(
        PostgresReplyRepository(engine, signer),
        channels,
        agents,
        tasks,
        task_repository,
        skills,
        registry,
        connectors=connectors,
    )
    router = InboundRouter(
        channels,
        agents,
        tasks,
        dict(models.tier_aliases) if models is not None else {},
        usage=UsageService(PostgresUsageRepository(engine, signer), task_repository),
        connectors=connectors,
    )
    push = load_push_config(environ)
    google = registry.provider(gmail.CONNECTOR_ID)
    sync = (
        GmailSync(channels, connectors, connection_service, google, push.topic)
        if push is not None and isinstance(google, gmail.GmailProvider)
        else None
    )
    interval = (
        _number(environ, MAILBOX_PULL_VARIABLE, 60.0, 5.0, 3600.0)
        if environ.get(MAILBOX_PULL_VARIABLE, "").strip()
        else None
    )  # OFF unless the deployment sets it
    mailbox = (
        MailboxAutomation(
            channels,
            channel_service,
            DraftPlanner(
                channels, agents, tasks, executor, dict(models.tier_aliases) if models else {}
            ),
            pull_seconds=interval,
        )
        if interval is not None
        else None
    )
    return InboundWorker(
        identities,
        router,
        worker=worker,
        batch=int(_number(environ, INBOUND_BATCH_VARIABLE, 20, 1, 200)),
        lease_seconds=int(_number(environ, INBOUND_LEASE_VARIABLE, 120, 10, 3600)),
        replies=replies,
        gmail=sync,
        mailbox=mailbox,
    )


def runtime_from_environ(
    environ: Mapping[str, str] | None = None, backend_dir: Path = BACKEND_DIR
) -> Runtime:
    """The worker for a staging or production deployment. Database settings, the ``nexoro_app``
    password, signing keys and provider keys all come from ``environ`` (the process environment).
    TLS verify-full and the libpq-environment refusal are the existing engine's, unchanged."""
    env = dict(os.environ if environ is None else environ)
    settings = database_settings_from_mapping({k: env.get(k, "") for k in DATABASE_SETTING_KEYS})
    if settings.environment not in RUNTIME_ENVIRONMENTS:
        raise DatabaseConfigError("the worker runs only with ENVIRONMENT=staging or production")
    refuse_staging_collision(
        settings, backend_dir
    )  # a staging worker never targets test or production
    app_role = app_role_settings_from_mapping(
        {APP_PASSWORD_VARIABLE: env.get(APP_PASSWORD_VARIABLE, "")}
    )
    engine = create_app_engine(settings, app_role, backend_dir)
    try:
        return build_runtime(env, engine)
    except BaseException:
        engine.dispose()
        raise
