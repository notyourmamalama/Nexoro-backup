"""Helpers for the live TLS checks DBT-T5 / B2 (Stage 1.2b), run only against nexoro-test.

Raw psycopg connections go to the real pooler IP address, supplied explicitly as ``hostaddr``:

- control: ``host`` = the real pooler host, the downloaded Supabase root CA -> must succeed (proves
  the IP and route are correct). Authenticates; runs only inside a read-only transaction.
- every authenticated probe inherits ``require_auth=scram-sha-256`` from ``connect_args`` (L-3
  Phase 2): libpq sends no password unless the server asks for SCRAM-SHA-256.
- capability checks (record, never enforce): the control connection plus ``channel_binding=require``
  (V10 / DBT-T6), or the explicit SCRAM-only check (review finding L-3; now also implied by the
  control connection). If unsupported, libpq refuses before sending any authentication proof or
  password.
- wrong host: ``host`` = a deliberately wrong name -> must fail **certificate hostname
  verification**.
- wrong CA: ``sslrootcert`` = ``certs/unrelated-test-ca.pem``, a public CA unrelated to Supabase
  whose private key was discarded, so no server certificate can chain to it -> must fail
  **certificate chain verification**.

With ``hostaddr`` set, libpq connects to that address without resolving ``host`` through DNS and
verifies the server certificate against ``host``. Every other TLS setting is the production one
(verify-full, TLSv1.2 minimum, GSSAPI disabled).

The two negative probes are password-free **by enforcement, not by omission** (review finding M1):
- no ``password`` keyword;
- ``require_auth=none``, replacing the inherited ``scram-sha-256``: libpq aborts if the server asks
  for any authentication, before sending anything (libpq 16+; the probes are refused on an older
  libpq);
- ``passfile`` = an explicit path that does not exist, so no pgpass file is consulted;
- ``PGPASSWORD``, ``PGPASSFILE``, ``PGREQUIREAUTH`` and ``PGCHANNELBINDING`` must be unset
  (``check_probe_environment``), so libpq's environment fallbacks cannot supply or alter anything.
If certificate verification ever unexpectedly passed, the probe fails with an authentication error,
which is classified ``authentication`` and reported as inconclusive, never as a pass.
"""

import ipaddress
import os
import re
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Literal

from psycopg import pq

from app.core.env_files import BACKEND_DIR
from app.db.engine import connect_args
from app.db.errors import DatabaseConfigError
from app.db.settings import DatabaseSettings
from app.db.url import build_admin_url

MISMATCH_HOSTNAME: Final = "nexoro-hostname-mismatch.invalid"
# Relative to the backend directory. A public, self-signed CA certificate unrelated to Supabase;
# its private key was discarded when it was generated, so no server certificate can chain to it.
# Identical to tests/fixtures/synthetic-ca.pem (asserted by the tests); see certs/README.md.
WRONG_CA_FIXTURE: Final = Path("certs") / "unrelated-test-ca.pem"
NEGATIVE_REQUIRE_AUTH: Final = "none"
PROBE_FORBIDDEN_ENV: Final = ("PGPASSWORD", "PGPASSFILE", "PGREQUIREAUTH", "PGCHANNELBINDING")
MIN_LIBPQ_FOR_REQUIRE_AUTH: Final = 160000

ProbeMode = Literal["control", "channel_binding", "require_scram", "wrong_host", "wrong_ca"]
PROBE_MODES: tuple[ProbeMode, ...] = (
    "control",
    "channel_binding",
    "require_scram",
    "wrong_host",
    "wrong_ca",
)
# Authenticated probes send the real password, only after verify-full TLS succeeds.
AUTHENTICATED_MODES: tuple[ProbeMode, ...] = ("control", "channel_binding", "require_scram")
# Capability checks (V10 / DBT-T6 and review finding L-3): record support; never enforce here.
CHANNEL_BINDING_REQUIRED: Final = "require"
SCRAM_ONLY: Final = "scram-sha-256"

ErrorKind = Literal[
    "hostname_mismatch",
    "certificate_untrusted",
    "dns",
    "refused",
    "timeout",
    "channel_binding_unsupported",
    "authentication",
    "other",
]

_PATTERNS: tuple[tuple[ErrorKind, tuple[str, ...]], ...] = (
    ("hostname_mismatch", ("does not match host name",)),
    (
        "dns",
        ("could not translate host name", "nodename nor servname", "name or service not known"),
    ),
    ("certificate_untrusted", ("certificate verify failed", "unable to get local issuer")),
    ("refused", ("connection refused",)),
    ("timeout", ("timeout expired", "timed out")),
    # libpq refuses before sending any authentication proof when channel binding is required but
    # the server (or the connection) cannot provide it.
    ("channel_binding_unsupported", ("channel binding",)),
    (
        "authentication",
        (
            "password authentication failed",
            "no password supplied",
            "authentication method requirement",
        ),
    ),
)

