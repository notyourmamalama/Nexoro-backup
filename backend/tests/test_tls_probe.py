"""DBT-T5 / B2 (offline half): probe arguments keep production TLS, negative probes are
password-free by enforcement, the wrong CA is explicit and unrelated, errors are classified exactly.

The live probes against the real pooler are Stage 1.2b live checks; nothing here connects.
"""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import app.db.tls_probe as tls_probe
from app.db.engine import REQUIRED_AUTH
from app.db.errors import DatabaseConfigError
from app.db.settings import database_settings_from_mapping
from app.db.tls_probe import (
    MISMATCH_HOSTNAME,
    PROBE_FORBIDDEN_ENV,
    WRONG_CA_FIXTURE,
    ProbeMode,
    check_probe_environment,
    classify_connection_error,
    probe_connect_kwargs,
    scram_requirement_refused,
    wrong_ca_path,
)
from tests.synthetic import (
    FAKE_PEM,
    POOLER_HOST,
    REPO_SUPABASE_CA_PEM,
    SYNTHETIC_CA_PEM,
    SYNTHETIC_NOT_CA_PEM,
    TEST_DB_PASSWORD,
    TEST_REF,
    mapping,
    write_cert,
    write_probe_cas,
)

IP = "198.51.100.7"  # TEST-NET-2 documentation address


@pytest.fixture
def backend_dir(tmp_path: Path) -> Path:
    write_probe_cas(tmp_path)
    return tmp_path


def _missing(backend_dir: Path) -> str:
    return str(backend_dir / "scratch" / "no-pgpass.conf")


def _kwargs(backend_dir: Path, *, mode: ProbeMode, hostaddr: str = IP) -> dict[str, object]:
    settings = database_settings_from_mapping(mapping())
    return probe_connect_kwargs(
        settings,
        hostaddr,
        mode=mode,
        backend_dir=backend_dir,
        missing_passfile=_missing(backend_dir),
    )


def test_probes_differ_only_in_host_ca_and_authentication(backend_dir: Path) -> None:
    control = _kwargs(backend_dir, mode="control")
    wrong_host = _kwargs(backend_dir, mode="wrong_host")
    wrong_ca = _kwargs(backend_dir, mode="wrong_ca")
    assert control["host"] == POOLER_HOST
    assert wrong_host["host"] == MISMATCH_HOSTNAME
    assert MISMATCH_HOSTNAME.endswith(".invalid")  # RFC 6761: can never resolve
    assert wrong_ca["host"] == POOLER_HOST
    assert wrong_ca["sslrootcert"] == str(backend_dir / WRONG_CA_FIXTURE)
    assert control["password"] == TEST_DB_PASSWORD
    auth_keys = ("host", "password", "sslrootcert", "require_auth", "passfile", "channel_binding")
    base = {k: v for k, v in control.items() if k not in auth_keys}
    for probe in (
        wrong_host,
        wrong_ca,
        _kwargs(backend_dir, mode="channel_binding"),
        _kwargs(backend_dir, mode="require_scram"),
    ):
        assert {k: v for k, v in probe.items() if k not in auth_keys} == base
    assert control["hostaddr"] == IP
    assert control["user"] == f"postgres.{TEST_REF}"


@pytest.mark.parametrize("mode", ["wrong_host", "wrong_ca"])
def test_negative_probes_are_password_free_by_enforcement(
    backend_dir: Path, mode: ProbeMode
) -> None:
    kwargs = _kwargs(backend_dir, mode=mode)
    assert "password" not in kwargs
    assert TEST_DB_PASSWORD not in repr(kwargs)
    assert kwargs.get("require_auth") == "none"
    assert kwargs.get("passfile") == _missing(backend_dir)
    assert not os.path.lexists(str(kwargs.get("passfile")))


def test_control_probe_requires_scram_and_nothing_else(backend_dir: Path) -> None:
    control = _kwargs(backend_dir, mode="control")
    assert control.get("require_auth") == "scram-sha-256"  # from connect_args (L-3 Phase 2)
    assert "passfile" not in control
    assert "channel_binding" not in control


@pytest.mark.parametrize("mode", ["control", "channel_binding", "require_scram"])
def test_every_authenticated_probe_requires_scram(backend_dir: Path, mode: ProbeMode) -> None:
    assert set(tls_probe.AUTHENTICATED_MODES) == {"control", "channel_binding", "require_scram"}
    kwargs = _kwargs(backend_dir, mode=mode)
    assert kwargs["password"] == TEST_DB_PASSWORD
    assert kwargs.get("require_auth") == REQUIRED_AUTH == tls_probe.SCRAM_ONLY == "scram-sha-256"


# ---- M-1 / L-3: capability checks (recorded, never enforced) ----


