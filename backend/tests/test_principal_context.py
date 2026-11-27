"""The signed principal context (DS-1): the token format and its executable specification.

``verify_principal_token`` mirrors ``nexoro_sec.verified_principal()``. These tests prove the Python
signer and the reference verifier agree, and that every way of tampering with a token is refused.
They say nothing about PostgreSQL itself: the SQL implementation is checked structurally in
``test_principal_sql.py`` and, where a local PostgreSQL is available, in ``test_principal_live.py``.
"""

import base64
import hashlib
import hmac
import json
import re
from uuid import UUID

import pytest

from app.db.principal_context import (
    KIND,
    LIFETIME_SECONDS,
    MAX_ACCEPTED_LIFETIME_SECONDS,
    ContextKey,
    KeyStatus,
    PrincipalContextRejected,
    PrincipalContextSigner,
    verify_principal_token,
)

USER = UUID("11111111-1111-4111-8111-111111111111")
OTHER = UUID("22222222-2222-4222-8222-222222222222")
SECRET = b"synthetic-principal-context-key-000000"  # test-only
OTHER_SECRET = b"another-synthetic-context-key-1111111"
NOW = 1_800_000_000.0
TXID = 424242
KEYS = {"k1": (SECRET, KeyStatus.ACTIVE)}


def signer(secret: bytes = SECRET, kid: str = "k1", now: float = NOW) -> PrincipalContextSigner:
    return PrincipalContextSigner(ContextKey(kid, secret), clock=lambda: now)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forge(payload: dict[str, object], secret: bytes = SECRET, version: str = "v1") -> str:
    """A token signed correctly over a payload the test controls."""
    body = b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    message = f"{version}.{body}"
    return f"{message}.{b64(hmac.new(secret, message.encode(), hashlib.sha256).digest())}"


def good_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "exp": int(NOW) + LIFETIME_SECONDS,
        "kid": "k1",
        "kind": KIND,
        "txid": str(TXID),
        "user_id": str(USER),
    }
    payload.update(overrides)
    return payload


def verify(token: str | None, **overrides: object) -> UUID | None:
    arguments: dict[str, object] = {"txid": TXID, "now": NOW}
    arguments.update(overrides)
    return verify_principal_token(token, KEYS, **arguments)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- the happy path


def test_a_signed_token_verifies_for_its_transaction_and_names_one_user() -> None:
    assert verify(signer().sign(USER, TXID)) == USER


def test_the_token_has_the_documented_shape() -> None:
    token = signer().sign(USER, TXID)
    version, body, signature = token.split(".")
    assert version == "v1"
    assert re.fullmatch(r"[A-Za-z0-9_-]+", body) and re.fullmatch(r"[A-Za-z0-9_-]+", signature)
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert payload == good_payload()
    assert set(payload) == {"exp", "kid", "kind", "txid", "user_id"}  # nothing else is carried


def test_the_token_is_valid_for_30_seconds_and_database_allows_a_little_skew() -> None:
    token = signer().sign(USER, TXID)
    assert verify(token, now=NOW + LIFETIME_SECONDS - 1) == USER
    for later in (NOW + LIFETIME_SECONDS, NOW + LIFETIME_SECONDS + 1, NOW + 3600):
        with pytest.raises(PrincipalContextRejected):
            verify(token, now=later)
    assert MAX_ACCEPTED_LIFETIME_SECONDS == 60 and LIFETIME_SECONDS == 30


def test_a_retiring_key_still_verifies_and_a_revoked_one_does_not() -> None:
    token = signer().sign(USER, TXID)
    assert verify_principal_token(token, {"k1": (SECRET, KeyStatus.RETIRING)}, txid=TXID, now=NOW)
    with pytest.raises(PrincipalContextRejected):
        verify_principal_token(token, {"k1": (SECRET, KeyStatus.REVOKED)}, txid=TXID, now=NOW)


# ------------------------------------------------------------------- no context is not a failure


@pytest.mark.parametrize("empty", [None, ""])
def test_no_context_means_no_principal_not_an_error(empty: str | None) -> None:
    assert verify(empty) is None  # the database then answers with zero rows


# ------------------------------------------------------------------------- every refusal


def test_a_token_for_another_transaction_is_refused() -> None:
    token = signer().sign(USER, TXID)
    for other_txid in (TXID + 1, TXID - 1, 1):
        with pytest.raises(PrincipalContextRejected):
            verify(token, txid=other_txid)


