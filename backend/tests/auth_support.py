"""Shared helpers for the ``test_auth_*`` tests. Everything here is synthetic.

There is no cryptography in this file: ``fake_jwt`` only builds a string that LOOKS like a signed
token (three base64url parts) so the tests can prove such strings never leak. Nothing verifies it.
"""

import base64
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.security.claims import ClaimsPolicy
from app.core.security.contracts import (
    AuthenticationError,
    AuthFailure,
    UserRecord,
    VerifiedToken,
)

ISSUER = "https://synthetic-ref.example.test/auth/v1"
AUDIENCE = "authenticated"
LEEWAY = 30
NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=UTC)
NOW_TS = int(NOW.timestamp())

USER_ID = UUID("11111111-1111-4111-8111-111111111111")
OTHER_USER_ID = UUID("22222222-2222-4222-8222-222222222222")

# A distinctive marker that must never show up in logs, messages or reprs.
LEAK_MARKER = "SYNTHETIC-LEAK-MARKER-8f3a1c"


def policy(leeway: int = LEEWAY) -> ClaimsPolicy:
    return ClaimsPolicy(issuer=ISSUER, audience=AUDIENCE, leeway_seconds=leeway)


def claims(**overrides: object) -> dict[str, object]:
    """Valid claims for ``USER_ID`` at ``NOW``. A ``None`` override removes that claim."""
    base: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(USER_ID),
        "iat": NOW_TS - 60,
        "exp": NOW_TS + 3600,
    }
    for key, value in overrides.items():
        if value is None:
            base.pop(key, None)
        else:
            base[key] = value
    return base


def fixed_clock(moment: datetime = NOW) -> Callable[[], datetime]:
    return lambda: moment


def _b64(data: Mapping[str, object] | bytes) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def fake_jwt(marker: str = LEAK_MARKER) -> str:
    """A JWT-shaped string (header.payload.signature). Not signed, not verifiable."""
    header = _b64({"alg": "ES256", "typ": "JWT", "kid": "synthetic-key"})
    payload = _b64({"sub": str(USER_ID), "note": marker})
    return f"{header}.{payload}.{_b64(marker.encode())}"


class FakeSource:
    """A ``SignedClaimsVerifier`` that returns fixed claims, or raises what it was given."""

    def __init__(
        self,
        result: Mapping[str, object] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.result = result
        self.error = error
        self.seen: list[str] = []

    def verified_claims(self, token: str) -> Mapping[str, object]:
        self.seen.append(token)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


class FakeVerifier:
    """A ``TokenVerifier`` that returns a fixed result or raises a category."""

    def __init__(self, subject: UUID = USER_ID, failure: AuthFailure | None = None) -> None:
        self.subject = subject
        self.failure = failure
        self.calls = 0

    def verify(self, token: str) -> VerifiedToken:
        self.calls += 1
        if self.failure is not None:
            raise AuthenticationError(self.failure)
        return VerifiedToken(
            subject=self.subject,
            issuer=ISSUER,
            audience=AUDIENCE,
            issued_at=NOW - timedelta(minutes=1),
            expires_at=NOW + timedelta(hours=1),
        )


class FakeUsers:
    """A ``UserDirectory`` backed by a dict. Records every lookup (nothing is cached)."""

    def __init__(self, *records: UserRecord) -> None:
        self.records = {r.user_id: r for r in records}
        self.lookups: list[UUID] = []

    def get_active(self, user_id: UUID) -> UserRecord | None:
        self.lookups.append(user_id)
        return self.records.get(user_id)


def active_user(user_id: UUID = USER_ID, *, admin: bool = False) -> UserRecord:
    return UserRecord(user_id=user_id, is_active=True, is_platform_admin=admin)