def test_channel_binding_check_requires_binding_and_authenticates(backend_dir: Path) -> None:
    kwargs = _kwargs(backend_dir, mode="channel_binding")
    assert kwargs["channel_binding"] == "require"
    assert kwargs["password"] == TEST_DB_PASSWORD
    assert kwargs.get("require_auth") == "scram-sha-256" and "passfile" not in kwargs
    assert kwargs["host"] == POOLER_HOST
    assert kwargs["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")


def test_scram_only_check_requires_scram_and_authenticates(backend_dir: Path) -> None:
    kwargs = _kwargs(backend_dir, mode="require_scram")
    assert kwargs.get("require_auth") == "scram-sha-256"
    assert kwargs["password"] == TEST_DB_PASSWORD
    assert "channel_binding" not in kwargs and "passfile" not in kwargs


def test_scram_only_check_is_refused_without_require_auth_support(backend_dir: Path) -> None:
    with (
        patch.object(tls_probe, "libpq_supports_require_auth", return_value=False),
        pytest.raises(DatabaseConfigError, match="require_auth"),
    ):
        _kwargs(backend_dir, mode="require_scram")
    assert _kwargs(backend_dir, mode="channel_binding")["channel_binding"] == "require"


@pytest.mark.parametrize(
    "message",
    [
        "channel binding is required, but server did not offer an authentication method that "
        "supports channel binding",
        "channel binding required but not supported by server's authentication request",
        "channel binding required, but SSL not in use",
    ],
)
def test_channel_binding_refusals_are_classified(message: str) -> None:
    assert classify_connection_error(message) == "channel_binding_unsupported"


def test_scram_requirement_refusal_is_recognised() -> None:
    assert scram_requirement_refused(
        'authentication method requirement "scram-sha-256" failed: server requested a cleartext '
        "password"
    )
    assert not scram_requirement_refused(
        'authentication method requirement "none" failed: server requested SASL authentication'
    )
    assert not scram_requirement_refused("FATAL: password authentication failed")


@pytest.mark.parametrize("passfile", [None, "relative/no-pgpass.conf", "EXISTING"])
@pytest.mark.parametrize("mode", ["wrong_host", "wrong_ca"])
def test_negative_probes_need_a_nonexistent_absolute_passfile(
    backend_dir: Path, mode: ProbeMode, passfile: str | None
) -> None:
    existing = backend_dir / "pgpass.conf"
    existing.write_text("*:*:*:*:Synth-pgpass-12345\n", encoding="utf-8")
    value = str(existing) if passfile == "EXISTING" else passfile
    with pytest.raises(DatabaseConfigError, match="passfile"):
        probe_connect_kwargs(
            database_settings_from_mapping(mapping()),
            IP,
            mode=mode,
            backend_dir=backend_dir,
            missing_passfile=value,
        )


@pytest.mark.parametrize("mode", ["wrong_host", "wrong_ca"])
def test_negative_probes_are_refused_without_require_auth_support(
    backend_dir: Path, mode: ProbeMode
) -> None:
    with (
        patch.object(tls_probe, "libpq_supports_require_auth", return_value=False),
        pytest.raises(DatabaseConfigError, match="require_auth"),
    ):
        _kwargs(backend_dir, mode=mode)
    assert "password" in _kwargs(backend_dir, mode="control")  # control is unaffected


def test_require_auth_support_detection() -> None:
    assert tls_probe.libpq_supports_require_auth() is True  # installed libpq is 18
    with patch("psycopg.pq.version", return_value=150007):
        assert tls_probe.libpq_supports_require_auth() is False


@pytest.mark.parametrize("name", PROBE_FORBIDDEN_ENV)
def test_password_and_auth_environment_variables_are_refused(name: str) -> None:
    with pytest.raises(DatabaseConfigError, match=name) as info:
        check_probe_environment({name: "Synth-env-value-12345"})
    assert "Synth-env-value-12345" not in str(info.value)
    check_probe_environment({"PGAPPNAME": "x", "PATH": "y"})  # unrelated variables are fine
    assert set(PROBE_FORBIDDEN_ENV) == {"PGPASSWORD", "PGPASSFILE", "PGREQUIREAUTH",
                                        "PGCHANNELBINDING"}  # fmt: skip


# ---- M3: explicit, unrelated wrong CA ----


def test_wrong_ca_is_the_synthetic_fixture_and_unrelated(backend_dir: Path) -> None:
    settings = database_settings_from_mapping(mapping())
    path = wrong_ca_path(settings, backend_dir)
    assert path == backend_dir / "certs" / "unrelated-test-ca.pem"
    assert path.read_text(encoding="utf-8") == SYNTHETIC_CA_PEM