_PEM_BLOCK = re.compile(
    r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----", re.MULTILINE
)


def check_probe_environment(environ: Mapping[str, str] | None = None) -> None:
    """Refuse when libpq environment variables could supply a password or alter authentication."""
    env = os.environ if environ is None else environ
    present = sorted(name for name in PROBE_FORBIDDEN_ENV if env.get(name))
    if present:
        raise DatabaseConfigError(
            "Refusing: libpq environment variables that can supply a password or change "
            f"authentication are set: {', '.join(present)}. Unset them."
        )


def libpq_supports_require_auth() -> bool:
    """True if the installed libpq understands ``require_auth`` (libpq 16+)."""
    if pq.version() < MIN_LIBPQ_FOR_REQUIRE_AUTH:
        return False
    return any(option.keyword == b"require_auth" for option in pq.Conninfo.get_defaults())


def _pem_blocks(path: Path) -> set[str]:
    return {
        "".join(block.split()) for block in _PEM_BLOCK.findall(path.read_text(encoding="ascii"))
    }


def wrong_ca_path(settings: DatabaseSettings, backend_dir: Path = BACKEND_DIR) -> Path:
    """The explicit unrelated CA for the wrong-CA probe, validated.

    It must exist, parse as at least one CA certificate, and share no certificate with the
    configured Supabase root CA file.
    """
    path = backend_dir / WRONG_CA_FIXTURE
    if not path.is_file():
        raise DatabaseConfigError("wrong-CA probe: the unrelated test CA file is missing")
    try:
        context = ssl.create_default_context(cafile=str(path))
    except (ssl.SSLError, OSError, ValueError):
        raise DatabaseConfigError(
            "wrong-CA probe: the unrelated test CA file does not parse"
        ) from None
    if context.cert_store_stats().get("x509_ca", 0) < 1:
        raise DatabaseConfigError("wrong-CA probe: the unrelated test CA file is not a CA")
    real_ca = settings.resolved_ssl_root_cert(backend_dir)
    if path.resolve() == real_ca.resolve() or (
        real_ca.is_file() and _pem_blocks(path) & _pem_blocks(real_ca)
    ):
        raise DatabaseConfigError("wrong-CA probe: the CA is not unrelated to the Supabase CA")
    return path


def probe_connect_kwargs(
    settings: DatabaseSettings,
    hostaddr: str,
    *,
    mode: ProbeMode,
    backend_dir: Path = BACKEND_DIR,
    missing_passfile: str | None = None,
) -> dict[str, Any]:
    """psycopg.connect keyword arguments for one probe.

    Negative probes need ``missing_passfile``: an absolute path that does not exist.
    """
    if mode not in PROBE_MODES:
        raise DatabaseConfigError("unknown TLS probe mode")
    try:
        ipaddress.ip_address(hostaddr)
    except ValueError:
        raise DatabaseConfigError("hostaddr must be a literal IP address") from None
    admin = build_admin_url(settings)
    kwargs: dict[str, Any] = {
        "host": MISMATCH_HOSTNAME if mode == "wrong_host" else admin.host,
        "hostaddr": hostaddr,
        "port": admin.port,
        "dbname": admin.database,
        "user": admin.username,
        **connect_args(settings, backend_dir),
    }
    if mode in AUTHENTICATED_MODES:
        kwargs["password"] = admin.password
        if mode == "channel_binding":
            kwargs["channel_binding"] = CHANNEL_BINDING_REQUIRED
        if mode == "require_scram":
            if not libpq_supports_require_auth():
                raise DatabaseConfigError(
                    "Refusing the SCRAM-only check: the installed libpq does not support "
                    "require_auth"
                )
            kwargs["require_auth"] = SCRAM_ONLY
        return kwargs
    if not libpq_supports_require_auth():
        raise DatabaseConfigError(
            "Refusing negative TLS probes: the installed libpq does not support require_auth"
        )
    if (
        missing_passfile is None
        or not os.path.isabs(missing_passfile)
        or os.path.lexists(missing_passfile)
    ):
        raise DatabaseConfigError(
            "negative TLS probes need an absolute passfile path that does not exist"
        )
    kwargs["require_auth"] = NEGATIVE_REQUIRE_AUTH
    kwargs["passfile"] = missing_passfile
    if mode == "wrong_ca":
        kwargs["sslrootcert"] = str(wrong_ca_path(settings, backend_dir))
    return kwargs


def scram_requirement_refused(message: str) -> bool:
    """True if libpq refused because the server asked for something other than SCRAM-SHA-256.

    libpq aborts before sending any password in that case (``require_auth=scram-sha-256``).
    """
    return f'authentication method requirement "{SCRAM_ONLY}" failed' in message.lower()


def classify_connection_error(message: str) -> ErrorKind:
    """Classify a libpq connection error message (case-insensitive)."""
    lowered = message.lower()
    for kind, needles in _PATTERNS:
        if any(needle in lowered for needle in needles):
            return kind
    return "other"
