"""Tenant context signer and its reference verifier (offline)."""

import base64
import hashlib
import hmac
import json
from uuid import UUID

import pytest

from app.db.principal_context import (
    ContextKey,
    KeyStatus,
    PrincipalContextRejected,
    PrincipalContextSigner,
    verify_principal_token,
)
from app.db.tenant_context import TenantContextSigner, verify_tenant_token

SECRET = bytes(range(64, 96))
USER = UUID("00000000-0000-4000-8000-000000000001")
TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000a2")
NOW = 1_800_000_000.0
TXID = 4242
KEYS = {"k-1": (SECRET, KeyStatus.ACTIVE)}


def signer() -> TenantContextSigner:
    return TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forge(**changes: object) -> str:
    payload: dict[str, object] = {
        "exp": int(NOW) + 30,
        "kid": "k-1",
        "kind": "tenant",
        "tenant_id": str(TENANT),
        "txid": str(TXID),
        "user_id": str(USER),
    }
    payload.update(changes)
    body = b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    sig = hmac.new(SECRET, f"v1.{body}".encode(), hashlib.sha256).digest()
    return f"v1.{body}.{b64(sig)}"


def verify(token: str | None, txid: int = TXID, now: float = NOW) -> tuple[UUID, UUID] | None:
    return verify_tenant_token(token, KEYS, txid=txid, now=now)


def test_a_signed_context_names_the_user_and_the_tenant() -> None:
    assert verify(signer().sign(USER, TENANT, TXID)) == (USER, TENANT)


def test_the_signer_matches_the_specified_payload() -> None:
    assert signer().sign(USER, TENANT, TXID) == forge()  # same fields, same canonical bytes


def test_no_context_is_no_tenant_and_a_principal_context_grants_no_tenant() -> None:
    assert verify(None) is None and verify("") is None
    principal = PrincipalContextSigner(ContextKey("k-1", SECRET), lambda: NOW).sign(USER, TXID)
    assert verify(principal) is None


def test_a_tenant_context_is_no_principal() -> None:
    token = signer().sign(USER, TENANT, TXID)
    assert verify_principal_token(token, KEYS, txid=TXID, now=NOW) is None


def test_another_transaction_an_expired_or_far_future_token_is_refused() -> None:
    token = signer().sign(USER, TENANT, TXID)
    for kwargs in ({"txid": TXID + 1}, {"now": NOW + 31}, {"now": NOW - 31}):
        with pytest.raises(PrincipalContextRejected):
            verify(token, **kwargs)


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "platform_admin"},
        {"kind": None},
        {"tenant_id": "not-a-uuid"},
        {"tenant_id": None},
        {"user_id": None},
        {"txid": "abc"},
        {"exp": "soon"},
        {"kid": "unknown"},
    ],
)
def test_a_signed_but_malformed_payload_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(PrincipalContextRejected):
        verify(forge(**changes))


def test_the_tenant_cannot_be_swapped_without_the_key() -> None:
    version, body, signature = signer().sign(USER, TENANT, TXID).split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["tenant_id"] = str(OTHER_TENANT)
    swapped = b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(PrincipalContextRejected):
        verify(f"{version}.{swapped}.{signature}")


def test_a_bad_key_signature_padding_or_shape_is_refused() -> None:
    token = signer().sign(USER, TENANT, TXID)
    with pytest.raises(PrincipalContextRejected):
        verify_tenant_token(token, {"k-1": (bytes(32), KeyStatus.ACTIVE)}, txid=TXID, now=NOW)
    with pytest.raises(PrincipalContextRejected):
        verify_tenant_token(token, {"k-1": (SECRET, KeyStatus.REVOKED)}, txid=TXID, now=NOW)
    for bad in (token + "=", token + ".x", "v2." + token[3:], "nonsense"):
        with pytest.raises(PrincipalContextRejected):
            verify(bad)


def test_the_signer_hides_its_key_and_refuses_a_bad_transaction_id() -> None:
    assert "k-1" not in repr(signer()) and SECRET.hex() not in repr(signer())
    with pytest.raises(ValueError, match="txid"):
        signer().sign(USER, TENANT, 0)
