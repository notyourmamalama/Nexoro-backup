"""Synthetic configuration for unit tests. No real project refs, passwords, keys or certificates.

Every secret here is fake but distinctive, so tests can assert it never appears in any output.
"""

from pathlib import Path

TEST_REF = "testrefaaaaaaaaaaaaa"
DEV_REF = "devrefbbbbbbbbbbbbbb"
POOLER_HOST = "aws-9-synthetic-region.pooler.supabase.com"  # fake; matches the pooler pattern

# Synthetic secrets (contain characters that need percent-encoding in a URL).
TEST_DB_PASSWORD = "Synth@Test#Pw/12345"
DEV_DB_PASSWORD = "Synth@Dev#Pw/67890"
TEST_APP_PASSWORD = "synthetic-app-password-test-0000000000000"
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
    CA, and the synthetic test CA (unrelated; private key discarded) as the wrong-CA fixture."""
    write_cert(backend_dir, REPO_SUPABASE_CA_PEM)
    wrong = backend_dir / "tests" / "fixtures" / "synthetic-ca.pem"
    wrong.parent.mkdir(parents=True, exist_ok=True)
    wrong.write_text(SYNTHETIC_CA_PEM, encoding="utf-8")
    return wrong
