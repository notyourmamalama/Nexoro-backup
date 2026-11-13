"""FastAPI application factory and ASGI entrypoint (``app.main:app``)."""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api import health, me
from app.api.admin import router as admin_router
from app.api.auth_errors import register_auth_error_handlers
from app.api.client import router as client_router
from app.core.config import Settings, get_settings
from app.core.security.redaction import install_redaction
from app.db.wiring import Directories, require_postgres_backed


def create_app(
    settings: Settings | None = None, *, directories: Directories | None = None
) -> FastAPI:
    """Build the API application. Tests pass explicit ``Settings``.

    ``directories`` is the ONLY way real user and membership directories reach the app (DS-1). The
    default, and the module-level ``app`` below, install none, so every request is refused until a
    composition root that holds approved database credentials and a signing key passes them in.
    In production only the PostgreSQL-backed directories are accepted.
    """
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    is_production = settings.environment == "production"
    if directories is not None and is_production:
        require_postgres_backed(directories)
    app = FastAPI(
        title="Nexoro API",
        version=__version__,
        # Interactive API docs are disabled in production.
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    app.state.directories = directories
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

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(client_router)
    app.include_router(admin_router)
    return app


app = create_app()
