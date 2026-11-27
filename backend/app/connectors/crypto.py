"""Credential encryption at rest (SECURITY_PLAN SEC-C5, approved design): AES-256-GCM from the
maintained ``cryptography`` package (a runtime dependency of ``pyjwt[crypto]``). No custom scheme.

- A random 96-bit nonce per seal; the key is chosen by ``key_id`` so keys can be rotated: new data
  is sealed with the ACTIVE key, data sealed with a RETIRED key still opens until it is re-sealed.
- Associated data binds every ciphertext to its purpose, tenant and record id, so a stored
  credential copied into another tenant's row, another connection or another purpose fails to open.
- Every failure is the same ``CredentialError`` with no detail: never key material, never plaintext.

Keys come from the environment mapping the composition root passes in (never ``os.environ`` here).
Unset: ``None`` (credential features fail closed). Half set, malformed or not exactly 32 bytes:
``DatabaseConfigError`` naming the variable, never the value. Key escrow (SEC-C9) is NOT designed
yet; it is a precondition for storing any real credential (SECURITY_PLAN M2, RG2).
"""

import base64
import binascii
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.db.errors import DatabaseConfigError

KEY_ID_VARIABLE = "NEXORO_CREDENTIAL_KEY_ID"
KEY_VARIABLE = "NEXORO_CREDENTIAL_KEY"  # base64url of exactly 32 random bytes
RETIRED_KEY_ID_VARIABLE = "NEXORO_CREDENTIAL_RETIRED_KEY_ID"  # optional, for rotation
RETIRED_KEY_VARIABLE = "NEXORO_CREDENTIAL_RETIRED_KEY"
KEY_BYTES = 32
NONCE_BYTES = 12
_KEY_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_AAD_PREFIX = b"nexoro.credential.v1"


class CredentialError(Exception):
    """A secret could not be sealed or opened. Deliberately says nothing more."""

    def __init__(self) -> None:
        super().__init__("credential unavailable")


@dataclass(frozen=True, slots=True)
class CredentialKey:
    key_id: str
    secret: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if _KEY_ID.fullmatch(self.key_id) is None or len(self.secret) != KEY_BYTES:
            raise ValueError("invalid credential key")


@dataclass(frozen=True, slots=True)
class SealedSecret:
    key_id: str
    nonce: bytes
    ciphertext: bytes


def _aad(purpose: str, tenant_id: UUID, record_id: str) -> bytes:
    return b"\x00".join(
        (_AAD_PREFIX, purpose.encode(), str(tenant_id).encode(), record_id.encode())
    )


class CredentialCipher:
    def __init__(self, active: CredentialKey, *retired: CredentialKey) -> None:
        keys = (active, *retired)
        if len({k.key_id for k in keys}) != len(keys):
            raise ValueError("credential key ids must be distinct")
        self._active = active
        self._keys = {k.key_id: AESGCM(k.secret) for k in keys}

    @property
    def active_key_id(self) -> str:
        return self._active.key_id

    def seal(
        self, plaintext: bytes, *, purpose: str, tenant_id: UUID, record_id: str
    ) -> SealedSecret:
        nonce = os.urandom(NONCE_BYTES)
        aad = _aad(purpose, tenant_id, record_id)
        try:
            ciphertext = self._keys[self._active.key_id].encrypt(nonce, plaintext, aad)
        except Exception:
            raise CredentialError from None
        return SealedSecret(self._active.key_id, nonce, ciphertext)

    def open(self, sealed: SealedSecret, *, purpose: str, tenant_id: UUID, record_id: str) -> bytes:
        aead = self._keys.get(sealed.key_id)
        if aead is None or len(sealed.nonce) != NONCE_BYTES:
            raise CredentialError
        try:
            return aead.decrypt(
                sealed.nonce, sealed.ciphertext, _aad(purpose, tenant_id, record_id)
            )
        except (InvalidTag, ValueError):
            raise CredentialError from None


def _load_key(environ: Mapping[str, str], id_var: str, key_var: str) -> CredentialKey | None:
    key_id, raw = environ.get(id_var, ""), environ.get(key_var, "")
    if not key_id and not raw:
        return None
    if not key_id or not raw:
        raise DatabaseConfigError(f"{id_var} and {key_var} must be set together")
    if _BASE64URL.fullmatch(raw) is None:
        raise DatabaseConfigError(f"{key_var} is not base64url")
    try:
        secret = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (binascii.Error, ValueError):
        raise DatabaseConfigError(f"{key_var} is not base64url") from None
    if len(secret) != KEY_BYTES:
        raise DatabaseConfigError(f"{key_var} must decode to exactly {KEY_BYTES} bytes")
    try:
        return CredentialKey(key_id, secret)
    except ValueError:
        raise DatabaseConfigError(f"{id_var} is not a valid key id") from None


def load_cipher(environ: Mapping[str, str]) -> CredentialCipher | None:
    """The cipher from ``environ``; ``None`` when no active key is configured."""
    active = _load_key(environ, KEY_ID_VARIABLE, KEY_VARIABLE)
    retired = _load_key(environ, RETIRED_KEY_ID_VARIABLE, RETIRED_KEY_VARIABLE)
    if active is None:
        if retired is not None:
            raise DatabaseConfigError(f"{RETIRED_KEY_VARIABLE} needs an active {KEY_VARIABLE}")
        return None
    try:
        return CredentialCipher(active, *([retired] if retired else []))
    except ValueError:
        raise DatabaseConfigError("credential key ids must be distinct") from None
