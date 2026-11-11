"""Synchronous SQLAlchemy engine and session factories, and the read-only transaction helper.

Rules (Stage 1.1, director decisions A-D, plus the Stage 1.1 security-review fixes):
- **Synchronous** SQLAlchemy + psycopg 3. Never call these from inside an ``async def`` endpoint;
  use plain ``def`` endpoints/dependencies (FastAPI runs them in a thread pool).
- **Lazy**: building an engine never opens a connection. SQLAlchemy connects on first use only.
- ``hide_parameters=True`` and ``echo=False`` always; ``pool_pre_ping=True`` for pooled engines.
- **TLS verify-full** with the Supabase root CA, minimum TLS 1.2, GSSAPI encryption disabled. There
  is no option to weaken TLS. The CA file must parse as at least one CA certificate.
- **libpq environment variables that could alter TLS or connection routing are refused**, both when
  the engine is built and again immediately before every connection attempt.
- This admin engine connects as the Supabase ``postgres`` role (``BYPASSRLS``). It is for migrations
  and bootstrap only and must never carry application traffic.
"""

import os
import ssl
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.env_files import BACKEND_DIR
from app.db.bootstrap_config import AppRoleSettings
from app.db.errors import DatabaseConfigError
from app.db.settings import DatabaseSettings
from app.db.url import build_admin_url, build_app_url

TLS_MODE = "verify-full"
MIN_TLS_VERSION = "TLSv1.2"

# libpq reads these from the process environment. Explicit connection parameters take precedence for
# the TLS ones we set, but any of them being present indicates an environment that could change TLS
# behaviour or connection routing, so the engine refuses to proceed (fail closed).
# Per-variable rationale (enforced explicitly vs would otherwise apply): docs/SECURITY_PLAN.md 4.13
FORBIDDEN_LIBPQ_ENV = (
    "PGSSLMODE",
    "PGREQUIRESSL",
    "PGSSLROOTCERT",
    "PGSSLCRL",
    "PGSSLCRLDIR",
    "PGSSLSNI",
    "PGSSLNEGOTIATION",
    "PGSSLMINPROTOCOLVERSION",
    "PGSSLMAXPROTOCOLVERSION",
    "PGGSSENCMODE",
    "PGOPTIONS",
    "PGHOSTADDR",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGSYSCONFDIR",
)

_ENFORCED_CONNECT_ARGS = {
    "sslmode": TLS_MODE,
    "ssl_min_protocol_version": MIN_TLS_VERSION,
    "gssencmode": "disable",
}


def check_libpq_environment(environ: Mapping[str, str] | None = None) -> None:
    """Raise if any libpq environment variable that could weaken TLS or reroute is set."""
    env = os.environ if environ is None else environ
    present = sorted(name for name in FORBIDDEN_LIBPQ_ENV if env.get(name))
    if present:
        raise DatabaseConfigError(
            "Refusing to connect: libpq environment variables are set that could alter TLS or "
            f"routing: {', '.join(present)}. Unset them."
        )


def _checked_root_cert(settings: DatabaseSettings, backend_dir: Path) -> Path:
    """Return the CA file path after proving it parses as at least one CA certificate."""
    path = settings.resolved_ssl_root_cert(backend_dir)
    if not path.is_file():
        raise DatabaseConfigError(
            "TLS root certificate not found (DATABASE_SSL_ROOT_CERT); refusing to connect without "
            "verify-full. See backend/certs/README.md"
        )
    try:
        context = ssl.create_default_context(cafile=str(path))
    except (ssl.SSLError, ValueError, OSError):
        raise DatabaseConfigError(
            "TLS root certificate could not be parsed as a certificate (DATABASE_SSL_ROOT_CERT)"
        ) from None
    if context.cert_store_stats().get("x509_ca", 0) < 1:
        raise DatabaseConfigError(
            "TLS root certificate file contains no CA certificate (DATABASE_SSL_ROOT_CERT)"
        )
    return path


