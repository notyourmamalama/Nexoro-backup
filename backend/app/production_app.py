"""The production API composition root:

    uvicorn app.production_app:create_production_app --factory

It builds the real application from the process environment and ONE ``nexoro_app`` engine: the
PostgreSQL directories and repositories, the provider catalog and credential cipher, the token
verifier, and the readiness checks. It reuses ``create_app`` and every existing service unchanged;
the authentication, tenant-context, authorization and sandbox rules are the ones those already
enforce (this module adds no route and no bypass).

Fail closed: any missing or invalid setting stops startup with ``StartupRefusedError`` (there is
no fallback to an app with no directories or no verifier). The refusal message is built
only from this code's own configuration errors, which name variables and never values; any other
exception is reduced to its type name, so a driver or library message can never leak a credential.

Responsibilities, kept apart:
- ``/health`` is liveness only: the process answers.
- ``/ready`` runs the registered checks: ``database`` (a round trip as ``nexoro_app``), ``auth``
  (the token verifier is configured) and, when model routes are set here, ``model_config`` and
  ``model_keys`` (the provider key variables hold a value). It lists check names and booleans only.

Only staging and production are accepted. Development and test keep their own guarded composition
(``app.db.composition``)."""

import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.engine import Engine

from app.admin.invites import SupabaseInviter
from app.admin.postgres import PostgresAdminTenantRepository
from app.agents.postgres import PostgresAgentRepository
from app.api.deps import get_token_verifier
from app.comms.draft_postgres import PostgresDraftLedger
from app.comms.postgres import PostgresChannelRepository
from app.comms.reply_postgres import PostgresReplyRepository
from app.connectors.postgres import PostgresConnectorRepository
from app.continuity.postgres import PostgresHandoverRepository
from app.core.config import Settings
from app.core.env_files import BACKEND_DIR
from app.core.security.contracts import TokenVerifier
from app.core.security.service_identity import ServiceIdentities, parse_targets
from app.core.security.signature import build_token_verifier
from app.db.bootstrap_config import app_role_settings_from_mapping
from app.db.engine import create_app_engine
from app.db.errors import DatabaseConfigError
from app.db.guard import refuse_staging_collision
from app.db.settings import DATABASE_SETTING_KEYS, database_settings_from_mapping
from app.db.tenant_context import TenantContextSigner
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE, build_directories, load_context_key
from app.evaluation.postgres import PostgresEvaluationRepository
from app.execution.dispatcher import StaticTargetSource
from app.execution.runtime import (
    APP_PASSWORD_VARIABLE,
    RUNTIME_ENVIRONMENTS,
    NotReadyError,
    build_connector_catalog,
    database_check,
    model_keys_check,
)
from app.files.postgres import PostgresFileRepository
from app.files.wiring import settings_from_environ, storage_from_environ, uploads_from_environ
from app.knowledge.postgres import PostgresKnowledgeRepository
from app.llm.config import ModelConfigError, load_model_settings
from app.members import PostgresMembers
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.notices import PostgresNotices
from app.people import PostgresPeople
from app.sandbox.postgres import PostgresSandboxRepository
from app.sandbox.screen_view import client_from_environ
from app.skills.postgres import PostgresSkillRepository
from app.tasks.evidence import evidence_enabled
from app.tasks.evidence_postgres import PostgresEvidence
from app.tasks.postgres import PostgresTaskRepository
from app.usage.postgres import PostgresUsageRepository
from app.workspace_names import PostgresWorkspaceNames

logger = logging.getLogger("nexoro.startup")


class StartupRefusedError(RuntimeError):
    """The API will not start. The message names a variable or a type, never a value."""


def _auth_check(verifier: TokenVerifier) -> Callable[[], None]:
    """Authentication is ready only if the issuer's signing keys can be had NOW (a wrong
    SUPABASE_URL or an unreachable key set would otherwise leave ``/ready`` green while every
    login fails). Uses the app's own verifier, so its key cache is shared across probes."""

    def auth() -> None:
        ready = getattr(verifier, "ready", None)
        if ready is None:
            return  # a verifier that cannot report readiness: configuration is all there is
        try:
            ready()
        except Exception:  # the reason (a URL, a status) is never shown
            raise NotReadyError from None

    return auth