def test_a_token_signed_with_another_key_or_unknown_kid_is_refused() -> None:
    with pytest.raises(PrincipalContextRejected):
        verify(signer(OTHER_SECRET).sign(USER, TXID))
    with pytest.raises(PrincipalContextRejected):
        verify(signer(kid="not-loaded").sign(USER, TXID))


@pytest.mark.parametrize(
    "payload",
    [
        good_payload(kind="platform_admin"),
        good_payload(kind=None),
        good_payload(user_id="not-a-uuid"),
        good_payload(user_id=None),
        good_payload(txid="abc"),
        good_payload(txid=None),
        good_payload(exp="soon"),
        good_payload(exp=None),
        good_payload(exp=float("inf")),
        good_payload(kid=None),
        good_payload(kid=5),
    ],
)
def test_a_correctly_signed_but_malformed_payload_is_refused(payload: dict[str, object]) -> None:
    with pytest.raises(PrincipalContextRejected):
        verify(forge(payload))


def test_a_tenant_context_is_no_principal_and_grants_nothing() -> None:
    # S3b: same key, same transaction, correct signature, but ``kind`` is tenant. Both verifiers run
    # in the policies of one role, so the other kind is "not mine" (NULL: zero rows), not an error.
    assert verify(forge(good_payload(kind="tenant"))) is None


def test_the_user_cannot_be_swapped_without_the_key() -> None:
    version, body, signature = signer().sign(USER, TXID).split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["user_id"] = str(OTHER)
    swapped = b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(PrincipalContextRejected):
        verify(f"{version}.{swapped}.{signature}")


@pytest.mark.parametrize(
    "token",
    [
        "garbage",
        "v1",
        "v1.a",
        "v1.a.b.c",
        ".a.b",
        "v2.e30.AAAA",
        "v1..",
        "v1.!!!.AAAA",
        "v1.e30.!!!",
        "v1.e30.",
        " ",
        "v1.W10.AAAA",  # payload is a JSON array
        "v1.bnVsbA.AAAA",  # payload is JSON null
    ],
)
def test_malformed_tokens_are_refused(token: str) -> None:
    with pytest.raises(PrincipalContextRejected):
        verify(token)


def test_a_wrong_version_is_refused_even_when_correctly_signed() -> None:
    with pytest.raises(PrincipalContextRejected):
        verify(forge(good_payload(), version="v2"))


def test_a_truncated_or_altered_signature_is_refused() -> None:
    token = signer().sign(USER, TXID)
    for broken in (token[:-2], token[:-1] + ("A" if token[-1] != "A" else "B"), token + "A"):
        with pytest.raises(PrincipalContextRejected):
            verify(broken)


def test_a_deeply_nested_payload_is_refused_not_a_crash() -> None:
    deep = b64(b"[" * 5000 + b"]" * 5000)
    message = f"v1.{deep}"
    token = f"{message}.{b64(hmac.new(SECRET, message.encode(), hashlib.sha256).digest())}"
    with pytest.raises(PrincipalContextRejected):
        verify(token)


def test_the_refusal_carries_no_detail() -> None:
    with pytest.raises(PrincipalContextRejected) as error:
        verify(signer(OTHER_SECRET).sign(USER, TXID))
    assert str(error.value) == "principal context rejected"
    assert error.value.__cause__ is None


# ------------------------------------------------------------------------- keys and the signer


def test_keys_must_be_long_enough_and_never_print_their_secret() -> None:
    with pytest.raises(ValueError, match="at least"):
        ContextKey("k1", b"short")
    with pytest.raises(ValueError, match="key id"):
        ContextKey("bad kid!", SECRET)
    key = ContextKey("k1", SECRET)
    for text in (repr(key), str(key), repr(PrincipalContextSigner(key))):
        assert SECRET.decode() not in text and "hidden" in text


def test_the_signer_rejects_a_non_positive_transaction_id() -> None:
    for txid in (0, -1):
        with pytest.raises(ValueError, match="txid"):
            signer().sign(USER, txid)


def test_the_reference_verifier_accepts_only_the_canonical_spelling() -> None:
    """Parity with the SQL verifier: no padding, no standard alphabet, no spare trailing bits."""
    from app.db.principal_context import PrincipalContextRejected, _unb64

    assert _unb64("AQID") == b"\x01\x02\x03" and _unb64("AQI") == b"\x01\x02"
    for bad in ("", "AQI=", "AQID=", "A+ID", "A/ID", "AQ ID", "AQI\n", "AQJ", "A", "AQIDB"):
        with pytest.raises(PrincipalContextRejected):
            _unb64(bad)  # "AQJ" decodes like "AQI" but has non-zero spare bits
