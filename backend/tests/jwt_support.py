"""Helpers for the signature, key-set and 503 tests. Everything is generated here: no real key,
secret or network. Keys are created once per process (``functools.cache``) because RSA generation
is slow. Nothing in this file is, or could be mistaken for, a production credential."""

import base64
import functools
import hashlib
import hmac
import json
from collections.abc import Mapping
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int_b64(value: int, length: int | None = None) -> str:
    size = length if length is not None else (value.bit_length() + 7) // 8
    return _b64(value.to_bytes(size, "big"))


@functools.cache
def ec_key(name: str = "a") -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@functools.cache
def rsa_key(name: str = "a", bits: int = 2048) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


def jwk_ec(key: ec.EllipticCurvePrivateKey, kid: str, **extra: object) -> dict[str, Any]:
    numbers = key.public_key().public_numbers()
    entry: dict[str, Any] = {
        "kty": "EC",
        "crv": "P-256",
        "kid": kid,
        "x": _int_b64(numbers.x, 32),
        "y": _int_b64(numbers.y, 32),
        "alg": "ES256",
        "use": "sig",
        "key_ops": ["verify"],
    }
    entry.update(extra)
    return {k: v for k, v in entry.items() if v is not None}


def jwk_rsa(key: rsa.RSAPrivateKey, kid: str, **extra: object) -> dict[str, Any]:
    numbers = key.public_key().public_numbers()
    entry: dict[str, Any] = {
        "kty": "RSA",
        "kid": kid,
        "n": _int_b64(numbers.n),
        "e": _int_b64(numbers.e),
        "alg": "RS256",
        "use": "sig",
        "key_ops": ["verify"],
    }
    entry.update(extra)
    return {k: v for k, v in entry.items() if v is not None}


def jwks(*entries: Mapping[str, object]) -> bytes:
    return json.dumps({"keys": list(entries)}).encode()


def sign(
    claims: Mapping[str, object],
    key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey,
    algorithm: str,
    kid: str | None,
    headers: Mapping[str, object] | None = None,
) -> str:
    extra: dict[str, object] = dict(headers or {})
    if kid is not None:
        extra["kid"] = kid
    return jwt.encode(dict(claims), key, algorithm=algorithm, headers=extra)


def forge_hs256(claims: Mapping[str, object], kid: str, secret: bytes) -> str:
    """The classic key-confusion forgery: HS256 with the PUBLIC key material as the HMAC secret.
    Built by hand because PyJWT itself refuses to produce it."""
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode())
    payload = _b64(json.dumps(dict(claims)).encode())
    signing_input = f"{header}.{payload}".encode()
    return f"{header}.{payload}.{_b64(hmac.new(secret, signing_input, hashlib.sha256).digest())}"


def unsigned(claims: Mapping[str, object], kid: str | None = "a") -> str:
    header: dict[str, object] = {"alg": "none", "typ": "JWT"}
    if kid is not None:
        header["kid"] = kid
    return f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(dict(claims)).encode())}."


def with_header(token: str, **changes: object) -> str:
    """The same token with header fields replaced (the signature then no longer matches)."""
    head, payload, signature = token.split(".")
    pad = "=" * (-len(head) % 4)
    header = json.loads(base64.urlsafe_b64decode(head + pad))
    header.update(changes)
    return f"{_b64(json.dumps(header).encode())}.{payload}.{signature}"


class Clock:
    """A monotonic clock the test advances by hand."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ScriptedSource:
    """A ``JwksSource``: each fetch returns the next scripted item (bytes, or an exception to
    raise); the last item repeats. Counts fetches."""

    def __init__(self, *script: bytes | BaseException) -> None:
        self.script = list(script)
        self.fetches = 0

    def set(self, *script: bytes | BaseException) -> None:
        self.script = list(script)

    def fetch(self) -> bytes:
        self.fetches += 1
        item = self.script[0] if len(self.script) == 1 else self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def unreachable() -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(InfrastructureReason.JWKS_UNREACHABLE)


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        body: bytes | list[bytes] = b"{}",
        headers: Mapping[str, str] | None = None,
        error_on_read: BaseException | None = None,
    ) -> None:
        self.status = status
        self.headers = {"Content-Type": "application/json", **(headers or {})}
        self.chunks = [body] if isinstance(body, bytes) else list(body)
        self.reads = 0
        self.error_on_read = error_on_read

    def getheader(self, name: str, default: str | None = None) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return default

    def read(self, amt: int = 0) -> bytes:
        self.reads += 1
        if self.error_on_read is not None:
            raise self.error_on_read
        return self.chunks.pop(0) if self.chunks else b""


class FakeConnection:
    def __init__(
        self,
        response: FakeResponse | None = None,
        *,
        request_error: BaseException | None = None,
        response_error: BaseException | None = None,
    ) -> None:
        self.response = response
        self.request_error = request_error
        self.response_error = response_error
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False

    def request(self, method: str, url: str, headers: Mapping[str, str] | None = None) -> None:
        if self.request_error is not None:
            raise self.request_error
        self.requests.append((method, url, dict(headers or {})))

    def getresponse(self) -> FakeResponse:
        if self.response_error is not None:
            raise self.response_error
        assert self.response is not None
        return self.response

    def close(self) -> None:
        self.closed = True
