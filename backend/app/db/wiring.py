"""Application-side wiring of the PostgreSQL directories (DS-1). Nothing here is switched on by
itself: the API starts with NO directories (every request is refused) until a composition root
passes real ones to ``create_app``.

What is here, and what deliberately is not.

Here:
- ``Directories``: the user and membership directory the app will use.
- ``load_context_key``: reads the principal-context signing key from an environment mapping the
  caller passes in (never ``os.environ`` by itself, never a file). Unset: ``None``. Half set,
  malformed or too short: ``DatabaseConfigError`` that names the variable, never the value.
- ``build_directories``: builds both directories over an engine and a key.
- ``require_postgres_backed``: the production guard used by ``create_app``.

Not here (each is a separate decision, recorded in ``docs/DS1_SUPABASE_COMPATIBILITY.md``):
- Where the ``nexoro_app`` credentials and the signing key come from in a real deployment. The only
  existing database settings loader reads the ``dev`` or ``test`` env file behind the Part C guard;
  there is no approved production source, so there is no code that guesses one.
- Loading signing keys into ``nexoro_sec.context_keys`` (a bootstrap-time script, DECISIONS S3).
- The transaction pooler (port 6543). ``build_directories`` refuses it: Supavisor transaction mode
  does not support server-side prepared statements, which psycopg creates by default after five
  runs of a statement, and the approved Phase 1 mode is the session pooler (V5).
"""

import base64
import binascii
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.engine import Engine

from app.core.security.contracts import MembershipDirectory, UserDirectory
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.errors import DatabaseConfigError
from app.db.principal_context import MIN_KEY_BYTES, ContextKey, PrincipalContextSigner

KEY_ID_VARIABLE = "NEXORO_PRINCIPAL_KEY_ID"
KEY_VARIABLE = "NEXORO_PRINCIPAL_KEY"  # base64url of at least 32 random bytes
# The unattended dispatcher signs with its OWN key id and secret, never the API's (decision: a
# distinct dispatcher context-signing key). Same format, same ``context_keys`` table, same verifier.
DISPATCHER_KEY_ID_VARIABLE = "NEXORO_DISPATCHER_KEY_ID"
DISPATCHER_KEY_VARIABLE = "NEXORO_DISPATCHER_KEY"
TRANSACTION_POOLER_PORT = 6543

_BASE64URL = re.compile(r"[A-Za-z0-9_-]+={0,2}")


@dataclass(frozen=True, slots=True)
class Directories:
    users: UserDirectory
    memberships: MembershipDirectory


def load_context_key(
    environ: Mapping[str, str],
    id_variable: str = KEY_ID_VARIABLE,
    key_variable: str = KEY_VARIABLE,
) -> ContextKey | None:
    """The signing key from ``environ``, ``None`` when neither variable is set."""
    key_id = environ.get(id_variable, "")
    raw = environ.get(key_variable, "")
    if not key_id and not raw:
        return None
    if not key_id or not raw:
        raise DatabaseConfigError(f"{id_variable} and {key_variable} must be set together")
    if _BASE64URL.fullmatch(raw) is None:
        raise DatabaseConfigError(f"{key_variable} is not base64url")
    try:
        secret = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (binascii.Error, ValueError):
        raise DatabaseConfigError(f"{key_variable} is not base64url") from None
    if len(secret) < MIN_KEY_BYTES:
        raise DatabaseConfigError(f"{key_variable} must decode to at least {MIN_KEY_BYTES} bytes")
    try:
        return ContextKey(key_id, secret)
    except ValueError:
        raise DatabaseConfigError(f"{id_variable} is not a valid key id") from None


def load_dispatcher_key(
    environ: Mapping[str, str], api_key_id: str | None = None
) -> ContextKey | None:
    """The dispatcher's own signing key. Its id must differ from the API's (pass the API key id: the
    dispatcher process never needs, and must not hold, the API secret), so each key can be rotated
    or revoked alone."""
    key = load_context_key(environ, DISPATCHER_KEY_ID_VARIABLE, DISPATCHER_KEY_VARIABLE)
    if key is not None and api_key_id is not None and key.kid == api_key_id:
        raise DatabaseConfigError(
            f"{DISPATCHER_KEY_ID_VARIABLE} must differ from {KEY_ID_VARIABLE}"
        )
    return key


def build_directories(
    engine: Engine, key: ContextKey, clock: Callable[[], float] = time.time
) -> Directories:
    """Both directories over ``engine``, signing every lookup with ``key``."""
    if engine.url.port == TRANSACTION_POOLER_PORT:
        raise DatabaseConfigError(
            "Refusing the transaction pooler (port 6543): server-side prepared statements are "
            "not supported there and the approved mode is the session pooler (DECISIONS V5)"
        )
    signer = PrincipalContextSigner(key, clock)
    return Directories(
        users=PostgresUserDirectory(engine, signer),
        memberships=PostgresMembershipDirectory(engine, signer),
    )


def require_postgres_backed(directories: Directories) -> None:
    """Production only accepts the real PostgreSQL directories, never a fake or a stub."""
    if not isinstance(directories.users, PostgresUserDirectory) or not isinstance(
        directories.memberships, PostgresMembershipDirectory
    ):
        raise DatabaseConfigError("production requires the PostgreSQL-backed directories")
