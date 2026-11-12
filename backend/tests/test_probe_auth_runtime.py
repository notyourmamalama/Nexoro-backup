"""M1 runtime verification: the installed libpq really sends no password on negative probes.

A minimal fake PostgreSQL server runs on the loopback interface (127.0.0.1, inside this test
process; nothing leaves the machine and no real database is involved). It accepts one
connection, reads the startup packet and requests authentication; it then records every message the
client sends.

The client connects with the **authentication options produced by** ``probe_connect_kwargs`` for a
negative probe (``require_auth=none`` and the nonexistent ``passfile``). TLS is disabled for this
loopback connection only, because the fake server cannot present a certificate; TLS behaviour is
covered elsewhere. A positive control proves the harness can see a leaked password.

The over-TLS tests need ``openssl`` to create an ephemeral certificate. Locally they skip without
it; CI and release verification must run them with ``NEXORO_REQUIRE_TLS_TESTS=1``, e.g.
``NEXORO_REQUIRE_TLS_TESTS=1 python -m pytest``, so that a missing ``openssl`` fails instead.
"""

import os
import shutil
import socket
import ssl
import struct
import subprocess
import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest

from app.db.engine import connect_args
from app.db.settings import database_settings_from_mapping
from app.db.tls_probe import (
    ProbeMode,
    classify_connection_error,
    probe_connect_kwargs,
    scram_requirement_refused,
)
from tests.synthetic import mapping, write_probe_cas

DUMMY_PASSWORD = "LOOPBACK-ONLY-DUMMY-PASSWORD"
CLEARTEXT_REQUEST = b"R" + struct.pack("!ii", 8, 3)  # AuthenticationCleartextPassword
MD5_REQUEST = b"R" + struct.pack("!ii", 12, 5) + b""  # AuthenticationMD5Password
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

    def __init__(self, auth_request: bytes, tls: ssl.SSLContext | None = None) -> None:
        self.auth_request = auth_request
        self.tls = tls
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
        sock = conn
        try:
            sock.settimeout(5)
            length, code = struct.unpack("!ii", _recv_exact(sock, 8))
            while code in (_SSL_REQUEST, _GSSENC_REQUEST):
                if code == _SSL_REQUEST and self.tls is not None:
                    sock.sendall(b"S")  # accept TLS; everything after this is encrypted
                    sock = self.tls.wrap_socket(sock, server_side=True)
                else:
                    sock.sendall(b"N")
                length, code = struct.unpack("!ii", _recv_exact(sock, 8))
            _recv_exact(sock, length - 8)  # startup parameters
            sock.sendall(self.auth_request)
            sock.settimeout(1.5)
            chunks = []
            try:
                while data := sock.recv(4096):
                    chunks.append(data)
            except OSError:
                pass
            self.received = b"".join(chunks)
        except (OSError, ConnectionError):
            pass
        finally:
            sock.close()
            conn.close()

    def close(self) -> None:
        self.thread.join(timeout=20)
        self.listener.close()


def _message_types(data: bytes) -> list[bytes]:
    types, index = [], 0
    while index + 5 <= len(data):
        types.append(data[index : index + 1])
        index += 1 + struct.unpack("!i", data[index + 1 : index + 5])[0]
    return types


def _attempt(
    auth_request: bytes, tls: ssl.SSLContext | None = None, **auth: Any
) -> tuple[bytes, str]:
    """Connect to a fresh fake server; return (bytes the client sent after startup, error text).

    With ``tls``, the server accepts the client's SSLRequest and completes a real TLS handshake
    (``sslmode=require``: encrypted but not verified, because the certificate is ephemeral).
    """
    server = FakeServer(auth_request, tls)
    try:
        with pytest.raises(psycopg.OperationalError) as info:
            psycopg.connect(
                host="127.0.0.1",
                port=server.port,
                user="nexoro_probe",
                dbname="postgres",
                sslmode="require" if tls is not None else "disable",  # loopback fake server only
                gssencmode="disable",
                connect_timeout=10,
                **auth,
            )
    finally:
        server.close()
    return server.received, str(info.value)


@pytest.fixture
def probe_auth(tmp_path: Path) -> dict[str, Any]:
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
    probe_auth: dict[str, Any], request_bytes: bytes
) -> None:
    received, error = _attempt(request_bytes, **probe_auth)
    assert b"p" not in _message_types(received)
    assert classify_connection_error(error) == "authentication"


