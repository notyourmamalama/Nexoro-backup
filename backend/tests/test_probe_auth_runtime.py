"""M1 runtime verification: the installed libpq really sends no password on negative probes.

A minimal fake PostgreSQL server runs on the loopback interface (127.0.0.1, inside this test
process; nothing leaves the machine and no real database is involved). It accepts one
connection, reads the startup packet and requests authentication; it then records every message the
client sends.

The client connects with the **authentication options produced by** ``probe_connect_kwargs`` for a
negative probe (``require_auth=none`` and the nonexistent ``passfile``). TLS is disabled for this
loopback connection only, because the fake server cannot present a certificate; TLS behaviour is
covered elsewhere. A positive control proves the harness can see a leaked password.
"""

import socket
import struct
import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest

from app.db.settings import database_settings_from_mapping
from app.db.tls_probe import classify_connection_error, probe_connect_kwargs
from tests.synthetic import mapping, write_probe_cas

DUMMY_PASSWORD = "LOOPBACK-ONLY-DUMMY-PASSWORD"
CLEARTEXT_REQUEST = b"R" + struct.pack("!ii", 8, 3)  # AuthenticationCleartextPassword
_SASL_BODY = struct.pack("!i", 10) + b"SCRAM-SHA-256\x00\x00"
SASL_REQUEST = b"R" + struct.pack("!i", 4 + len(_SASL_BODY)) + _SASL_BODY  # AuthenticationSASL
_SSL_REQUEST, _GSSENC_REQUEST = 80877103, 80877104


def _recv_exact(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("client closed early")
        data += chunk
    return data


class FakeServer:
    """One-shot fake server on 127.0.0.1 that requests authentication and records the reply."""

    def __init__(self, auth_request: bytes) -> None:
        self.auth_request = auth_request
        self.received = b""
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = int(self.listener.getsockname()[1])
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.listener.settimeout(15)
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(5)
            length, code = struct.unpack("!ii", _recv_exact(conn, 8))
            while code in (_SSL_REQUEST, _GSSENC_REQUEST):
                conn.sendall(b"N")
                length, code = struct.unpack("!ii", _recv_exact(conn, 8))
            _recv_exact(conn, length - 8)  # startup parameters
            conn.sendall(self.auth_request)
            conn.settimeout(1.5)
            chunks = []
            try:
                while data := conn.recv(4096):
                    chunks.append(data)
            except OSError:
                pass
            self.received = b"".join(chunks)

    def close(self) -> None:
        self.thread.join(timeout=20)
        self.listener.close()


def _message_types(data: bytes) -> list[bytes]:
    types, index = [], 0
    while index + 5 <= len(data):
        types.append(data[index : index + 1])
        index += 1 + struct.unpack("!i", data[index + 1 : index + 5])[0]
    return types


def _attempt(auth_request: bytes, **auth: Any) -> tuple[bytes, str]:
    """Connect to a fresh fake server; return (bytes the client sent after startup, error text)."""
    server = FakeServer(auth_request)
    try:
        with pytest.raises(psycopg.OperationalError) as info:
            psycopg.connect(
                host="127.0.0.1",
                port=server.port,
                user="nexoro_probe",
                dbname="postgres",
                sslmode="disable",  # loopback fake server only; it has no certificate
                gssencmode="disable",
                connect_timeout=10,
                **auth,
            )
    finally:
        server.close()
    return server.received, str(info.value)


@pytest.fixture
def probe_auth(tmp_path: Path) -> dict[str, str]:
    """The authentication options of a real negative probe, as produced by the probe code."""
    write_probe_cas(tmp_path)
    kwargs = probe_connect_kwargs(
        database_settings_from_mapping(mapping()),
        "198.51.100.7",
        mode="wrong_host",
        backend_dir=tmp_path,
        missing_passfile=str(tmp_path / "scratch" / "no-pgpass.conf"),
    )
    assert "password" not in kwargs
    return {"require_auth": kwargs["require_auth"], "passfile": kwargs["passfile"]}


@pytest.fixture
def leaky_passfile(tmp_path: Path) -> str:
    path = tmp_path / "leaky-pgpass.conf"
    path.write_text(f"127.0.0.1:*:*:*:{DUMMY_PASSWORD}\n", encoding="utf-8")
    return str(path)


def test_harness_detects_a_password_sent_from_a_pgpass_file(leaky_passfile: str) -> None:
    """Positive control: without the probe options, libpq sends the pgpass password."""
    received, _ = _attempt(CLEARTEXT_REQUEST, passfile=leaky_passfile)
    assert b"p" in _message_types(received)
    assert DUMMY_PASSWORD.encode() in received


@pytest.mark.parametrize(
    "request_bytes", [CLEARTEXT_REQUEST, SASL_REQUEST], ids=["cleartext", "sasl"]
)
def test_negative_probe_options_send_no_password(
    probe_auth: dict[str, str], request_bytes: bytes
) -> None:
    received, error = _attempt(request_bytes, **probe_auth)
    assert b"p" not in _message_types(received)
    assert classify_connection_error(error) == "authentication"


def test_require_auth_none_alone_blocks_a_pgpass_password(
    probe_auth: dict[str, str], leaky_passfile: str
) -> None:
    received, error = _attempt(
        CLEARTEXT_REQUEST, require_auth=probe_auth["require_auth"], passfile=leaky_passfile
    )
    assert b"p" not in _message_types(received)
    assert DUMMY_PASSWORD.encode() not in received
    assert 'authentication method requirement "none" failed' in error


def test_nonexistent_passfile_alone_supplies_no_password(probe_auth: dict[str, str]) -> None:
    received, error = _attempt(CLEARTEXT_REQUEST, passfile=probe_auth["passfile"])
    assert b"p" not in _message_types(received)
    assert classify_connection_error(error) == "authentication"
