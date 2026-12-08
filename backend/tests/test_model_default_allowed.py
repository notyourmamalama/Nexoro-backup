"""``NEXORO_MODEL_DEFAULT_ALLOWED`` (S8-T07): a tenant with no entry gets the platform default.

An explicit entry (even an empty one) always wins; with no default, no entry means no model."""

import json
from uuid import uuid4

import pytest

from app.llm.config import (
    SUPPORTED_PROVIDERS,
    ModelConfigError,
    build_gateway,
    load_model_settings,
)


@pytest.fixture(autouse=True)
def scripted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(SUPPORTED_PROVIDERS, "scripted", lambda key: None)


ROUTES = json.dumps(
    {
        a: [{"provider": "scripted", "model": f"m-{a}", "tier": a}]
        for a in ("nano", "worker", "boss")
    }
)


def env(**extra: str) -> dict[str, str]:
    return {
        "NEXORO_MODEL_ROUTES": ROUTES,
        "NEXORO_PROVIDER_KEY_VARIABLES": json.dumps({"scripted": "K"}),
        "K": "x",
        **extra,
    }


def allowance(environ: dict[str, str], tenant: object):
    settings = load_model_settings(environ)
    assert settings is not None
    return build_gateway(settings, environ)._allowed(tenant)  # type: ignore[arg-type]


def test_an_unlisted_tenant_gets_the_default_and_a_listed_one_keeps_its_own() -> None:
    listed, empty, new = uuid4(), uuid4(), uuid4()
    environ = env(
        NEXORO_MODEL_DEFAULT_ALLOWED='["nano","worker"]',
        NEXORO_MODEL_ALLOWED=json.dumps({str(listed): ["boss"], str(empty): []}),
    )
    assert set(allowance(environ, new)) == {"nano", "worker"}
    assert set(allowance(environ, listed)) == {"boss"}
    assert not allowance(
        environ, empty
    )  # an explicit empty entry denies: the default does not apply


def test_with_no_default_an_unlisted_tenant_still_gets_no_model() -> None:
    assert allowance(env(), uuid4()) is None
    assert allowance(env(NEXORO_MODEL_DEFAULT_ALLOWED="[]"), uuid4()) is None


@pytest.mark.parametrize("bad", ['["ghost"]', '{"nano": 1}', '"nano"', "nope"])
def test_a_bad_default_is_refused_naming_the_variable_only(bad: str) -> None:
    with pytest.raises(ModelConfigError, match="NEXORO_MODEL_DEFAULT_ALLOWED") as refused:
        load_model_settings(env(NEXORO_MODEL_DEFAULT_ALLOWED=bad))
    assert "ghost" not in str(refused.value)  # a value is never echoed
