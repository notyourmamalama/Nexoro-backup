"""Signing-key source: a bounded JWKS fetcher, a strict key-set parser and a rotation-safe cache.

Three small parts, standard library plus ``cryptography`` only (no ``PyJWKClient``, no ``httpx``):

``HttpsJwksSource``
    One HTTPS GET of a FIXED URL (host and path come from configuration, never from a token). No
    redirects (any 3xx is a failure), certificate verification on, a connect/read timeout, an
    overall deadline for a slow trickle, a response size limit, ``application/json`` only. Every
    failure is an ``InfrastructureUnavailableError`` with a fixed reason and ``from None``: no host,
    body or library message is ever kept.

``parse_key_set``
    Strict parsing of the JWKS document. Duplicate JSON keys, ``NaN``, deep nesting, too many keys,
    private-key parameters, a wrong curve, a small RSA modulus, a duplicate or missing ``kid`` and a
    ``use``/``alg``/``key_ops`` that contradicts the key all make the WHOLE set invalid (a set we
    cannot fully trust is not used). Keys of another type (``OKP``, ``oct``...) and keys of an
    algorithm that is not allowed are ignored, never parsed. A set with no usable key is refused.

``SigningKeyStore``
    Caches the parsed keys for ``ttl_seconds``. An unknown ``kid`` triggers ONE refresh, at most
    once per ``refresh_cooldown_seconds`` (so a stream of random ``kid`` values cannot make us
    fetch on every request); otherwise it is simply unknown (401). A refresh replaces the whole
    key set, so a key Supabase has removed or revoked stops being accepted at the next refresh
    (rotation and revocation). After a failed attempt nothing is fetched again until the cooldown
    has passed. An expired cache is never served unless ``max_stale_seconds`` allows it (default
    0: fail closed).
"""

import base64
import contextlib
import http.client
import json
import re
import ssl
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError

JWKS_PATH = "/.well-known/jwks.json"
MAX_JWKS_BYTES = 64 * 1024
MAX_JWKS_KEYS = 20
MAX_KID_LENGTH = 128
MIN_RSA_BITS = 2048
MAX_RSA_BITS = 8192
DEFAULT_TIMEOUT_SECONDS = 3.0
DEFAULT_DEADLINE_SECONDS = 5.0
DEFAULT_TTL_SECONDS = 600  # Supabase's own edge cache is 10 minutes; do not cache longer
DEFAULT_COOLDOWN_SECONDS = 60

Algorithm = Literal["ES256", "RS256"]
PublicKey = ec.EllipticCurvePublicKey | rsa.RSAPublicKey

_KID_PATTERN = re.compile(r"[A-Za-z0-9._:~+/=-]{1,128}")
_B64URL = re.compile(r"[A-Za-z0-9_-]+")
_PRIVATE_PARAMETERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
_CHUNK = 4096


def is_valid_kid(value: object) -> bool:
    """A ``kid`` we are willing to look up: bounded, printable, no whitespace."""
    return isinstance(value, str) and _KID_PATTERN.fullmatch(value) is not None


# ----------------------------------------------------------------------------------- fetching


class _Response(Protocol):
    status: int

    def getheader(self, name: str, default: str | None = None) -> str | None: ...
    def read(self, amt: int = ...) -> bytes: ...


class _Connection(Protocol):
    def request(self, method: str, url: str, headers: Mapping[str, str] = ...) -> None: ...
    def getresponse(self) -> _Response: ...
    def close(self) -> None: ...


ConnectionFactory = Callable[[str, int, float], _Connection]


def _default_connection(host: str, port: int, timeout: float) -> _Connection:
    return http.client.HTTPSConnection(  # type: ignore[return-value]
        host, port, timeout=timeout, context=ssl.create_default_context()
    )


class JwksSource(Protocol):
    def fetch(self) -> bytes:
        """The raw JWKS document, or ``InfrastructureUnavailableError``."""
        ...


def _unavailable(reason: InfrastructureReason) -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(reason)


