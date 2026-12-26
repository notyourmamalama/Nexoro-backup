# ruff: noqa: T201 - a command-line tool
"""Does the SAFE COPY of the credential key open what is stored? (SEC-C9, BAK-T3; staging only)

    python -m tools.key_check

Type the key id and the key from the safe copy (password manager or paper), not from Render: this
checks the copy. The locked credentials are read READ-ONLY and opened in memory. Only counts and key
ids are printed. The key and the credentials are never printed, stored or sent, and no provider is
called. It passes only if this one key opens every stored credential.
"""

import sys
from collections import Counter
from getpass import getpass

import psycopg

from app.connectors.crypto import (
    KEY_ID_VARIABLE,
    KEY_VARIABLE,
    CredentialCipher,
    CredentialError,
    SealedSecret,
    load_cipher,
)
from app.connectors.service import _CONNECTION
from app.db.errors import DatabaseConfigError, StagingIsolationError
from tools.staging_load import Connection, _read, connect

STORED = (
    "SELECT tenant_id, connection_id, key_id, nonce, ciphertext FROM nexoro.connection_credentials"
)


def check(conn: Connection, cipher: CredentialCipher) -> bool:
    stored = _read(conn, STORED)
    opened: Counter[str] = Counter()
    for tenant, connection, key_id, nonce, ciphertext in stored:
        try:
            cipher.open(
                SealedSecret(key_id, bytes(nonce), bytes(ciphertext)),
                purpose=_CONNECTION,
                tenant_id=tenant,
                record_id=str(connection),
            )
        except CredentialError:
            continue
        opened[key_id] += 1
    for key_id, count in sorted(Counter(row[2] for row in stored).items()):
        print(f"{opened[key_id]} of {count} opened, locked with key id {key_id}")
    if not stored:
        print("FAIL: nothing is stored, so the copy could not be checked")
        return False
    if opened.total() == len(stored):
        print("PASS: this copy opens every stored credential")
        return True
    print("FAIL: this copy does not open every stored credential (check the key id and the key)")
    return False


def main() -> int:
    try:
        cipher = load_cipher(
            {
                KEY_ID_VARIABLE: input("Key id, from the safe copy: ").strip(),
                KEY_VARIABLE: getpass("Key, from the safe copy (hidden): ").strip(),
            }
        )
        if cipher is None:
            print("STOPPED: no key id and no key were typed")
            return 1
        with connect() as conn:
            return 0 if check(conn, cipher) else 1
    except (DatabaseConfigError, StagingIsolationError) as refused:
        print(f"STOPPED: {refused}")  # these name a setting, never its value
    except psycopg.Error as error:
        print(f"STOPPED: database error {error.sqlstate or type(error).__name__}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