def build_api(environ: Mapping[str, str], engine: Engine, settings: Settings) -> FastAPI:
    """The application over ``engine``. Connects to nothing; every refusal raises first."""
    key = load_context_key(environ)
    if key is None:
        raise DatabaseConfigError(f"{KEY_ID_VARIABLE} and {KEY_VARIABLE} are not set")
    verifier = build_token_verifier(settings)
    if verifier is None:  # no issuer or no algorithm: nothing could ever authenticate
        raise DatabaseConfigError(
            "access-token verification is not configured (SUPABASE_URL or AUTH_JWT_ISSUER, "
            "and AUTH_JWT_ALGORITHMS)"
        )
    models = load_model_settings(environ)  # validated even when the API itself never calls a model
    cipher, registry = build_connector_catalog(environ)
    directories = build_directories(engine, key)  # refuses the transaction pooler
    signer = TenantContextSigner(key)
    from app.main import create_app  # local: importing app.main builds the default app

    checks: dict[str, Callable[[], None]] = {
        "database": database_check(engine),
        "auth": _auth_check(verifier),
    }
    if models is not None:
        checks["model_config"] = lambda: None  # parsed above: a bad value never gets this far
        checks["model_keys"] = model_keys_check(models, environ)
    # Who the platform acts as for one tenant: the viewer-only service identity named in
    # NEXORO_WEBHOOK_TARGETS, never the dispatcher's own user. It creates the send task of an edited
    # email and accepts verified inbound deliveries. With no target configured every tenant resolves
    # to None and those routes stay unavailable (503), as before.
    identities = ServiceIdentities(
        parse_targets(environ),
        directories.users,
        directories.memberships,
        forbidden_users=frozenset(
            t.service_user_id for t in StaticTargetSource.from_environ(environ).targets()
        ),
    )
    inviter = (
        SupabaseInviter(
            settings.supabase_url, settings.supabase_service_role_key, settings.invite_redirect_url
        )
        if settings.supabase_url and settings.supabase_service_role_key
        else None
    )
    app = create_app(
        settings,
        directories=directories,
        agents=PostgresAgentRepository(engine, signer),
        skills=PostgresSkillRepository(engine, signer),
        memory=PostgresMemoryRepository(engine, signer),
        tasks=PostgresTaskRepository(engine, signer),
        connectors=PostgresConnectorRepository(engine, signer),
        tool_registry=registry,
        credential_cipher=cipher,
        evaluations=PostgresEvaluationRepository(engine, signer),
        knowledge=PostgresKnowledgeRepository(engine, signer),
        handovers=PostgresHandoverRepository(engine, signer),
        usage=PostgresUsageRepository(engine, signer),
        sandbox=PostgresSandboxRepository(engine, signer),
        files=PostgresFileRepository(engine, signer),
        channels=PostgresChannelRepository(engine, signer),
        admin_tenants=PostgresAdminTenantRepository(engine, signer),
        owner_inviter=inviter,
        replies=PostgresReplyRepository(engine, signer),
        draft_ledger=PostgresDraftLedger(engine, signer),
        file_storage=storage_from_environ(environ),
        file_settings=settings_from_environ(environ),
        uploads_allowed=uploads_from_environ(environ),
        readiness=checks,
        tier_aliases=models.tier_aliases if models is not None else None,
        webhook_identities=identities.resolve,
        screen_client=client_from_environ(environ),
        evidence=PostgresEvidence(engine, signer) if evidence_enabled(environ) else None,
        workspace_names=PostgresWorkspaceNames(engine, signer),
        members=PostgresMembers(engine, signer),
        people=PostgresPeople(engine, signer),
        notices=PostgresNotices(engine, signer),
    )
    # the verifier built from THESE settings, not whatever the process-wide cache would build
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    return app


def create_production_app(
    environ: Mapping[str, str] | None = None, backend_dir: Path = BACKEND_DIR
) -> FastAPI:
    """The production ASGI factory. See the module docstring for the guarantees."""
    env = dict(os.environ if environ is None else environ)
    engine: Engine | None = None
    try:
        database = database_settings_from_mapping(
            {k: env.get(k, "") for k in DATABASE_SETTING_KEYS}
        )
        if database.environment not in RUNTIME_ENVIRONMENTS:
            raise DatabaseConfigError("the API runs only with ENVIRONMENT=staging or production")
        refuse_staging_collision(
            database, backend_dir
        )  # a staging API never targets test or production
        settings = Settings(_env_file=None)  # the process environment only: never a dotenv file
        if settings.environment != database.environment:
            raise DatabaseConfigError("ENVIRONMENT disagrees between API and database settings")
        app_role = app_role_settings_from_mapping(
            {APP_PASSWORD_VARIABLE: env.get(APP_PASSWORD_VARIABLE, "")}
        )
        engine = create_app_engine(database, app_role, backend_dir)
        return build_api(env, engine, settings)
    except (DatabaseConfigError, ModelConfigError) as refused:
        # our own errors name variables and problem classes, never values
        if engine is not None:
            engine.dispose()
        logger.error("startup refused: %s", refused)
        raise StartupRefusedError(f"production configuration refused: {refused}") from None
    except Exception as unexpected:
        if engine is not None:
            engine.dispose()
        logger.error("startup refused: %s", type(unexpected).__name__)  # the type only
        raise StartupRefusedError(
            f"production configuration refused ({type(unexpected).__name__})"
        ) from None