def test_require_auth_none_alone_blocks_a_pgpass_password(
    probe_auth: dict[str, Any], leaky_passfile: str
) -> None:
    received, error = _attempt(
        CLEARTEXT_REQUEST, require_auth=probe_auth["require_auth"], passfile=leaky_passfile
    )
    assert b"p" not in _message_types(received)
    assert DUMMY_PASSWORD.encode() not in received
    assert 'authentication method requirement "none" failed' in error


def test_nonexistent_passfile_alone_supplies_no_password(probe_auth: dict[str, Any]) -> None:
    received, error = _attempt(CLEARTEXT_REQUEST, passfile=probe_auth["passfile"])
    assert b"p" not in _message_types(received)
    assert classify_connection_error(error) == "authentication"


# ---------------------------------------------------------------- M-1 / L-3 capability options

IP = "198.51.100.7"


def _capability_options(tmp_path: Path, mode: ProbeMode) -> dict[str, Any]:
    """The option the real probe code adds for ``mode`` (channel_binding or require_auth).

    Every authenticated probe also inherits ``require_auth=scram-sha-256`` from ``connect_args``
    (asserted in test_tls_probe.py); the channel-binding tests isolate the binding option alone.
    """
    write_probe_cas(tmp_path)
    kwargs = probe_connect_kwargs(
        database_settings_from_mapping(mapping()), IP, mode=mode, backend_dir=tmp_path
    )
    key = "channel_binding" if mode == "channel_binding" else "require_auth"
    return {key: kwargs[key]}


def _production_auth(tmp_path: Path) -> dict[str, Any]:
    """The authentication options every authenticated engine and probe passes to libpq."""
    write_probe_cas(tmp_path)
    args = connect_args(database_settings_from_mapping(mapping()), tmp_path)
    return {k: args[k] for k in ("require_auth", "channel_binding") if k in args}


AUTH_OK = b"R" + struct.pack("!ii", 8, 0)  # AuthenticationOk without any authentication (trust)


@pytest.mark.parametrize(
    "request_bytes",
    [CLEARTEXT_REQUEST, MD5_REQUEST, AUTH_OK],
    ids=["cleartext", "md5", "no-authentication"],
)
@pytest.mark.parametrize("env_override", [None, "password", "md5,password,none"])
def test_production_auth_options_disclose_no_password_unless_scram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_bytes: bytes, env_override: str | None
) -> None:
    """L-3 Phase 2: the enforced option fails closed, and beats ``PGREQUIREAUTH`` if it is set.

    (The engines also refuse ``PGREQUIREAUTH``; this proves the explicit argument would win anyway.)
    """
    options = _production_auth(tmp_path)
    assert options == {"require_auth": "scram-sha-256"}  # channel_binding left at libpq default
    if env_override is not None:
        monkeypatch.setenv("PGREQUIREAUTH", env_override)
    received, error = _attempt(request_bytes, password=DUMMY_PASSWORD, **options)
    assert b"p" not in _message_types(received)
    assert DUMMY_PASSWORD.encode() not in received
    assert scram_requirement_refused(error)


