"""Authentication: from a raw token to an active Nexoro user (AUTH-C1, AUTH-C2, AUTH-C3).

``authenticate`` verifies the token through the frozen ``TokenVerifier`` Protocol and then asks the
frozen ``UserDirectory`` Protocol (the database, on every request, never cached) for the user.
Only the verified subject is used to find the user. Nothing from the token decides roles,
memberships or platform-admin status: those come from the ``UserRecord`` only.

All functions are synchronous.
"""

import re

from app.core.security.claims import MAX_TOKEN_LENGTH
from app.core.security.contracts import (
    AuthenticatedUser,
    AuthenticationError,
    AuthFailure,
    TokenVerifier,
    UserDirectory,
)

_SCHEME = "bearer"
# RFC 6750 b64token: letters, digits and - . _ ~ + / with optional trailing "=". (Integration:
# this rule and the length limit come from the RBAC branch's parser, so there is one canonical
# header parser.)
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9\-._~+/]+=*")


class SecondStepRequiredError(Exception):
    """A platform admin account signed in without the second step (M4): always a 403."""


def bearer_token_from_header(authorization: str | None) -> str:
    """Return the token of an ``Authorization: Bearer <token>`` header value.

    Absent, blank or scheme-only headers are ``MISSING``. A different scheme, extra parts, odd
    whitespace, a token longer than ``MAX_TOKEN_LENGTH`` or one with characters outside the RFC 6750
    token set are ``MALFORMED``. The token's content is never inspected beyond that. Several
    ``Authorization`` headers are the HTTP layer's concern (it receives one string here).
    """
    if authorization is None or not authorization.strip():
        raise AuthenticationError(AuthFailure.MISSING)
    parts = authorization.split(" ")
    if len(parts) == 1 and parts[0].lower() == _SCHEME:
        raise AuthenticationError(AuthFailure.MISSING)
    if len(parts) != 2 or parts[0].lower() != _SCHEME or not parts[1]:
        raise AuthenticationError(AuthFailure.MALFORMED)
    token = parts[1]
    if any(ch.isspace() for ch in token):  # tabs, newlines, other whitespace
        raise AuthenticationError(AuthFailure.MALFORMED)
    if len(token) > MAX_TOKEN_LENGTH or _TOKEN_PATTERN.fullmatch(token) is None:
        raise AuthenticationError(AuthFailure.MALFORMED)
    return token


def authenticate(
    token: str | None, verifier: TokenVerifier, users: UserDirectory
) -> AuthenticatedUser:
    """Authenticate a raw access token (no ``Bearer`` prefix).

    Raises ``AuthenticationError`` (always the same fixed message) for a missing token, any token
    failure reported by ``verifier``, and a missing or inactive user. Errors raised by the user
    directory itself (for example a database outage) are not turned into 401s.
    """
    if token is None or not token.strip():
        raise AuthenticationError(AuthFailure.MISSING)
    verified = verifier.verify(token)
    user = users.get_active(verified.subject)
    # The directory contract says "None if missing or inactive". The two extra checks make a
    # misbehaving directory fail closed instead of admitting an inactive or different user.
    if user is None or not user.is_active or user.user_id != verified.subject:
        raise AuthenticationError(AuthFailure.USER_INVALID)
    return AuthenticatedUser(user_id=user.user_id, is_platform_admin=user.is_platform_admin)
