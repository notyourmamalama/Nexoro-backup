"""SCRAM-SHA-256 password verifiers computed client-side (requirement R1).

PostgreSQL stores a role password as a verifier
``SCRAM-SHA-256$<iterations>:<salt>$<StoredKey>:<ServerKey>`` (RFC 5802 / RFC 7677). If the value
sent in ``ALTER ROLE ... PASSWORD`` already has this form, PostgreSQL stores it as-is, so the
plaintext password never reaches the server.

Implementation: Python's standard library only (PBKDF2-HMAC-SHA256, HMAC-SHA256, SHA-256);
validated against the RFC 7677 test vector in the test suite. PostgreSQL applies SASLprep to
passwords; to make SASLprep provably the identity, only printable ASCII without spaces is accepted.

The verifier is returned as ``SecretStr``. It is not the password, but it is sensitive (it allows
offline guessing of weak passwords and impersonating the server to clients) and is never printed.
"""

import base64
import hashlib
import hmac
import os
import re

from pydantic import SecretStr

DEFAULT_ITERATIONS = 4096  # PostgreSQL's default scram_iterations (decision D5)
SALT_BYTES = 16
MIN_PASSWORD_LENGTH = 32

_PRINTABLE_ASCII_NO_SPACE = re.compile(r"^[\x21-\x7e]+$")
# Exact shape of a verifier this module produces: 16-byte salt (22 base64 chars + "=="), 32-byte
# StoredKey and ServerKey (43 chars + "="), iterations 1000-999999999. The same text is used
# server-side (``bootstrap_sql``) in a PostgreSQL ``~`` match, so it must mean the same in Python
# ``re`` and PostgreSQL ARE: ``[$]`` instead of a backslash escape (no dependence on
# ``standard_conforming_strings``), and no quote, percent sign or backslash at all.
VERIFIER_REGEX = (
    "^SCRAM-SHA-256[$]([1-9][0-9]{3,8}):([A-Za-z0-9+/]{22}==)"
    "[$]([A-Za-z0-9+/]{43}=):([A-Za-z0-9+/]{43}=)$"
)
VERIFIER_PATTERN = re.compile(VERIFIER_REGEX)


class ScramError(ValueError):
    """The password or parameters are unsuitable. Messages never contain the password."""


def _hmac_sha256(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def derive_keys(password: bytes, salt: bytes, iterations: int) -> tuple[bytes, bytes, bytes]:
    """Return (ClientKey, StoredKey, ServerKey) as defined in RFC 5802 section 3."""
    salted = hashlib.pbkdf2_hmac("sha256", password, salt, iterations)
    client_key = _hmac_sha256(salted, b"Client Key")
    stored_key = hashlib.sha256(client_key).digest()
    server_key = _hmac_sha256(salted, b"Server Key")
    return client_key, stored_key, server_key


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def scram_sha256_verifier(
    password: SecretStr | str,
    *,
    salt: bytes | None = None,
    iterations: int = DEFAULT_ITERATIONS,
    min_length: int = MIN_PASSWORD_LENGTH,
) -> SecretStr:
    """Compute a PostgreSQL SCRAM-SHA-256 verifier for ``password``."""
    raw = password.get_secret_value() if isinstance(password, SecretStr) else password
    if len(raw) < min_length:
        raise ScramError(f"password must be at least {min_length} characters")
    if _PRINTABLE_ASCII_NO_SPACE.fullmatch(raw) is None:
        raise ScramError(
            "password must be printable ASCII without spaces (SASLprep must be identity)"
        )
    if iterations < DEFAULT_ITERATIONS:
        raise ScramError(f"iterations must be at least {DEFAULT_ITERATIONS}")
    salt_bytes = os.urandom(SALT_BYTES) if salt is None else salt
    if len(salt_bytes) != SALT_BYTES:
        raise ScramError(f"salt must be exactly {SALT_BYTES} bytes")
    _, stored_key, server_key = derive_keys(raw.encode("ascii"), salt_bytes, iterations)
    return SecretStr(
        f"SCRAM-SHA-256${iterations}:{_b64(salt_bytes)}${_b64(stored_key)}:{_b64(server_key)}"
    )


def is_scram_verifier(value: str) -> bool:
    """True if ``value`` is a SCRAM-SHA-256 verifier of exactly the shape this module produces.

    Exact lengths matter: PostgreSQL treats a ``SCRAM-SHA-256$...`` string it cannot parse as a
    *plaintext* password and hashes it, so a malformed verifier must never reach the server.
    """
    return VERIFIER_PATTERN.fullmatch(value) is not None


def verifier_search_terms(verifier: str) -> tuple[str, str]:
    """Distinctive fragments of a THROWAWAY verifier for searching logs: (salt, StoredKey prefix).

    Only for the SEC-T8b canary, whose password is random, never used and rolled back. Never call
    this on a real verifier, and never print a whole verifier: a fragment is enough to find it.
    """
    if not is_scram_verifier(verifier):
        raise ValueError("not a SCRAM-SHA-256 verifier")
    salt = verifier.split("$")[1].split(":", 1)[1]
    stored_key = verifier.split("$")[2].split(":", 1)[0]
    return salt, stored_key[:20]
