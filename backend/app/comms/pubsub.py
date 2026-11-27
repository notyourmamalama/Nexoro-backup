# ruff: noqa: E501 - prose docstrings
"""Authentication of Google Cloud Pub/Sub push deliveries (the transport of Gmail push notifications).

Google's documented push authentication: the subscription is created with a push endpoint and a
service account; every delivery then carries ``Authorization: Bearer <OIDC JWT>`` signed by Google
(``iss`` accounts.google.com, ``aud`` the audience configured on the subscription, ``email`` the
subscription's service account, ``email_verified`` true). Signing keys are Google's public JWKS.
Anything else is refused, with no detail, before the body is parsed.

The body envelope is ``{"message": {"data": <base64 of {"emailAddress", "historyId"}>, ...}}``.
Its content is only a HINT that a mailbox changed: nothing in it selects a tenant, agent or
connection (the URL routes, the stored mailbox address is compared, the content is fetched from
Gmail with the connection's own credential).

Verified against Google's published design, NOT against a live Pub/Sub delivery."""

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import jwt

from app.db.errors import DatabaseConfigError

AUDIENCE_VARIABLE = "NEXORO_GMAIL_PUSH_AUDIENCE"
SERVICE_ACCOUNT_VARIABLE = "NEXORO_GMAIL_PUSH_SERVICE_ACCOUNT"
TOPIC_VARIABLE = "NEXORO_GMAIL_TOPIC"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
MAX_BODY_BYTES = 64_000
GMAIL_PUSH_PATH = "/api/v1/webhooks/gmail/{tenant}/{connection}"


class PushRejected(Exception):  # noqa: N818 - an HTTP-level refusal, carries no detail
    """The delivery is not an authentic Google Pub/Sub push for this deployment."""


class PushMalformed(Exception):  # noqa: N818 - authentic but unusable: acknowledged, never retried
    """An authentic envelope that does not carry a Gmail notification."""


@dataclass(frozen=True, slots=True)
class PushConfig:
    audience: str  # exactly the audience set on the push subscription
    service_account: str  # the subscription's service account email
    topic: str  # projects/<project>/topics/<topic>, the Gmail watch target


def load_push_config(environ: Mapping[str, str]) -> PushConfig | None:
    """The push settings, ``None`` when none are set (Gmail push is then off); half set is an error."""
    names = (AUDIENCE_VARIABLE, SERVICE_ACCOUNT_VARIABLE, TOPIC_VARIABLE)
    values = [environ.get(n, "") for n in names]
    if not any(values):
        return None
    missing = [n for n, v in zip(names, values, strict=True) if not v]
    if missing:
        raise DatabaseConfigError(f"{', '.join(missing)} must be set together with the others")
    audience, account, topic = values
    if (
        not audience.startswith("https://")
        or "@" not in account
        or not topic.startswith("projects/")
    ):
        raise DatabaseConfigError("the Gmail push settings are malformed")
    return PushConfig(audience, account, topic)


class KeySource(Protocol):
    def signing_key(self, token: str) -> Any: ...


class GoogleKeys:
    """Google's JWKS, fetched and cached by PyJWT. Tests inject their own ``KeySource``."""

    def __init__(self, url: str = JWKS_URL) -> None:
        self._client = jwt.PyJWKClient(url, cache_keys=True, timeout=5)

    def signing_key(self, token: str) -> Any:
        return self._client.get_signing_key_from_jwt(token).key


def verify_push(authorization: str | None, config: PushConfig, keys: KeySource) -> None:
    """Returns when the bearer token is a valid, fresh Google OIDC token for THIS subscription's
    audience and service account; raises ``PushRejected`` otherwise (every failure alike)."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise PushRejected
    try:
        claims = jwt.decode(
            token,
            keys.signing_key(token),
            algorithms=["RS256"],  # never the token's own choice of algorithm
            audience=config.audience,
            options={"require": ["exp", "iss", "aud"]},
        )
    except Exception:  # bad signature, expired, wrong audience, unreachable keys: all the same
        raise PushRejected from None
    if (
        claims.get("iss") not in ISSUERS
        or claims.get("email_verified") is not True
        or claims.get("email") != config.service_account
    ):
        raise PushRejected


def parse_notification(body: bytes) -> tuple[str, str]:
    """(mailbox address, history id) from a Pub/Sub push envelope, or ``PushMalformed``."""
    try:
        if len(body) > MAX_BODY_BYTES:
            raise PushMalformed
        envelope = json.loads(body)
        data = json.loads(base64.b64decode(envelope["message"]["data"], validate=True))
        address, history = data["emailAddress"], str(data["historyId"])
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise PushMalformed from None
    if not isinstance(address, str) or "@" not in address or not history.isdigit():
        raise PushMalformed
    return address.lower(), history


def push_url(base: str, tenant_id: object, connection_id: object) -> str:
    """The push endpoint to configure on the Pub/Sub subscription for one connection."""
    if not base.startswith("https://"):
        raise ValueError("a push endpoint must be https")
    return base.rstrip("/") + GMAIL_PUSH_PATH.format(tenant=tenant_id, connection=connection_id)
