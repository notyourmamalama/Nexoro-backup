"""The key check tool (BAK-T3) on a throwaway PostgreSQL: credentials the real service locked."""

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from app.connectors.crypto import CredentialCipher, CredentialKey
from tests.pg_support import Cluster, provisioned_cluster
from tests.test_pg_connections import CIPHER, KEY, new_connection
from tests.test_pg_integration import Stack, _binaries
from tools import key_check

pytestmark = pytest.mark.pgreal
GOOD = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
WRONG = base64.urlsafe_b64encode(bytes(32)).decode()


@pytest.fixture
def own_cluster() -> Iterator[Cluster]:
    """Its own: the tool judges every credential in the database."""
    cluster = provisioned_cluster(_binaries())
    yield cluster
    cluster.stop()


def test_only_the_right_key_passes_and_nothing_secret_is_printed(
    own_cluster: Cluster, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = Stack(own_cluster)

    @contextmanager
    def reader() -> Iterator[Any]:
        with own_cluster.admin(autocommit=True) as conn:
            conn.read_only = True  # as ``connect`` sets it
            yield conn

    monkeypatch.setattr(key_check, "connect", reader)

    def run(key_id: str, key: str) -> tuple[int, str]:
        monkeypatch.setattr("builtins.input", lambda _: key_id)
        monkeypatch.setattr(key_check, "getpass", lambda _: key)
        code = key_check.main()
        out = capsys.readouterr().out
        assert KEY not in out and (not key or key not in out)
        return code, out

    assert run("k-1", GOOD)[0] == 1  # nothing stored is not a pass
    for _ in range(2):  # two clients
        new_connection(stack, stack.member())
    code, out = run(" k-1 ", f" {GOOD} ")
    assert code == 0 and "2 of 2 opened, locked with key id k-1" in out
    code, out = run("k-1", WRONG)
    assert code == 1 and "0 of 2 opened" in out
    assert run("k-2", GOOD)[0] == 1  # the right key under the wrong id
    for key_id, key in (("k-1", "too-short"), ("k-1", ""), ("", "")):
        code, out = run(key_id, key)
        assert code == 1 and "STOPPED" in out

    # a credential locked with another key: this copy alone is not enough
    monkeypatch.setattr(
        "tests.test_pg_connections.CIPHER",
        CredentialCipher(CredentialKey("k-2", bytes(32)), CredentialKey("k-1", bytes(range(32)))),
    )
    new_connection(stack, stack.member())
    code, out = run("k-1", GOOD)
    assert code == 1 and "2 of 2" in out and "0 of 1 opened, locked with key id k-2" in out
    assert CIPHER.active_key_id == "k-1"
    stack.engine.dispose()
