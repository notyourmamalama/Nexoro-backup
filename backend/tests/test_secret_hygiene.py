"""SEC-C1, automated (it was only checked by hand): real environment files are git-ignored and never
tracked, and no file the repository would commit holds a recognisable secret.

Reads no environment file, prints no matched value, and needs only ``git``: outside a work tree the
tests skip rather than pass."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Real files (never committed) and the placeholder files that must stay committable.
IGNORED = (".env", ".env.test", "backend/.env", "backend/.env.test", "backend/.env.dev")
COMMITTABLE = ("backend/.env.example", "frontend/.env.example", ".env.example")

# High-confidence secret shapes only: a private-key header and the key formats of the providers this
# project talks to. Deliberately no generic "long random string" rule: it would flag hashes and ids.
# Also: Google OAuth client secrets, Supabase secret keys and full JWTs (service-role keys).
SECRET = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"
    r"|nvapi-[A-Za-z0-9_\-]{20,}|sk-ant-[A-Za-z0-9_\-]{20,}|sk-[A-Za-z0-9]{32,}"
    r"|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_\-]{35}|ya29\.[0-9A-Za-z_\-]{20,}"
    r"|GOCSPX-[A-Za-z0-9_\-]{20,}|sb_secret_[A-Za-z0-9_\-]{20,}"
    r"|eyJ[A-Za-z0-9_\-]{15,}\.eyJ[A-Za-z0-9_\-]{15,}\.[A-Za-z0-9_\-]{20,}"
)
# A database URL that carries a password. The one synthetic password this repository uses on purpose
# is pinned by file AND prefix below, so a real password in the same file is still found.
DB_URL = re.compile(
    r"postgres(?:ql)?(?:\+[a-z0-9]+)?://[^\s:/@<>{}\[\]]+:"
    r"(?!\*|<|\[|\{|%s|password|PASSWORD|placeholder|xxx|\.\.\.)([^\s/@<>{}\[\]]{8,})@"
)
SYNTHETIC_DB_PASSWORD = ("backend/tests/test_db_url.py", "Synth%40Test")  # (file, password prefix)
# Files that are keys or credentials whatever they contain.
KEY_FILE = re.compile(
    r"\.(?:key|p12|pfx|jks)$|(?:^|/)(?:id_rsa|id_ed25519|credentials\.json|client_secret[^/]*\.json"
    r"|[^/]*service[-_]?account[^/]*\.json)$",
    re.IGNORECASE,
)
# Synthetic values that redaction tests use on purpose, pinned by file AND exact text so a real
# secret added to the same file is still found. Built from parts so this file does not hold them.
SYNTHETIC = {
    ("backend/tests/test_connection_lifecycle.py", "-----BEGIN " + "PRIVATE KEY-----"),
    ("backend/tests/test_orchestration.py", "nvapi-" + "TOPSECRET-0123456789abcdef"),
    ("backend/tests/slack_mock.py", "xoxb-" + "test-0000000000-mock-token"),
    ("backend/tests/test_slack.py", "xoxp-" + "a-persons-own-token"),
    ("backend/tests/test_slack.py", "xoxb-" + "fake-secret-and-message-7f3a"),
}
BINARY = (".png", ".jpg", ".ico", ".lock")  # .pem is scanned: a private key may be committed as one


def git(*args: str) -> subprocess.CompletedProcess[bytes]:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False)  # noqa: S603, S607
    if done.returncode not in (0, 1):
        pytest.skip("not inside a git work tree")
    return done


@pytest.mark.parametrize("path", IGNORED)
def test_real_environment_files_are_git_ignored(path: str) -> None:
    assert git("check-ignore", "-q", path).returncode == 0, path


@pytest.mark.parametrize("path", COMMITTABLE)
def test_the_placeholder_environment_files_are_not_ignored(path: str) -> None:
    assert git("check-ignore", "-q", path).returncode == 1, path


def test_no_real_environment_file_is_tracked() -> None:
    tracked = git("ls-files", "-z").stdout.decode().split("\0")
    env_files = {p for p in tracked if re.search(r"(^|/)\.env", p)}
    assert env_files <= set(COMMITTABLE), sorted(env_files - set(COMMITTABLE))


def test_no_committable_file_holds_a_recognisable_secret() -> None:
    names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout
    found: list[str] = []
    for name in names.decode().split("\0"):
        path = ROOT / name
        if not name or name.endswith(BINARY) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        found += [
            f"{name}: {match.group()[:6]}..."  # never the whole match
            for match in SECRET.finditer(text)
            if (name, match.group()) not in SYNTHETIC
        ]
        found += [
            f"{name}: database URL with a password"  # never the password itself
            for match in DB_URL.finditer(text)
            if not (
                name == SYNTHETIC_DB_PASSWORD[0]
                and match.group(1).startswith(SYNTHETIC_DB_PASSWORD[1])
            )
        ]
    assert not found, found


def test_no_committable_file_is_a_key_or_credential_file() -> None:
    names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout
    assert [n for n in names.decode().split("\0") if KEY_FILE.search(n)] == []


def test_the_scan_recognises_a_secret_and_the_synthetic_allowlist_is_still_needed() -> None:
    assert SECRET.search("key = nvapi-" + "A1b2C3d4E5f6G7h8I9j0K1l2")
    assert SECRET.search("-----BEGIN " + "RSA PRIVATE KEY-----")
    assert SECRET.search("harmless text, a sha256 " + "ab" * 32) is None
    assert SECRET.search("client_secret = GOCSPX-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3")
    assert SECRET.search("key sb_secret_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3")
    assert SECRET.search(
        "token eyJ"
        + "hbGciOiJIUzI1NiIsInR5cCI6"
        + ".eyJ"
        + "yb2xlIjoic2VydmljZV9yb2xlIiwiaXNzIjo"
        + ".c2lnbmF0dXJlLWJ5dGVzLWhlcmUtMTIzNDU2"
    )
    assert DB_URL.search("postgresql://admin:" + "Xk39sLq72mPz" + "@db.example.com/x")
    assert (
        DB_URL.search("postgresql://user:password@host/db") is None
    )  # a placeholder, not a secret
    assert DB_URL.search("postgresql://user:" + "{password}" + "@host/db") is None
    for name in (
        "server.key",
        "backend/certs/client.p12",
        "id_rsa",
        "x/credentials.json",
        "client_secret_1.json",
    ):
        assert KEY_FILE.search(name), name
    assert KEY_FILE.search("backend/certs/unrelated-test-ca.pem") is None  # a public certificate
    for name, text in SYNTHETIC:  # an allowlist entry that no longer matches must be removed
        assert text in (ROOT / name).read_text(encoding="utf-8"), name