def connect_args(settings: DatabaseSettings, backend_dir: Path = BACKEND_DIR) -> dict[str, Any]:
    """libpq connection arguments, with TLS settings that cannot be weakened."""
    root_cert = _checked_root_cert(settings, backend_dir)
    return {
        **_ENFORCED_CONNECT_ARGS,
        "sslrootcert": str(root_cert),
        "connect_timeout": settings.connect_timeout_seconds,
        "application_name": settings.application_name,
    }


def engine_options(settings: DatabaseSettings, backend_dir: Path = BACKEND_DIR) -> dict[str, Any]:
    """Keyword arguments for a pooled ``create_engine``. Exposed separately for unit tests."""
    return {
        "echo": False,
        "hide_parameters": True,
        "pool_pre_ping": True,
        "pool_size": settings.pool_size,
        "max_overflow": settings.max_overflow,
        "pool_timeout": settings.pool_timeout_seconds,
        "pool_recycle": settings.pool_recycle_seconds,
        "connect_args": connect_args(settings, backend_dir),
    }


def _install_connect_guard(engine: Engine) -> None:
    """Re-check the environment and the TLS arguments immediately before every connection."""

    @event.listens_for(engine, "do_connect")
    def _guard(dialect: Any, conn_rec: Any, cargs: Any, cparams: dict[str, Any]) -> None:
        check_libpq_environment()
        for key, value in _ENFORCED_CONNECT_ARGS.items():
            if cparams.get(key) != value:
                raise DatabaseConfigError(f"Refusing to connect: TLS argument '{key}' was altered")
        if not cparams.get("sslrootcert"):
            raise DatabaseConfigError("Refusing to connect: TLS root certificate is not set")


def create_admin_engine(
    settings: DatabaseSettings,
    backend_dir: Path = BACKEND_DIR,
    *,
    for_migrations: bool = False,
) -> Engine:
    """Build (but do not connect) the admin engine for migrations/bootstrap.

    ``for_migrations=True`` uses ``NullPool`` (one short-lived connection per Alembic run); TLS,
    logging and environment protections are identical.
    """
    check_libpq_environment()
    url = build_admin_url(settings)
    if for_migrations:
        engine = create_engine(
            url,
            poolclass=NullPool,
            echo=False,
            hide_parameters=True,
            connect_args=connect_args(settings, backend_dir),
        )
    else:
        engine = create_engine(url, **engine_options(settings, backend_dir))
    _install_connect_guard(engine)
    return engine


def create_app_engine(
    settings: DatabaseSettings,
    app_settings: AppRoleSettings,
    backend_dir: Path = BACKEND_DIR,
) -> Engine:
    """Build (but do not connect) the engine for the ``nexoro_app`` role (application traffic).

    Identical TLS verify-full, certificate, libpq-environment, pre-connect and logging protections
    as the admin engine; only the credentials differ (``nexoro_app.<ref>``, NOBYPASSRLS).
    """
    check_libpq_environment()
    engine = create_engine(
        build_app_url(settings, app_settings), **engine_options(settings, backend_dir)
    )
    _install_connect_guard(engine)
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to ``engine``. Sessions are created lazily and connect on first use."""
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


@contextmanager
def read_only_transaction(engine: Engine) -> Iterator[Connection]:
    """Yield a connection inside a transaction that PostgreSQL enforces as READ ONLY.

    ``SET TRANSACTION READ ONLY`` is the first statement this helper issues. With ``pool_pre_ping``
    the pool's liveness ``SELECT 1`` may already have run in the same database transaction;
    PostgreSQL still enforces read-only mode for every statement after the switch (it permits
    switching *to* read-only at any point), so no caller statement can write. This is verified
    against a live database in Stage 1.2. The transaction is always rolled back: nothing it does
    can persist.
    """
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            yield conn
        finally:
            transaction.rollback()
