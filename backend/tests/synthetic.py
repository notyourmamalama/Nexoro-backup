"""Synthetic configuration for unit tests. No real project refs, passwords, keys or certificates.

Every secret here is fake but distinctive, so tests can assert it never appears in any output.
"""

import re
from pathlib import Path

TEST_REF = "testrefaaaaaaaaaaaaa"
DEV_REF = "devrefbbbbbbbbbbbbbb"
POOLER_HOST = "aws-9-synthetic-region.pooler.supabase.com"  # fake; matches the pooler pattern

# Synthetic secrets (contain characters that need percent-encoding in a URL).
TEST_DB_PASSWORD = "Synth@Test#Pw/12345"
DEV_DB_PASSWORD = "Synth@Dev#Pw/67890"
# Satisfies the L-2 structural policy (>= 40 chars, >= 16 distinct, no char > 25%); still fake.
TEST_APP_PASSWORD = "Synthetic-App-Pw-test-K7q2Xr9Lm4Vb8Tn3Wz6Hd5Pj"
TEST_CONTEXT_KEY = "synthetic-context-key-test-111111111111111"

# Percent-encoded forms (what a correct env file contains).
TEST_DB_PASSWORD_ENC = "Synth%40Test%23Pw%2F12345"
DEV_DB_PASSWORD_ENC = "Synth%40Dev%23Pw%2F67890"

SECRETS = [
    TEST_DB_PASSWORD,
    DEV_DB_PASSWORD,
    TEST_DB_PASSWORD_ENC,
    DEV_DB_PASSWORD_ENC,
    TEST_APP_PASSWORD,
    TEST_CONTEXT_KEY,
    "Synth",  # fragment shared by both DB passwords
    "12345",
    "67890",
]

FIXTURES = Path(__file__).parent / "fixtures"
# Self-signed synthetic certificates generated for tests only (private keys were discarded).
SYNTHETIC_CA_PEM = (FIXTURES / "synthetic-ca.pem").read_text(encoding="utf-8")
SYNTHETIC_NOT_CA_PEM = (FIXTURES / "synthetic-not-ca.pem").read_text(encoding="utf-8")

# Has a PEM header but is not a parseable certificate.
FAKE_PEM = (
    "-----BEGIN CERTIFICATE-----\n"
    "U1lOVEhFVElDLU5PVC1BLVJFQUwtQ0VSVElGSUNBVEU=\n"
    "-----END CERTIFICATE-----\n"
)


def admin_url(
    ref: str = TEST_REF, password_enc: str = TEST_DB_PASSWORD_ENC, host: str = POOLER_HOST
) -> str:
    return f"postgresql://postgres.{ref}:{password_enc}@{host}:5432/postgres"


def mapping(**overrides: str) -> dict[str, str]:
    values = {
        "ENVIRONMENT": "test",
        "SUPABASE_PROJECT_REF": TEST_REF,
        "SUPABASE_URL": f"https://{TEST_REF}.supabase.co",
        "DATABASE_ADMIN_URL": admin_url(),
        "NEXORO_APP_DB_PASSWORD": TEST_APP_PASSWORD,
        "TENANT_CONTEXT_KEY_ID": "test-k1",
        "TENANT_CONTEXT_KEY": TEST_CONTEXT_KEY,
    }
    values.update(overrides)
    return values


def write_env(path: Path, values: dict[str, str]) -> Path:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


def write_cert(backend_dir: Path, content: str = SYNTHETIC_CA_PEM) -> Path:
    cert = backend_dir / "certs" / "supabase-ca.crt"
    cert.parent.mkdir(parents=True, exist_ok=True)
    cert.write_text(content, encoding="utf-8")
    return cert


def assert_no_secrets(text: str) -> None:
    leaked = [s for s in SECRETS if s in text]
    assert not leaked, f"secret material leaked: {len(leaked)} item(s)"


# The real, public Supabase root CA committed in the repository (no private key; see certs/README).
REPO_SUPABASE_CA_PEM = (
    Path(__file__).resolve().parents[1] / "certs" / "supabase-ca.crt"
).read_text(encoding="utf-8")


def write_probe_cas(backend_dir: Path) -> Path:
    """Lay out the TLS-probe CAs as in the repository: the real Supabase CA as the configured root
    CA, and the unrelated public test CA (private key discarded) at certs/unrelated-test-ca.pem."""
    write_cert(backend_dir, REPO_SUPABASE_CA_PEM)
    wrong = backend_dir / "certs" / "unrelated-test-ca.pem"
    wrong.parent.mkdir(parents=True, exist_ok=True)
    wrong.write_text(SYNTHETIC_CA_PEM, encoding="utf-8")
    return wrong


# Shapes that must never appear in inspection output (review finding L-6). Matched values are only
# ever counted, never printed.
SENSITIVE_OUTPUT_PATTERNS = {
    "IPv4 address": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "IPv6 address": re.compile(
        r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}(?![0-9A-Za-z:])"
        r"|(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{1,4}:){1,7}:(?:[0-9A-Fa-f]{1,4})?(?![0-9A-Za-z:])"
    ),
    "pooler username": re.compile(r"\b(?:postgres|nexoro_app)\.[a-z0-9]{20}\b"),
    "pooler host": re.compile(r"[a-z0-9-]+\.pooler\.supabase\.com"),
    "project URL": re.compile(r"\b[a-z0-9]{20}\.supabase\.co\b"),
}


def count_sensitive_patterns(text: str) -> int:
    """Number of sensitive-shaped matches in ``text`` (values are never returned)."""
    return sum(len(pattern.findall(text)) for pattern in SENSITIVE_OUTPUT_PATTERNS.values())
