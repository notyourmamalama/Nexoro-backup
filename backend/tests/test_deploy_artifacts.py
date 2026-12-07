"""The hosted-deployment files (S8-T04) hold no secret and only name variables the code reads.

Offline only: nothing here builds an image or contacts Render. The image build is unproven."""

import re
from pathlib import Path

from app.core.config import Settings
from app.db.settings import DATABASE_SETTING_KEYS

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
BLUEPRINT = (ROOT / "render.yaml").read_text(encoding="utf-8")
DOCKERFILE = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
DOCKERIGNORE = (BACKEND / ".dockerignore").read_text(encoding="utf-8")
LITERAL_OK = {"ENVIRONMENT", "LOG_LEVEL", "DATABASE_SSL_ROOT_CERT"}  # not secrets
ALIASES = DATABASE_SETTING_KEYS | {(f.alias or n).upper() for n, f in Settings.model_fields.items()}


def variables() -> dict[str, str | None]:
    """key -> literal value, or None for `sync: false` (the owner types it into Render)."""
    found: dict[str, str | None] = {}
    for key, rest in re.findall(r"- key: (\w+)\n((?:\s+(?:value|sync):.*\n?)?)", BLUEPRINT):
        value = re.search(r"value: (\S+)", rest)
        assert value or "sync: false" in rest, f"{key} has neither a value nor sync: false"
        found[key] = value.group(1) if value else None
    return found


def test_only_known_non_secret_variables_carry_a_value() -> None:
    assert {k for k, v in variables().items() if v is not None} <= LITERAL_OK


def test_every_variable_is_one_the_code_reads() -> None:
    source = "\n".join(p.read_text(encoding="utf-8") for p in (BACKEND / "app").rglob("*.py"))
    unknown = [k for k in variables() if k not in ALIASES and f'"{k}"' not in source]
    assert not unknown, unknown


def test_the_blueprint_targets_staging_and_a_certificate_that_ships() -> None:
    env = variables()
    assert env["ENVIRONMENT"] == "staging"
    assert (BACKEND / "certs" / Path(env["DATABASE_SSL_ROOT_CERT"] or "").name).is_file()
    assert "/app/certs/" in (env["DATABASE_SSL_ROOT_CERT"] or "")


def test_the_api_and_the_worker_run_the_right_commands() -> None:
    assert "app.production_app:create_production_app --factory" in DOCKERFILE
    assert re.search(r"dockerCommand: python -m app\.worker", BLUEPRINT)
    assert "healthCheckPath: /health" in BLUEPRINT  # liveness only; /ready is for the smoke tool


def test_the_image_runs_unprivileged_and_never_copies_environment_files() -> None:
    assert re.search(r"^USER nexoro$", DOCKERFILE, re.M)
    assert "--frozen" in DOCKERFILE
    assert not re.search(r"^(COPY|ADD) .*\.env", DOCKERFILE, re.M)
    assert re.search(r"^\.env\.\*$", DOCKERIGNORE, re.M) and re.search(
        r"^\.env$", DOCKERIGNORE, re.M
    )
