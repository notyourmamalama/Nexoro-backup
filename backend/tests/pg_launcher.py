"""TEST-ONLY uvicorn factory for the OS-process validation: ``python -m uvicorn
tests.pg_launcher:factory --factory``.

It runs the REAL ``app.production_app.create_production_app`` and changes exactly two things the
disposable local cluster cannot provide, both inside this test process only:

- the database engine: the production engine targets the Supabase pooler with verify-full TLS, so
  here it is a plain engine to the throwaway cluster on 127.0.0.1 (same pre-ping and timeouts);
- the JWKS source: the issuer's key set is fetched from a fixed public document in the environment
  instead of over the network (the verifier, claims policy and every route guard are the real ones).

Nothing here is importable by the application, reads a dotenv file, or touches a real database."""

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

import app.production_app as production
from app.core.config import Settings
from app.core.security.contracts import TokenVerifier
from app.core.security.signature import build_token_verifier as real_verifier


class _FixedJwks:
    def fetch(self) -> bytes:
        return os.environ["IT_JWKS"].encode()


def _local_engine(*_args: object, **_kwargs: object) -> Engine:
    url = (
        f"postgresql+psycopg://nexoro_app:{os.environ['IT_PG_PASSWORD']}"
        f"@127.0.0.1:{os.environ['IT_PG_PORT']}/{os.environ['IT_PG_DATABASE']}"
    )
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
        hide_parameters=True,
        connect_args={"connect_timeout": 2},
    )


def _verifier(settings: Settings) -> TokenVerifier | None:
    return real_verifier(settings, source=_FixedJwks())


def factory() -> object:
    setattr(production, "create_app_engine", _local_engine)  # noqa: B010 - the engine seam
    setattr(production, "build_token_verifier", _verifier)  # noqa: B010 - the JWKS seam
    return production.create_production_app()
