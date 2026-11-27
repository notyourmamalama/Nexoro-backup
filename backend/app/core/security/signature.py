"""Asymmetric JWT signature verification (AUTH-C1): the real ``SignedClaimsVerifier``.

PyJWT is used for exactly one thing: checking the signature of a compact JWS with ONE key and ONE
algorithm that this module chooses. Everything about claims stays in ``claims.py``, so PyJWT's own
claim checks are switched off and there is a single decision-maker for issuer, audience and time.

Rules (each has a test):
- The allow-list is fixed at construction (``ES256`` and/or ``RS256``, from configuration). The
  token's ``alg`` header is only compared with it, never trusted: ``none``, ``HS*`` and any other
  value are refused (``ALGORITHM``). HS256 is never enabled, so the public-key-as-HMAC-secret
  forgery cannot happen. Only one algorithm is passed to PyJWT per token, never a mixed list.
- The key comes from the cache by ``kid`` and may only be used with the algorithm it was published
  for: an ES256 token naming an RSA key is refused (``ALGORITHM``), not "tried".
- Headers that would let a token bring its own key or fetch one (``jwk``, ``jku``, ``x5u``,
  ``x5c``) refuse the token (``MALFORMED``). A missing or unknown ``kid`` is ``UNKNOWN_KEY``.
- An unreachable or unusable key source raises ``InfrastructureUnavailableError`` (a 503). It is
  never turned into a 401 here, and ``ClaimsTokenVerifier`` passes it through.
- Messages never contain the token, claims, key ids or library text; every library error is mapped
  to a fixed category with ``from None``.
"""

from collections.abc import Collection, Mapping
from typing import cast

import jwt

from app.core.config import Settings
from app.core.security.claims import MAX_TOKEN_LENGTH, ClaimsPolicy, ClaimsTokenVerifier
from app.core.security.contracts import AuthenticationError, AuthFailure, TokenVerifier
from app.core.security.jwks import (
    JWKS_PATH,
    HttpsJwksSource,
    JwksSource,
    SigningKeyStore,
    is_valid_kid,
)

SUPPORTED_ALGORITHMS = frozenset({"ES256", "RS256"})
_EMBEDDED_KEY_HEADERS = frozenset({"jwk", "jku", "x5u", "x5c"})
# PyJWT must not judge claims: ``claims.py`` does, once, with the project's policy.
_SIGNATURE_ONLY = {
    "verify_signature": True,
    "verify_exp": False,
    "verify_nbf": False,
    "verify_iat": False,
    "verify_aud": False,
    "verify_iss": False,
    "verify_sub": False,
    "verify_jti": False,
}


def _fail(category: AuthFailure) -> AuthenticationError:
    return AuthenticationError(category)


class JwtSignatureVerifier:
    """``SignedClaimsVerifier`` on PyJWT, with ``cryptography`` keys from a ``SigningKeyStore``."""

    def __init__(self, keys: SigningKeyStore, algorithms: Collection[str]) -> None:
        allowed = frozenset(algorithms)
        if not allowed or not allowed <= SUPPORTED_ALGORITHMS:
            raise ValueError("algorithms must be a non-empty subset of ES256 and RS256")
        self._keys = keys
        self._algorithms = allowed

    def ready(self) -> None:
        """Raise unless the signing keys can be had right now."""
        self._keys.ensure_loaded()

    def verified_claims(self, token: str) -> Mapping[str, object]:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise _fail(AuthFailure.MALFORMED)
        header = self._header(token)
        algorithm = header.get("alg")
        if not isinstance(algorithm, str) or algorithm not in self._algorithms:
            raise _fail(AuthFailure.ALGORITHM)
        if _EMBEDDED_KEY_HEADERS & header.keys():
            raise _fail(AuthFailure.MALFORMED)
        kid = header.get("kid")
        if not isinstance(kid, str) or not is_valid_kid(kid):
            raise _fail(AuthFailure.UNKNOWN_KEY)
        # May raise InfrastructureUnavailableError: deliberately not caught here (a 503).
        key = self._keys.get(kid)
        if key is None:
            raise _fail(AuthFailure.UNKNOWN_KEY)
        if key.algorithm != algorithm:
            raise _fail(AuthFailure.ALGORITHM)
        try:
            payload = jwt.decode(
                token,
                key.public_key,
                algorithms=[algorithm],
                options=_SIGNATURE_ONLY,  # type: ignore[arg-type]
            )
        except jwt.InvalidSignatureError:
            raise _fail(AuthFailure.SIGNATURE) from None
        except jwt.InvalidAlgorithmError:
            raise _fail(AuthFailure.ALGORITHM) from None
        except (jwt.PyJWTError, RecursionError, ValueError, TypeError):
            raise _fail(AuthFailure.MALFORMED) from None
        return cast("Mapping[str, object]", payload)

    @staticmethod
    def _header(token: str) -> Mapping[str, object]:
        try:
            header = jwt.get_unverified_header(token)
        except (jwt.PyJWTError, RecursionError, ValueError, TypeError):
            raise _fail(AuthFailure.MALFORMED) from None
        if not isinstance(header, dict):
            raise _fail(AuthFailure.MALFORMED)
        return cast("Mapping[str, object]", header)


def build_token_verifier(
    settings: Settings, *, source: JwksSource | None = None
) -> TokenVerifier | None:
    """The configured token verifier, or ``None`` when verification is not configured.

    ``None`` means "fail closed": the caller must use a verifier that refuses everything. It is
    returned unless BOTH the issuer (hence the key-set URL) and the signing algorithms are set, so
    no algorithm is ever assumed. ``source`` lets tests supply keys; production uses the fixed
    ``<issuer>/.well-known/jwks.json`` URL over HTTPS.
    """
    issuer = settings.expected_issuer
    algorithms = settings.jwt_algorithms
    if issuer is None or not algorithms:
        return None
    jwks = source if source is not None else HttpsJwksSource(f"{issuer}{JWKS_PATH}")
    store = SigningKeyStore(jwks, algorithms)
    policy = ClaimsPolicy(
        issuer=issuer,
        audience=settings.auth_jwt_audience,
        leeway_seconds=settings.auth_clock_leeway_seconds,
    )
    return ClaimsTokenVerifier(JwtSignatureVerifier(store, algorithms), policy)
