"""T-SCRAM1: SCRAM-SHA-256 verifier generation, validated against RFC 7677 and by a full simulated
SCRAM exchange. Offline; no database."""

import base64
import hashlib
import hmac
import traceback

import pytest
from pydantic import SecretStr

from app.db.scram import (
    DEFAULT_ITERATIONS,
    VERIFIER_PATTERN,
    ScramError,
    derive_keys,
    is_scram_verifier,
    scram_sha256_verifier,
)

# RFC 7677, section 3 (SCRAM-SHA-256 example exchange).
RFC_PASSWORD = b"pencil"
RFC_SALT_B64 = "W22ZaJ0SNY7soEsUEjb6gQ=="
RFC_CLIENT_FIRST_BARE = "n=user,r=rOprNGfwEbeRWgbNEkqO"
RFC_SERVER_FIRST = (
    "r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096"
)
RFC_CLIENT_FINAL_NO_PROOF = "c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
RFC_CLIENT_PROOF = "dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ="
RFC_SERVER_SIGNATURE = "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="

PASSWORD = "synthetic-scram-password-0123456789abcdefXYZ"  # 44 printable ASCII chars


def _h(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def test_key_derivation_matches_rfc7677_vector() -> None:
    client_key, stored_key, server_key = derive_keys(
        RFC_PASSWORD, base64.b64decode(RFC_SALT_B64), 4096
    )
    auth_message = (
        f"{RFC_CLIENT_FIRST_BARE},{RFC_SERVER_FIRST},{RFC_CLIENT_FINAL_NO_PROOF}".encode()
    )
    proof = bytes(a ^ b for a, b in zip(client_key, _h(stored_key, auth_message), strict=True))
    assert base64.b64encode(proof).decode() == RFC_CLIENT_PROOF
    assert base64.b64encode(_h(server_key, auth_message)).decode() == RFC_SERVER_SIGNATURE


def test_verifier_has_postgresql_format_and_encodes_the_rfc_keys() -> None:
    salt = base64.b64decode(RFC_SALT_B64)
    verifier = scram_sha256_verifier(
        "pencil-padded-to-satisfy-the-length-policy-xx", salt=salt
    ).get_secret_value()
    match = VERIFIER_PATTERN.fullmatch(verifier)
    assert match is not None
    iterations, salt_b64, stored_b64, server_b64 = match.groups()
    assert int(iterations) == DEFAULT_ITERATIONS
    assert salt_b64 == RFC_SALT_B64
    _, stored, server = derive_keys(b"pencil-padded-to-satisfy-the-length-policy-xx", salt, 4096)
    assert base64.b64decode(stored_b64) == stored
    assert base64.b64decode(server_b64) == server


def test_simulated_scram_exchange_accepts_right_password_and_rejects_wrong() -> None:
    """Server side holds only the verifier; client side knows only the password."""
    verifier = scram_sha256_verifier(PASSWORD).get_secret_value()
    match = VERIFIER_PATTERN.fullmatch(verifier)
    assert match is not None
    iterations, salt_b64, stored_b64, server_b64 = match.groups()
    stored_key = base64.b64decode(stored_b64)
    auth_message = b"n=nexoro,r=abc,r=abcdef,s=" + salt_b64.encode() + b",i=" + iterations.encode()

    def client_proof(password: str) -> bytes:
        client_key, client_stored, _ = derive_keys(
            password.encode(), base64.b64decode(salt_b64), int(iterations)
        )
        return bytes(
            a ^ b for a, b in zip(client_key, _h(client_stored, auth_message), strict=True)
        )

    def server_accepts(proof: bytes) -> bool:
        recovered_client_key = bytes(
            a ^ b for a, b in zip(proof, _h(stored_key, auth_message), strict=True)
        )
        return hmac.compare_digest(hashlib.sha256(recovered_client_key).digest(), stored_key)

    assert server_accepts(client_proof(PASSWORD))
    assert not server_accepts(client_proof(PASSWORD[:-1] + "!"))
    assert base64.b64decode(server_b64)  # ServerKey present


def test_each_verifier_uses_a_fresh_random_salt() -> None:
    first = scram_sha256_verifier(PASSWORD).get_secret_value()
    second = scram_sha256_verifier(PASSWORD).get_secret_value()
    assert first != second


def test_verifier_is_secret_and_never_contains_the_password() -> None:
    verifier = scram_sha256_verifier(SecretStr(PASSWORD))
    assert isinstance(verifier, SecretStr)
    assert PASSWORD not in verifier.get_secret_value()
    assert verifier.get_secret_value() not in repr(verifier) + str(verifier)
    assert is_scram_verifier(verifier.get_secret_value())


@pytest.mark.parametrize(
    ("password", "kwargs", "message"),
    [
        ("short", {}, "at least 32"),
        ("x" * 31, {}, "at least 32"),
        ("has space " + "x" * 30, {}, "printable ASCII"),
        ("non-ascii-é" + "x" * 30, {}, "printable ASCII"),
        ("tab\t" + "x" * 30, {}, "printable ASCII"),
        (PASSWORD, {"iterations": 1000}, "iterations"),
        (PASSWORD, {"salt": b"short"}, "salt"),
    ],
)
def test_unsuitable_inputs_are_rejected_without_echoing_the_password(
    password: str, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(ScramError, match=message) as info:
        scram_sha256_verifier(password, **kwargs)  # type: ignore[arg-type]
    text = str(info.value) + "".join(traceback.format_exception(info.value))
    assert password not in text


_SALT = "A" * 22 + "=="
_KEY = "B" * 43 + "="


@pytest.mark.parametrize(
    "value",
    [
        "",
        "md5abc",
        "pencil",
        "SCRAM-SHA-256$4096:abc",
        "SCRAM-SHA-256$x:a$b:c",
        f"SCRAM-SHA-256$4096:{'A' * 20}=={'$'}{_KEY}:{_KEY}",  # 15-byte salt
        f"SCRAM-SHA-256$4096:{_SALT}${'B' * 42}==:{_KEY}",  # 31-byte StoredKey
        f"SCRAM-SHA-256$4096:{_SALT}${_KEY}:{'B' * 47}=",  # 35-byte ServerKey
        f"SCRAM-SHA-256$999:{_SALT}${_KEY}:{_KEY}",  # too few iterations
        f"SCRAM-SHA-256$04096:{_SALT}${_KEY}:{_KEY}",  # leading zero
        f"SCRAM-SHA-256$4096:{_SALT}${_KEY}:{_KEY}\n",  # trailing newline
        f"scram-sha-256$4096:{_SALT}${_KEY}:{_KEY}",
        f"SCRAM-SHA-256$4096:{_SALT}${_KEY}:{_KEY}'; --",
    ],
)
def test_non_verifiers_are_recognised(value: str) -> None:
    assert not is_scram_verifier(value)


def test_exact_shape_is_accepted_and_generated() -> None:
    assert is_scram_verifier(f"SCRAM-SHA-256$4096:{_SALT}${_KEY}:{_KEY}")
    for _ in range(20):  # random salts and keys always produce the exact shape
        assert is_scram_verifier(scram_sha256_verifier(PASSWORD).get_secret_value())


def test_salt_must_be_exactly_sixteen_bytes() -> None:
    for size in (15, 17, 32):
        with pytest.raises(ScramError, match="exactly 16"):
            scram_sha256_verifier(PASSWORD, salt=b"s" * size)
