# ruff: noqa: E501, S101, S105
"""The development stack configures credential encryption (offline: no database, no network, no provider).

Without a credential key the API cannot seal a connected API key, so every API-key connection answered 503
(``connector_not_configured``). The key is a fixed development-only constant of ``tools/dev_stack.py``."""

import argparse
import base64
from pathlib import Path
from uuid import uuid4

import pytest

from app.connectors import crypto
from app.execution.runtime import build_connector_catalog
from tools import dev_stack

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent


def _env() -> dict[str, str]:
    return dev_stack.runtime_env(
        argparse.Namespace(model="scripted"), "ref", "https://x.test", "storage-dir"
    )


def test_the_dev_runtime_environment_configures_a_working_credential_cipher() -> None:
    env = _env()
    assert env["NEXORO_CREDENTIAL_KEY_ID"] and env["NEXORO_CREDENTIAL_KEY"]
    raw = base64.urlsafe_b64decode(
        env["NEXORO_CREDENTIAL_KEY"] + "=" * (-len(env["NEXORO_CREDENTIAL_KEY"]) % 4)
    )
    assert len(raw) == crypto.KEY_BYTES
    cipher = crypto.load_cipher(env)
    assert cipher is not None
    tenant = uuid4()
    sealed = cipher.seal(
        b"a-connected-api-key", purpose="connection", tenant_id=tenant, record_id="c1"
    )
    assert (
        cipher.open(sealed, purpose="connection", tenant_id=tenant, record_id="c1")
        == b"a-connected-api-key"
    )
    with pytest.raises(crypto.CredentialError):  # bound to its tenant
        cipher.open(sealed, purpose="connection", tenant_id=uuid4(), record_id="c1")


def test_the_connector_catalog_built_from_it_has_a_cipher_and_the_key_is_stable_across_restarts() -> (
    None
):
    cipher, registry = build_connector_catalog(_env())
    assert cipher is not None and registry.provider("agentidentity") is not None
    assert (
        _env()["NEXORO_CREDENTIAL_KEY"] == _env()["NEXORO_CREDENTIAL_KEY"]
    )  # sealed data survives a restart


def test_the_key_is_distinct_from_the_other_dev_keys_and_lives_only_in_the_dev_script() -> None:
    env = _env()
    assert env["NEXORO_CREDENTIAL_KEY"] not in (
        env["NEXORO_PRINCIPAL_KEY"],
        env["NEXORO_DISPATCHER_KEY"],
    )
    assert env["NEXORO_CREDENTIAL_KEY_ID"] not in (
        env["NEXORO_PRINCIPAL_KEY_ID"],
        env["NEXORO_DISPATCHER_KEY_ID"],
    )
    value = env["NEXORO_CREDENTIAL_KEY"]
    owners = {
        str(p.relative_to(ROOT))
        for base in (BACKEND / "app", ROOT / "frontend" / "src", BACKEND / "tools")
        for p in base.rglob("*")
        if p.is_file()
        and p.suffix in {".py", ".ts", ".tsx", ".js", ".json", ".env"}
        and value in p.read_text(errors="ignore")
    }
    assert (
        owners == set()
    )  # the encoded key text appears in no application, frontend or tool source
    assert not any(value in f.read_text(errors="ignore") for f in BACKEND.glob(".env*"))
