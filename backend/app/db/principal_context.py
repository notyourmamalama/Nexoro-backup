"""The signed PRINCIPAL context (DS-1, an amendment of DECISIONS S3): who is asking the lookup.

Problem it solves. The three lookup functions in ``nexoro_auth`` take a ``user_id``. If anything
able to run SQL as ``nexoro_app`` could pass any UUID, a leaked database password would let it probe
which users exist, who is a platform admin and who belongs to which tenant. An unsigned
``app.user_id`` setting would not help (DECISIONS S2: any session can set any placeholder). So the
backend signs, per transaction, a short-lived token that names the one user the lookup is for, and
PostgreSQL verifies it before answering anything.

Format (``nexoro_sec.verified_principal`` implements the same rules in SQL)::

    v1.<base64url(payload)>.<base64url(HMAC-SHA256(key[kid], "v1." + base64url(payload)))>

    payload = {"exp": <unix seconds>, "kid": "...", "kind": "principal",
               "txid": "<transaction id as a decimal string>", "user_id": "<uuid>"}

- ``kind`` is ``principal``: a tenant-context token can never be replayed as a principal token, and
  the other way round.
- ``txid`` ties it to ONE database transaction (``txid_current()``); a copy is useless in any other.
- ``exp`` is issue time + 30 s. PostgreSQL refuses anything already expired or more than 60 s ahead.
- The key never leaves the backend and the database owner role; the token is passed only as a bound
  parameter to ``set_config('app.ctx', %s, true)`` (transaction-local) and is never logged.

``verify_principal_token`` is the executable specification of the SQL verifier. It is used by the
tests; nothing in the request path calls it.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from uuid import UUID

TOKEN_VERSION: Final = "v1"  # noqa: S105 - a format version, not a credential
KIND: Final = "principal"
LIFETIME_SECONDS: Final = 30
MAX_ACCEPTED_LIFETIME_SECONDS: Final = 60  # what the database accepts (clock skew allowance)
MIN_KEY_BYTES: Final = 32
SETTING_NAME: Final = "app.ctx"

_KID = re.compile(r"[A-Za-z0-9._-]{1,64}")


class KeyStatus(StrEnum):
    ACTIVE = "active"
    RETIRING = "retiring"
    REVOKED = "revoked"


class PrincipalContextRejected(Exception):  # noqa: N818 - a verdict, not an error to handle
    """The token is not acceptable. Carries no detail: which check failed is never disclosed."""

    def __init__(self) -> None:
        super().__init__("principal context rejected")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    """Strict, like ``nexoro_sec.verified_principal()``: the canonical unpadded base64url only."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise PrincipalContextRejected
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise PrincipalContextRejected from None
    if _b64(raw) != text:  # non-zero trailing bits: another spelling of the same bytes
        raise PrincipalContextRejected
    return raw


@dataclass(frozen=True, slots=True)
class ContextKey:
    """A signing key. The secret is never shown by ``repr`` or ``str``."""

    kid: str
    secret: bytes

    def __post_init__(self) -> None:
        if _KID.fullmatch(self.kid) is None:
            raise ValueError("invalid context key id")
        if len(self.secret) < MIN_KEY_BYTES:
            raise ValueError(f"a context key needs at least {MIN_KEY_BYTES} bytes")

    def __repr__(self) -> str:
        return f"ContextKey(kid={self.kid!r}, secret=<hidden>)"

    __str__ = __repr__


class PrincipalContextSigner:
    """Signs the principal context for one (user, transaction)."""

    def __init__(self, key: ContextKey, clock: Callable[[], float] = time.time) -> None:
        self._key = key
        self._clock = clock

    def sign(self, user_id: UUID, txid: int) -> str:
        if txid <= 0:
            raise ValueError("txid must be positive")
        payload = {
            "exp": int(self._clock()) + LIFETIME_SECONDS,
            "kid": self._key.kid,
            "kind": KIND,
            "txid": str(txid),
            "user_id": str(user_id),
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        message = f"{TOKEN_VERSION}.{_b64(body)}"
        signature = hmac.new(self._key.secret, message.encode("ascii"), hashlib.sha256).digest()
        return f"{message}.{_b64(signature)}"

    def __repr__(self) -> str:
        return "PrincipalContextSigner(key=<hidden>)"


def verify_principal_token(
    token: str | None,
    keys: Mapping[str, tuple[bytes, KeyStatus]],
    *,
    txid: int,
    now: float,
) -> UUID | None:
    """Reference implementation of ``nexoro_sec.verified_principal()``.

    Returns ``None`` when there is no token (the database then answers with zero rows), the user id
    when the token is valid, and raises ``PrincipalContextRejected`` for anything else.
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
        if (
            payload.get("kind") == "tenant"
        ):  # S3b: a tenant context is "no principal", never an error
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
        return UUID(str(payload["user_id"]))
    except PrincipalContextRejected:
        raise
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise PrincipalContextRejected from None
