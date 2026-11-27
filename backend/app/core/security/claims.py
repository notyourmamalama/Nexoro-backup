"""Validation of ALREADY signature-verified token claims (AUTH-C1, AUTH-C3).

This module contains no cryptography. It trusts exactly one input: the claims returned by a
``SignedClaimsVerifier``, whose contract is that the signature was checked first with an
allow-listed algorithm. Everything else (issuer, audience, time window, subject) is checked here,
again, whatever the signature library may also have checked.

Rules:
- Only ``sub``, ``iss``, ``aud``, ``iat``, ``exp``, ``nbf`` and ``aal`` are read. Nothing else in
  the claims (``role``, ``email``, ``user_metadata``, ``app_metadata``...) is looked at, so nothing
  in a token can influence authorization (AUTH-C3). ``VerifiedToken`` has no field to carry it.
- Every failure is an ``AuthenticationError`` with one fixed ``AuthFailure`` category. Messages
  never contain a token, a claim value or a key id.
- Checks run in this order, so the category is deterministic: issuer, audience, subject, ``iat``,
  ``exp``, ``nbf``, then the time window (expiry, not-before, issued-in-the-future).
- Invalid token versus verification-service failure: ``ClaimsTokenVerifier`` turns any OTHER
  unexpected exception from the signature source into a 401 (``MALFORMED``), which is right for
  hostile input (for example a library error on a deeply nested token). The one exception it does
  not touch is ``InfrastructureUnavailableError`` (the signing-key source is unreachable or
  unusable): that passes through unchanged and the HTTP layer answers a generic 503, so an outage
  is never reported to clients as "Not authenticated". Unknown ``kid`` values stay ``UNKNOWN_KEY``
  (401).
- Leeway is applied the way RFC 7519 section 4.1.4 and the PyJWT convention describe it: a token is
  expired once ``now >= exp + leeway``; it is not yet valid while ``nbf > now + leeway`` (the same
  for ``iat``).
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.core.security.contracts import AuthenticationError, AuthFailure, VerifiedToken
from app.core.security.infrastructure import InfrastructureUnavailableError

MAX_LEEWAY_SECONDS = 60
# Real Supabase access tokens are about 1 KB. Anything far larger is refused before it reaches
# the signature library.
MAX_TOKEN_LENGTH = 8192
_MAX_ASSURANCE_LENGTH = 32
# Year 9999 as a Unix timestamp: the largest value ``datetime`` can hold on every platform.
_MAX_TIMESTAMP = 253_402_300_799
_CANONICAL_UUID = re.compile("-".join(f"[0-9a-fA-F]{{{n}}}" for n in (8, 4, 4, 4, 12)))


class SignedClaimsVerifier(Protocol):
    """What the PyJWT adapter (``signature.JwtSignatureVerifier``) implements.

    ``verified_claims`` MUST verify the token's signature before returning anything, using an
    allow-listed algorithm that the adapter fixes itself (never one taken from the token header)
    and a key chosen from the project's signing keys. It returns the payload claims only when the
    signature is valid. It raises ``AuthenticationError`` with ``MALFORMED``, ``SIGNATURE``,
    ``ALGORITHM`` or ``UNKNOWN_KEY`` otherwise. It never returns claims of an unverified token,
    and never puts the token or a key in an exception message.
    """

    def verified_claims(self, token: str) -> Mapping[str, object]: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ClaimsPolicy:
    """What a token must say to be accepted. Built once at startup from settings."""

    issuer: str
    audience: str
    leeway_seconds: int = 30

    def __post_init__(self) -> None:
        if not self.issuer.strip() or not self.audience.strip():
            raise ValueError("issuer and audience must be configured")
        if isinstance(self.leeway_seconds, bool) or not 0 <= self.leeway_seconds <= (
            MAX_LEEWAY_SECONDS
        ):
            raise ValueError(f"leeway must be between 0 and {MAX_LEEWAY_SECONDS} seconds")

    @property
    def leeway(self) -> timedelta:
        return timedelta(seconds=self.leeway_seconds)


def _fail(category: AuthFailure) -> AuthenticationError:
    return AuthenticationError(category)


def _timestamp(claims: Mapping[str, object], name: str) -> datetime | None:
    """A NumericDate claim as an aware UTC datetime; an absent claim gives ``None``."""
    if name not in claims:
        return None
    value = claims[name]
    # ``bool`` is an ``int`` subclass: ``true`` must not be read as the timestamp 1.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _fail(AuthFailure.MALFORMED)
    # The range check also rejects NaN and infinity (every comparison with NaN is false).
    if not 0 <= value <= _MAX_TIMESTAMP:
        raise _fail(AuthFailure.MALFORMED)
    return datetime.fromtimestamp(value, tz=UTC)


def _required_timestamp(claims: Mapping[str, object], name: str) -> datetime:
    value = _timestamp(claims, name)
    if value is None:
        raise _fail(AuthFailure.MALFORMED)
    return value


def _subject(claims: Mapping[str, object]) -> UUID:
    value = claims.get("sub")
    if not isinstance(value, str) or _CANONICAL_UUID.fullmatch(value) is None:
        raise _fail(AuthFailure.MALFORMED)
    return UUID(value)


def _check_audience(claims: Mapping[str, object], expected: str) -> None:
    value = claims.get("aud")
    if isinstance(value, str):
        accepted = value == expected
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        accepted = expected in value
    else:
        accepted = False
    if not accepted:
        raise _fail(AuthFailure.AUDIENCE)


def validate_claims(
    claims: Mapping[str, object], policy: ClaimsPolicy, now: datetime
) -> VerifiedToken:
    """Check signature-verified ``claims`` against ``policy`` at time ``now``.

    Returns a ``VerifiedToken`` or raises ``AuthenticationError``. ``now`` must be timezone-aware.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not isinstance(claims, Mapping):
        raise _fail(AuthFailure.MALFORMED)

    issuer = claims.get("iss")
    if not isinstance(issuer, str) or issuer != policy.issuer:  # exact match, never a prefix
        raise _fail(AuthFailure.ISSUER)
    _check_audience(claims, policy.audience)
    subject = _subject(claims)
    issued_at = _required_timestamp(claims, "iat")
    expires_at = _required_timestamp(claims, "exp")
    not_before = _timestamp(claims, "nbf")

    leeway = policy.leeway
    if now >= expires_at + leeway:
        raise _fail(AuthFailure.EXPIRED)
    if not_before is not None and not_before > now + leeway:
        raise _fail(AuthFailure.NOT_YET_VALID)
    if issued_at > now + leeway:
        raise _fail(AuthFailure.NOT_YET_VALID)

    assurance = claims.get("aal")
    assurance_level = (
        assurance
        if isinstance(assurance, str) and 0 < len(assurance) <= _MAX_ASSURANCE_LENGTH
        else None
    )
    return VerifiedToken(
        subject=subject,
        issuer=policy.issuer,
        audience=policy.audience,
        issued_at=issued_at,
        expires_at=expires_at,
        assurance_level=assurance_level,
    )


class ClaimsTokenVerifier:
    """A ``TokenVerifier`` built from a signature-verifying source plus the claims policy."""

    def __init__(
        self,
        source: SignedClaimsVerifier,
        policy: ClaimsPolicy,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._source = source
        self._policy = policy
        self._clock = clock

    def ready(self) -> None:
        """Readiness: the signature source can obtain its keys (when it can say so)."""
        check = getattr(self._source, "ready", None)
        if check is not None:
            check()

    def verify(self, token: str) -> VerifiedToken:
        if not isinstance(token, str) or not token:
            raise _fail(AuthFailure.MISSING)
        if len(token) > MAX_TOKEN_LENGTH:
            raise _fail(AuthFailure.MALFORMED)
        try:
            claims = self._source.verified_claims(token)
        except (AuthenticationError, InfrastructureUnavailableError):
            raise  # a bad token is a 401; a broken key source is a 503, never disguised as a 401
        except Exception:
            # Hostile input must end in a 401, never a 500 (for example a library that raises
            # RecursionError on a deeply nested token). ``from None`` keeps the token, which may
            # sit in the original error's text, out of every formatted traceback.
            raise _fail(AuthFailure.MALFORMED) from None
        return validate_claims(claims, self._policy, self._clock())
