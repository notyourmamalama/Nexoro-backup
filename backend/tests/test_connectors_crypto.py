"""Credential encryption (offline): AES-GCM bound to tenant, record and purpose; key rotation;
fail-closed loading that never names a value."""

import base64
from uuid import UUID, uuid4

import pytest

from app.connectors import crypto
from app.connectors.crypto import (
    CredentialCipher,
    CredentialError,
    CredentialKey,
    SealedSecret,
    load_cipher,
)
from app.db.errors import DatabaseConfigError

TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER = UUID("00000000-0000-4000-8000-0000000000a2")
K1 = CredentialKey("k-1", bytes(range(32)))
K2 = CredentialKey("k-2", bytes(range(32, 64)))
SECRET = b'{"access_token": "ya29.TOP-SECRET"}'


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def seal(cipher: CredentialCipher, record: str = "c-1", tenant: UUID = TENANT) -> SealedSecret:
    return cipher.seal(SECRET, purpose="connection", tenant_id=tenant, record_id=record)


def test_a_sealed_secret_opens_only_where_it_was_sealed() -> None:
    cipher = CredentialCipher(K1)
    sealed = seal(cipher)
    assert SECRET not in sealed.ciphertext and b"TOP-SECRET" not in sealed.ciphertext
    assert cipher.open(sealed, purpose="connection", tenant_id=TENANT, record_id="c-1") == SECRET
    for kwargs in (
        {"tenant_id": OTHER, "record_id": "c-1", "purpose": "connection"},  # another tenant's row
        {"tenant_id": TENANT, "record_id": "c-2", "purpose": "connection"},  # another connection
        {"tenant_id": TENANT, "record_id": "c-1", "purpose": "oauth_state"},  # another purpose
    ):
        with pytest.raises(CredentialError):
            cipher.open(sealed, **kwargs)  # type: ignore[arg-type]


def test_tampering_a_wrong_key_or_an_unknown_key_id_all_fail_the_same_way() -> None:
    cipher = CredentialCipher(K1)
    sealed = seal(cipher)
    flipped = bytes([sealed.ciphertext[0] ^ 1]) + sealed.ciphertext[1:]
    bad = (
        SealedSecret(sealed.key_id, sealed.nonce, flipped),
        SealedSecret(sealed.key_id, bytes(12), sealed.ciphertext),
        SealedSecret(sealed.key_id, b"short", sealed.ciphertext),
        SealedSecret("k-9", sealed.nonce, sealed.ciphertext),
        sealed,  # right data, opened by a cipher holding a different key under the same id
    )
    other_key = CredentialCipher(CredentialKey("k-1", K2.secret))
    for item in bad[:-1]:
        with pytest.raises(CredentialError) as raised:
            cipher.open(item, purpose="connection", tenant_id=TENANT, record_id="c-1")
        assert str(raised.value) == "credential unavailable" and raised.value.__cause__ is None
    with pytest.raises(CredentialError):
        other_key.open(sealed, purpose="connection", tenant_id=TENANT, record_id="c-1")


def test_every_seal_uses_a_fresh_nonce() -> None:
    cipher = CredentialCipher(K1)
    nonces = {seal(cipher).nonce for _ in range(50)}
    assert len(nonces) == 50 and all(len(n) == 12 for n in nonces)


def test_rotation_new_data_uses_the_active_key_and_old_data_still_opens() -> None:
    old = seal(CredentialCipher(K1))
    rotated = CredentialCipher(K2, K1)  # K2 is active, K1 retired
    assert old.key_id == "k-1" and rotated.active_key_id == "k-2"
    assert rotated.open(old, purpose="connection", tenant_id=TENANT, record_id="c-1") == SECRET
    fresh = seal(rotated)
    assert fresh.key_id == "k-2"
    retired_only_gone = CredentialCipher(K2)  # once K1 is dropped, K1-sealed data is unreadable
    with pytest.raises(CredentialError):
        retired_only_gone.open(old, purpose="connection", tenant_id=TENANT, record_id="c-1")
    assert retired_only_gone.open(fresh, purpose="connection", tenant_id=TENANT, record_id="c-1")


def test_a_key_never_shows_in_its_repr_and_must_be_32_bytes_with_a_plain_id() -> None:
    assert "\\x" not in repr(K1) and str(K1.secret) not in repr(K1)
    for key_id, secret in (
        ("k", b"x" * 31),
        ("k", b"x" * 33),
        ("bad id!", b"x" * 32),
        ("", b"x" * 32),
    ):
        with pytest.raises(ValueError):
            CredentialKey(key_id, secret)
    with pytest.raises(ValueError):
        CredentialCipher(K1, K1)


GOOD = {crypto.KEY_ID_VARIABLE: "k-1", crypto.KEY_VARIABLE: b64(K1.secret)}


def test_loading_from_the_environment_fails_closed_and_never_names_a_value() -> None:
    assert load_cipher({}) is None  # nothing configured: credential features stay off
    cipher = load_cipher(GOOD)
    assert cipher is not None and cipher.active_key_id == "k-1"
    both = load_cipher(
        {
            **GOOD,
            crypto.RETIRED_KEY_ID_VARIABLE: "k-0",
            crypto.RETIRED_KEY_VARIABLE: b64(K2.secret),
        }
    )
    assert both is not None
    cases = {
        "half set": {crypto.KEY_ID_VARIABLE: "k-1"},
        "not base64url": {**GOOD, crypto.KEY_VARIABLE: "not base64 !!"},
        "too short": {**GOOD, crypto.KEY_VARIABLE: b64(b"x" * 16)},
        "too long": {**GOOD, crypto.KEY_VARIABLE: b64(b"x" * 48)},
        "bad id": {**GOOD, crypto.KEY_ID_VARIABLE: "has space"},
        "retired alone": {
            crypto.RETIRED_KEY_ID_VARIABLE: "k-0",
            crypto.RETIRED_KEY_VARIABLE: b64(K2.secret),
        },
        "same id twice": {
            **GOOD,
            crypto.RETIRED_KEY_ID_VARIABLE: "k-1",
            crypto.RETIRED_KEY_VARIABLE: b64(K2.secret),
        },
    }
    for name, environ in cases.items():
        with pytest.raises(DatabaseConfigError) as raised:
            load_cipher(environ)
        text = str(raised.value)
        assert not any(v in text for v in environ.values() if len(v) > 8), name


def test_the_helper_uses_a_random_record_id_format_agnostically() -> None:
    cipher = CredentialCipher(K1)
    record = str(uuid4())
    sealed = cipher.seal(b"x", purpose="connection", tenant_id=TENANT, record_id=record)
    assert cipher.open(sealed, purpose="connection", tenant_id=TENANT, record_id=record) == b"x"
