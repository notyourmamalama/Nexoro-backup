# ruff: noqa: E501 - prose docstrings and SQL-like schema text
"""Webhook signature verification, Standard Webhooks / Svix scheme (used by AgentMail and Resend).

Signed content is ``{svix-id}.{svix-timestamp}.{raw body}``, HMAC-SHA256 with the base64 key that
follows the ``whsec_`` prefix of the secret, base64-encoded; the ``svix-signature`` header holds one
or more space-separated ``v1,<signature>`` values. Standard library only: the scheme is a public
specification and this adds no dependency. Comparison is constant time, the timestamp must be fresh
(replay window), and the body is verified as RECEIVED bytes, never re-serialised JSON.

Verified against the specification's construction, NOT against a live vendor delivery."""

import base64
import binascii
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime

TOLERANCE_SECONDS = 300
MAX_BODY_BYTES = 256_000


class WebhookError(Exception):
    """The delivery is not authentic or not fresh. Carries no detail on purpose."""


def _header(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    raise WebhookError


def sign(secret: str, message_id: str, timestamp: str, body: bytes) -> str:
    """The ``v1,...`` signature for a delivery (used by tests and by anything that must sign)."""
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        raise WebhookError from None
    mac = hmac.new(key, f"{message_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    now: datetime | None = None,
    tolerance: int = TOLERANCE_SECONDS,
) -> str:
    """Returns the delivery id when the signature is valid and fresh; else raises ``WebhookError``."""
    if len(body) > MAX_BODY_BYTES:
        raise WebhookError
    message_id = _header(headers, "svix-id")
    timestamp = _header(headers, "svix-timestamp")
    signatures = _header(headers, "svix-signature")
    try:
        sent_at = datetime.fromtimestamp(int(timestamp), UTC)
    except (ValueError, OverflowError, OSError):
        raise WebhookError from None
    if abs(((now or datetime.now(UTC)) - sent_at).total_seconds()) > tolerance:
        raise WebhookError
    expected = sign(secret, message_id, timestamp, body)
    if not any(hmac.compare_digest(expected, given) for given in signatures.split()):
        raise WebhookError
    return message_id


WEBHOOK_PATH = "/api/v1/webhooks/mail/{tenant}/{connection}"


CHANNEL_WEBHOOK_PATH = "/api/v1/webhooks/channels/{tenant}/{connection}"  # chat and phone


def delivery_url(
    base: str, tenant_id: object, connection_id: object, provider: object = None
) -> str:
    """The URL a provider is told to deliver to: the deployment's own https origin plus the tenant
    and connection ids. The ids only ROUTE the request; they are never trusted (the signature is
    checked against the secret sealed in THAT connection, and the service identity is per tenant)."""
    if not base.startswith("https://"):
        raise ValueError("a delivery URL must be https")
    path = CHANNEL_WEBHOOK_PATH if hasattr(provider, "channel_kind") else WEBHOOK_PATH
    return base.rstrip("/") + path.format(tenant=tenant_id, connection=connection_id)