def test_repository_unrelated_ca_is_public_and_identical_to_the_test_fixture() -> None:
    """L-4: production code reads certs/unrelated-test-ca.pem, never the tests/ tree."""
    backend = Path(__file__).resolve().parents[1]
    production = backend / "certs" / "unrelated-test-ca.pem"
    fixture = backend / "tests" / "fixtures" / "synthetic-ca.pem"
    assert production.read_bytes() == fixture.read_bytes()
    assert b"PRIVATE KEY" not in production.read_bytes()
    assert "tests" not in WRONG_CA_FIXTURE.parts


def test_repository_wrong_ca_fixture_is_valid_against_the_repository_ca() -> None:
    """The real layout: backend/tests/fixtures/synthetic-ca.pem vs backend/certs/supabase-ca.crt."""
    backend = Path(__file__).resolve().parents[1]
    assert wrong_ca_path(database_settings_from_mapping(mapping()), backend).is_file()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "missing"),
        (FAKE_PEM, "does not parse"),
        (SYNTHETIC_NOT_CA_PEM, "not a CA"),
    ],
)
def test_unusable_wrong_ca_fixture_is_refused(
    backend_dir: Path, content: str | None, message: str
) -> None:
    fixture = backend_dir / WRONG_CA_FIXTURE
    if content is None:
        fixture.unlink()
    else:
        fixture.write_text(content, encoding="utf-8")
    with pytest.raises(DatabaseConfigError, match=message):
        _kwargs(backend_dir, mode="wrong_ca")


def test_wrong_ca_that_is_or_contains_the_real_ca_is_refused(backend_dir: Path) -> None:
    write_cert(backend_dir, SYNTHETIC_CA_PEM)  # real CA == synthetic CA
    with pytest.raises(DatabaseConfigError, match="not unrelated"):
        _kwargs(backend_dir, mode="wrong_ca")
    write_cert(backend_dir, REPO_SUPABASE_CA_PEM + SYNTHETIC_CA_PEM)  # bundle containing it
    with pytest.raises(DatabaseConfigError, match="not unrelated"):
        _kwargs(backend_dir, mode="wrong_ca")


# ---- common rules ----


@pytest.mark.parametrize(
    "mode", ["control", "channel_binding", "require_scram", "wrong_host", "wrong_ca"]
)
def test_probe_keeps_production_tls(backend_dir: Path, mode: ProbeMode) -> None:
    kwargs = _kwargs(backend_dir, mode=mode)
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2"
    assert kwargs["gssencmode"] == "disable"
    if mode != "wrong_ca":
        assert kwargs["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")


def test_unknown_probe_mode_is_rejected(backend_dir: Path) -> None:
    with pytest.raises(DatabaseConfigError, match="mode"):
        _kwargs(backend_dir, mode="insecure")  # type: ignore[arg-type]


@pytest.mark.parametrize("hostaddr", ["", POOLER_HOST, "198.51.100", "localhost", "1.2.3.4 "])
def test_hostaddr_must_be_a_literal_ip(backend_dir: Path, hostaddr: str) -> None:
    with pytest.raises(DatabaseConfigError, match="literal IP"):
        _kwargs(backend_dir, mode="wrong_host", hostaddr=hostaddr)


def test_ipv6_hostaddr_is_accepted(backend_dir: Path) -> None:
    kwargs = _kwargs(backend_dir, mode="wrong_host", hostaddr="2001:db8::1")
    assert kwargs["hostaddr"] == "2001:db8::1"


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        (
            'connection failed: server certificate for "aws-0.pooler.supabase.com" does not match '
            'host name "nexoro-hostname-mismatch.invalid"',
            "hostname_mismatch",
        ),
        (
            'could not translate host name "nexoro-hostname-mismatch.invalid" to address',
            "dns",
        ),
        ("SSL error: certificate verify failed", "certificate_untrusted"),
        ("connection to server at 198.51.100.7, port 5432 failed: Connection refused", "refused"),
        ("connection to server failed: timeout expired", "timeout"),
        ("FATAL: password authentication failed", "authentication"),
        ("fe_sendauth: no password supplied", "authentication"),
        (
            'authentication method requirement "none" failed: server requested SASL authentication',
            "authentication",
        ),
        ('could not read root certificate file "x"', "other"),
        ("", "other"),
    ],
)
def test_connection_errors_are_classified(message: str, kind: str) -> None:
    assert classify_connection_error(message) == kind
    assert classify_connection_error(message.upper()) == kind


def test_dns_failure_is_never_mistaken_for_hostname_mismatch() -> None:
    message = 'could not translate host name "x.invalid" to address: Name or service not known'
    assert classify_connection_error(message) == "dns"
