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


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API application. Tests pass explicit ``Settings``."""
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    is_production = settings.environment == "production"
    app = FastAPI(
        title="Nexoro API",
        version=__version__,
        # Interactive API docs are disabled in production.
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # Worker A's install_redaction() call goes here at integration (log redaction). Not on this
    # branch: the function does not exist yet.
    register_auth_error_handlers(app)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(client_router)
    app.include_router(admin_router)
    return app


app = create_app()
