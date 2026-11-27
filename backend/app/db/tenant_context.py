"""The signed TENANT context (DECISIONS S3 and its amendment S3b): which user acts in which tenant.

Same format, key and transport as the principal context (``app.db.principal_context``); only the
payload differs::

    payload = {"exp": <unix seconds>, "kid": "...", "kind": "tenant", "tenant_id": "<uuid>",
               "txid": "<transaction id as a decimal string>", "user_id": "<uuid>"}

``nexoro_sec.verified_tenant_claims()`` verifies it in SQL (signature, ``txid``, ``exp``) and
``nexoro_sec.current_tenant_id()`` then has the active user and active membership re-checked by
``nexoro_auth.confirm_tenant_member``. ``verify_tenant_token`` is the executable specification of
the first part; the tests use it, nothing in the request path calls it.

A principal token is "no tenant context" here and a tenant token is "no principal" in
``verified_principal()`` (the kinds never grant each other anything); any other kind is refused.
"""

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

from app.db.principal_context import (
    LIFETIME_SECONDS,
    MAX_ACCEPTED_LIFETIME_SECONDS,
    TOKEN_VERSION,
    ContextKey,
    KeyStatus,
    PrincipalContextRejected,
    _b64,
    _unb64,
)

KIND: Final = "tenant"


class TenantContextSigner:
    """Signs the tenant context for one (user, tenant, transaction)."""

    def __init__(self, key: ContextKey, clock: Callable[[], float] = time.time) -> None:
        self._key = key
        self._clock = clock

    def sign(self, user_id: UUID, tenant_id: UUID, txid: int) -> str:
        if txid <= 0:
            raise ValueError("txid must be positive")
        payload = {
            "exp": int(self._clock()) + LIFETIME_SECONDS,
            "kid": self._key.kid,
            "kind": KIND,
            "tenant_id": str(tenant_id),
            "txid": str(txid),
            "user_id": str(user_id),
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        message = f"{TOKEN_VERSION}.{_b64(body)}"
        signature = hmac.new(self._key.secret, message.encode("ascii"), hashlib.sha256).digest()
        return f"{message}.{_b64(signature)}"

    def __repr__(self) -> str:
        return "TenantContextSigner(key=<hidden>)"


def verify_tenant_token(
    token: str | None,
    keys: Mapping[str, tuple[bytes, KeyStatus]],
    *,
    txid: int,
    now: float,
) -> tuple[UUID, UUID] | None:
    """Reference implementation of ``nexoro_sec.verified_tenant_claims()``.

    ``None`` for no token or a principal token (no tenant context); ``(user_id, tenant_id)`` for a
    valid tenant token; ``PrincipalContextRejected`` for anything else.
    """
    if token is None or token == "":
        return None
    try:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != TOKEN_VERSION:
            raise PrincipalContextRejected
        payload = json.loads(_unb64(parts[1]).decode("utf-8"))
        if not isinstance(payload, dict):
            raise PrincipalContextRejected
        if payload.get("kind") == "principal":
            return None
        if payload.get("kind") != KIND:
            raise PrincipalContextRejected
        entry = keys.get(str(payload.get("kid")))
        if entry is None or entry[1] not in (KeyStatus.ACTIVE, KeyStatus.RETIRING):
            raise PrincipalContextRejected
        message = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected = hmac.new(entry[0], message, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(parts[2])):
            raise PrincipalContextRejected
        if int(str(payload["txid"])) != txid:
            raise PrincipalContextRejected
        expires = float(payload["exp"])
        if expires <= now or expires > now + MAX_ACCEPTED_LIFETIME_SECONDS:
            raise PrincipalContextRejected
        return UUID(str(payload["user_id"])), UUID(str(payload["tenant_id"]))
    except PrincipalContextRejected:
        raise
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise PrincipalContextRejected from None