def test_pgrequireauth_is_honoured_without_the_explicit_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive control: libpq does read PGREQUIREAUTH, so the override test above is meaningful."""
    monkeypatch.setenv("PGREQUIREAUTH", "scram-sha-256")
    received, error = _attempt(CLEARTEXT_REQUEST, password=DUMMY_PASSWORD)
    assert b"p" not in _message_types(received)
    assert scram_requirement_refused(error)
    monkeypatch.setenv("PGREQUIREAUTH", "password")
    received, _ = _attempt(CLEARTEXT_REQUEST, password=DUMMY_PASSWORD)
    assert DUMMY_PASSWORD.encode() in received  # the harness sees the password when allowed


REQUIRE_TLS_TESTS_ENV = "NEXORO_REQUIRE_TLS_TESTS"


def _openssl_or_skip() -> str:
    """Path to ``openssl`` for the TLS fake-server tests.

    Locally, a missing ``openssl`` skips those tests. In CI or release verification run with
    ``NEXORO_REQUIRE_TLS_TESTS=1`` (review finding L-1), a missing ``openssl`` FAILS them instead,
    so the over-TLS evidence can never disappear silently.
    """
    openssl = shutil.which("openssl")
    if openssl is None:
        if os.environ.get(REQUIRE_TLS_TESTS_ENV) == "1":
            pytest.fail(f"openssl is required ({REQUIRE_TLS_TESTS_ENV}=1) but was not found")
        pytest.skip("openssl is not available to create an ephemeral certificate")
    return openssl


@pytest.fixture
def tls_context(tmp_path: Path) -> ssl.SSLContext:
    """A server TLS context with an ephemeral self-signed certificate (key only in tmp_path)."""
    openssl = _openssl_or_skip()
    key, cert = tmp_path / "server.key", tmp_path / "server.crt"
    subprocess.run(  # noqa: S603
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-out", str(cert), "-days", "1", "-subj", "/CN=localhost"],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


@pytest.mark.parametrize(
    "request_bytes", [CLEARTEXT_REQUEST, MD5_REQUEST], ids=["cleartext", "md5"]
)
def test_scram_only_option_sends_no_password_for_other_methods(
    tmp_path: Path, request_bytes: bytes
) -> None:
    options = _capability_options(tmp_path, "require_scram")
    assert options == {"require_auth": "scram-sha-256"}
    received, error = _attempt(request_bytes, password=DUMMY_PASSWORD, **options)
    assert b"p" not in _message_types(received)
    assert DUMMY_PASSWORD.encode() not in received
    assert scram_requirement_refused(error)


def test_channel_binding_option_without_tls_sends_nothing(tmp_path: Path) -> None:
    """No-TLS control: channel binding cannot work without TLS; libpq refuses first."""
    options = _capability_options(tmp_path, "channel_binding")
    assert options == {"channel_binding": "require"}
    received, error = _attempt(SASL_REQUEST, password=DUMMY_PASSWORD, **options)
    assert b"p" not in _message_types(received)
    assert classify_connection_error(error) == "channel_binding_unsupported"


def test_tls_harness_sees_a_password_sent_over_tls(tls_context: ssl.SSLContext) -> None:
    """Positive control: the TLS fake server decrypts and records what the client sends."""
    received, _ = _attempt(
        CLEARTEXT_REQUEST, tls=tls_context, password=DUMMY_PASSWORD, channel_binding="disable"
    )
    assert b"p" in _message_types(received)
    assert DUMMY_PASSWORD.encode() in received


def test_channel_binding_over_tls_with_scram_but_no_scram_plus_sends_no_proof(
    tmp_path: Path, tls_context: ssl.SSLContext
) -> None:
    """The server offers ordinary SCRAM-SHA-256 only (no SCRAM-SHA-256-PLUS) over real TLS."""
    options = _capability_options(tmp_path, "channel_binding")
    received, error = _attempt(SASL_REQUEST, tls=tls_context, password=DUMMY_PASSWORD, **options)
    assert b"p" not in _message_types(received)  # no SASL response, so no proof at all
    assert DUMMY_PASSWORD.encode() not in received
    assert classify_connection_error(error) == "channel_binding_unsupported"


# ---- L-1: missing openssl skips locally but fails in CI / release mode ----


def test_missing_openssl_skips_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.delenv(REQUIRE_TLS_TESTS_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception):
        _openssl_or_skip()


def test_missing_openssl_fails_when_tls_tests_are_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv(REQUIRE_TLS_TESTS_ENV, "1")
    with pytest.raises(pytest.fail.Exception, match="openssl is required"):
        _openssl_or_skip()


# ---- L-2: channel binding required vs cleartext / MD5 requests (over real TLS) ----


@pytest.mark.parametrize(
    "request_bytes", [CLEARTEXT_REQUEST, MD5_REQUEST], ids=["cleartext", "md5"]
)
def test_channel_binding_over_tls_refuses_cleartext_and_md5_requests(
    tmp_path: Path, tls_context: ssl.SSLContext, request_bytes: bytes
) -> None:
    options = _capability_options(tmp_path, "channel_binding")
    received, error = _attempt(request_bytes, tls=tls_context, password=DUMMY_PASSWORD, **options)
    assert b"p" not in _message_types(received)  # no password and no MD5 hash
    assert DUMMY_PASSWORD.encode() not in received
    assert classify_connection_error(error) == "channel_binding_unsupported"


def test_tls_harness_sees_an_md5_response_over_tls(tls_context: ssl.SSLContext) -> None:
    """Positive control for the MD5 case: without channel binding the client does answer."""
    received, _ = _attempt(
        MD5_REQUEST, tls=tls_context, password=DUMMY_PASSWORD, channel_binding="disable"
    )
    assert b"p" in _message_types(received)