class HttpsJwksSource:
    """Fetch the JWKS of one fixed URL, with every limit enforced."""

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
        max_bytes: int = MAX_JWKS_BYTES,
        connection_factory: ConnectionFactory = _default_connection,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        parts = urlsplit(url)
        try:
            port = parts.port or 443
        except ValueError:
            raise ValueError("the JWKS URL is not valid") from None
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or not parts.path.endswith(JWKS_PATH)
            or any(ch.isspace() for ch in url)
        ):
            raise ValueError("the JWKS URL must be https, with a host and a fixed JWKS path only")
        if timeout_seconds <= 0 or deadline_seconds <= 0 or max_bytes <= 0:
            raise ValueError("JWKS limits must be positive")
        self._host = parts.hostname
        self._port = port
        self._path = parts.path
        self._timeout = timeout_seconds
        self._deadline = deadline_seconds
        self._max_bytes = max_bytes
        self._factory = connection_factory
        self._monotonic = monotonic

    def fetch(self) -> bytes:
        started = self._monotonic()
        connection: _Connection | None = None
        try:
            connection = self._factory(self._host, self._port, self._timeout)
            connection.request(
                "GET",
                self._path,
                headers={"Accept": "application/json", "Connection": "close"},
            )
            response = connection.getresponse()
            return self._read(response, started)
        except InfrastructureUnavailableError:
            raise
        except (OSError, http.client.HTTPException):  # timeouts, refused, TLS, malformed HTTP
            raise _unavailable(InfrastructureReason.JWKS_UNREACHABLE) from None
        finally:
            if connection is not None:
                with contextlib.suppress(Exception):  # closing a broken socket must not mask
                    connection.close()  # the real result

    def _read(self, response: _Response, started: float) -> bytes:
        bad = InfrastructureReason.JWKS_BAD_RESPONSE
        if response.status != 200:  # includes every 3xx: redirects are never followed
            raise _unavailable(bad)
        content_type = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise _unavailable(bad)
        declared = response.getheader("Content-Length")
        if declared is not None:
            try:
                if int(declared) > self._max_bytes:
                    raise _unavailable(bad)
            except ValueError:
                raise _unavailable(bad) from None
        body = bytearray()
        while True:
            if self._monotonic() - started > self._deadline:
                raise _unavailable(InfrastructureReason.JWKS_UNREACHABLE)
            chunk = response.read(_CHUNK)
            if not chunk:
                return bytes(body)
            body += chunk
            if len(body) > self._max_bytes:
                raise _unavailable(bad)


# ------------------------------------------------------------------------------------ parsing


@dataclass(frozen=True, slots=True)
class SigningKey:
    """One public verification key. ``algorithm`` is the ONLY algorithm it may be used with."""

    kid: str
    algorithm: Algorithm
    public_key: PublicKey

    def __repr__(self) -> str:  # never print key material
        return f"SigningKey(algorithm={self.algorithm})"


def _invalid() -> InfrastructureUnavailableError:
    return _unavailable(InfrastructureReason.JWKS_INVALID)


def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> object:
    raise ValueError("non-finite number")


def _b64url_bytes(value: object) -> bytes:
    if not isinstance(value, str) or _B64URL.fullmatch(value) is None:
        raise _invalid()
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        raise _invalid() from None


def _check_common(entry: Mapping[str, object], algorithm: Algorithm) -> str:
    kid = entry.get("kid")
    if not isinstance(kid, str) or not is_valid_kid(kid):
        raise _invalid()
    if entry.get("use", "sig") != "sig":
        raise _invalid()
    if entry.get("alg", algorithm) != algorithm:
        raise _invalid()
    ops = entry.get("key_ops")
    if ops is not None and (
        not isinstance(ops, list)
        or not all(isinstance(op, str) for op in ops)
        or "verify" not in ops
    ):
        raise _invalid()
    if _PRIVATE_PARAMETERS & entry.keys():  # a private key in a public key set
        raise _invalid()
    return kid


def _ec_key(entry: Mapping[str, object]) -> SigningKey:
    kid = _check_common(entry, "ES256")
    if entry.get("crv") != "P-256":
        raise _invalid()
    x, y = _b64url_bytes(entry.get("x")), _b64url_bytes(entry.get("y"))
    if len(x) != 32 or len(y) != 32:
        raise _invalid()
    try:
        numbers = ec.EllipticCurvePublicNumbers(
            int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
        )
        key = numbers.public_key()  # raises ValueError for a point that is not on the curve
    except ValueError:
        raise _invalid() from None
    return SigningKey(kid, "ES256", key)


def _rsa_key(entry: Mapping[str, object]) -> SigningKey:
    kid = _check_common(entry, "RS256")
    n = int.from_bytes(_b64url_bytes(entry.get("n")), "big")
    e = int.from_bytes(_b64url_bytes(entry.get("e")), "big")
    if not MIN_RSA_BITS <= n.bit_length() <= MAX_RSA_BITS or e < 3 or e % 2 == 0 or e >= 2**32:
        raise _invalid()
    try:
        key = rsa.RSAPublicNumbers(e, n).public_key()
    except ValueError:
        raise _invalid() from None
    return SigningKey(kid, "RS256", key)


_FAMILIES: Mapping[str, tuple[Algorithm, Callable[[Mapping[str, object]], SigningKey]]] = {
    "EC": ("ES256", _ec_key),
    "RSA": ("RS256", _rsa_key),
}


def parse_key_set(raw: bytes, allowed: Collection[str]) -> dict[str, SigningKey]:
    """Parse a JWKS document into ``{kid: SigningKey}`` for the allowed algorithms.

    Raises ``InfrastructureUnavailableError`` (``JWKS_INVALID`` or ``JWKS_NO_USABLE_KEYS``).
    """
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError):  # includes UnicodeDecodeError and JSONDecodeError
        raise _invalid() from None
    if not isinstance(document, dict):
        raise _invalid()
    entries = document.get("keys")
    if not isinstance(entries, list) or len(entries) > MAX_JWKS_KEYS:
        raise _invalid()

    keys: dict[str, SigningKey] = {}
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise _invalid()
        kty = entry.get("kty")
        if not isinstance(kty, str):
            raise _invalid()
        family = _FAMILIES.get(kty)
        if family is None or family[0] not in allowed:
            continue  # another key type or a disallowed algorithm: ignored, never parsed
        key = family[1](entry)
        if key.kid in seen:  # a duplicate kid makes the set ambiguous
            raise _invalid()
        seen.add(key.kid)
        keys[key.kid] = key
    if not keys:
        raise _unavailable(InfrastructureReason.JWKS_NO_USABLE_KEYS)
    return keys


# -------------------------------------------------------------------------------------- cache


class SigningKeyStore:
    """Thread-safe key cache with rotation, a refresh cooldown and fail-closed expiry."""

    def __init__(
        self,
        source: JwksSource,
        allowed_algorithms: Collection[str],
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        refresh_cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        max_stale_seconds: float = 0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not allowed_algorithms:
            raise ValueError("at least one algorithm must be allowed")
        if refresh_cooldown_seconds <= 0 or ttl_seconds < refresh_cooldown_seconds:
            raise ValueError("ttl must be at least the cooldown, and both positive")
        if max_stale_seconds < 0:
            raise ValueError("max_stale_seconds cannot be negative")
        self._source = source
        self._allowed = frozenset(allowed_algorithms)
        self._ttl = ttl_seconds
        self._cooldown = refresh_cooldown_seconds
        self._max_stale = max_stale_seconds
        self._monotonic = monotonic
        self._lock = threading.Lock()  # one fetch at a time; waiters reuse its outcome
        self._keys: dict[str, SigningKey] | None = None
        self._loaded_at = 0.0
        self._last_attempt: float | None = None
        self._last_failure: InfrastructureReason | None = None

    def _find(self, kid: str) -> SigningKey | None:
        return None if self._keys is None else self._keys.get(kid)

    def get(self, kid: str) -> SigningKey | None:
        """The key for ``kid``; ``None`` if unknown (a 401). Raises if keys are unavailable."""
        with self._lock:
            now = self._monotonic()
            if self._keys is not None and now - self._loaded_at < self._ttl:  # fresh cache
                key = self._find(kid)
                if key is not None:
                    return key
                if self._in_cooldown(now):  # unknown kid, and we tried to refresh recently
                    if self._last_failure is not None:  # ... and that attempt failed: say so
                        raise _unavailable(self._last_failure)
                    return None
                self._refresh(now)  # a failure here is a 503: we cannot tell whether kid is real
                return self._find(kid)
            # Never loaded or expired.
            if self._in_cooldown(now) and self._last_failure is not None:
                return self._stale_or_raise(kid, now, self._last_failure)
            try:
                self._refresh(now)
            except InfrastructureUnavailableError as failure:
                return self._stale_or_raise(kid, now, failure.reason)
            return self._find(kid)

    def ensure_loaded(self) -> None:
        """Readiness: raise ``InfrastructureUnavailableError`` unless usable keys are held now.
        A fresh cache answers at once; otherwise one cooldown-limited fetch is made, so a probe
        never hammers the issuer."""
        with self._lock:
            now = self._monotonic()
            if self._keys is not None and now - self._loaded_at < self._ttl:
                return
            if self._in_cooldown(now) and self._last_failure is not None:
                if self._keys is not None and now - self._loaded_at < self._ttl + self._max_stale:
                    return
                raise _unavailable(self._last_failure)
            self._refresh(now)

    def _in_cooldown(self, now: float) -> bool:
        return self._last_attempt is not None and now - self._last_attempt < self._cooldown

    def _stale_or_raise(
        self, kid: str, now: float, reason: InfrastructureReason
    ) -> SigningKey | None:
        """Optionally serve a recently expired cache; by default (0 seconds) fail closed."""
        if self._keys is not None and now - self._loaded_at < self._ttl + self._max_stale:
            return self._find(kid)
        raise _unavailable(reason)

    def _refresh(self, now: float) -> None:
        self._last_attempt = now
        try:
            parsed = parse_key_set(self._source.fetch(), self._allowed)
        except InfrastructureUnavailableError as failure:
            self._last_failure = failure.reason
            raise
        self._keys = parsed  # the whole set is replaced: removed and revoked keys disappear
        self._loaded_at = now
        self._last_failure = None
