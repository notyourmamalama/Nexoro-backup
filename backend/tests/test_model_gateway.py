# ruff: noqa: E501
"""The central model gateway (offline): per-tenant allow policy, routing and fallback, key handling."""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.execution.runner import TaskRunner
from app.llm.contracts import ModelError, ModelProvider, ModelRequest, Turn
from app.llm.fake import ScriptedProvider
from app.llm.gateway import EnvKeyStore, ModelGateway, Route
from tests.test_connectors import OWNER
from tests.test_model_runtime import MODEL, Harness, answer, model_step

TENANT = uuid4()


def request(
    alias: str = "nano", tenant: Any = TENANT, max_tokens: int = 500, tier: Any = "boss"
) -> ModelRequest:
    return ModelRequest(
        model=alias, system="s", turns=(Turn(role="user", text="hi"),), max_tokens=max_tokens, tenant_id=tenant, max_tier=tier
    )  # fmt: skip


def build(
    routes: dict[str, list[Route]],
    providers: dict[str, ScriptedProvider],
    env: dict[str, str] | None = None,
    allowed: Any = None,
) -> tuple[ModelGateway, dict[str, list[str]]]:
    made: dict[str, list[str]] = {"keys": []}

    def factory(name: str) -> Any:
        def make(key: SecretStr) -> ModelProvider:
            made["keys"].append(key.get_secret_value())
            return providers[name]

        return make

    keys = EnvKeyStore(
        {p: f"{p.upper()}_KEY" for p in providers},
        env if env is not None else {f"{p.upper()}_KEY": f"k-{p}" for p in providers},
    )
    gateway = ModelGateway(
        routes,
        keys,
        {p: factory(p) for p in providers},
        allowed or (lambda t: {"nano", "worker"} if t == TENANT else None),
    )
    return gateway, made


def test_a_tenant_gets_only_the_aliases_it_is_allowed_and_every_refusal_looks_the_same() -> None:
    gateway, _ = build(
        {"nano": [Route("a", "real-nano", "nano")], "boss": [Route("a", "real-boss", "boss")]},
        {"a": ScriptedProvider(answer())},
    )
    for denied in (
        request("boss"),
        request("nano", tenant=uuid4()),
        request("nano", tenant=None),
        request("nope"),
    ):
        with pytest.raises(ModelError) as raised:
            gateway.complete(denied)
        assert raised.value.code == "model_not_allowed" and not raised.value.retryable


def test_the_alias_is_rewritten_to_the_real_model_capped_and_the_serving_provider_is_named() -> (
    None
):
    a = ScriptedProvider(answer())
    gateway, _ = build({"nano": [Route("a", "real-nano", "nano", max_output_tokens=100)]}, {"a": a})
    out = gateway.complete(request(max_tokens=500))
    assert (a.requests[0].model, a.requests[0].max_tokens, out.provider) == ("real-nano", 100, "a")
    assert gateway.tier_of("nano") == "nano" and gateway.tier_of("x") is None


def test_an_outage_or_a_missing_key_falls_through_to_the_next_route_but_a_rejection_does_not() -> (
    None
):
    down, up = (
        ScriptedProvider(ModelError("provider_unavailable", True)),
        ScriptedProvider(answer("from b")),
    )
    routes = {"nano": [Route("a", "m-a", "nano"), Route("b", "m-b", "nano")]}
    gateway, _ = build(routes, {"a": down, "b": up})
    assert gateway.complete(request()).provider == "b"
    nokey, _ = build(
        routes, {"a": ScriptedProvider(), "b": ScriptedProvider(answer())}, env={"B_KEY": "k"}
    )
    assert nokey.complete(request()).provider == "b"  # a has no key: skipped, never called
    auth, _ = build(
        routes,
        {"a": ScriptedProvider(ModelError("provider_auth")), "b": ScriptedProvider(answer())},
    )
    with pytest.raises(ModelError) as raised:
        auth.complete(request())
    assert raised.value.code == "provider_auth"


def test_when_every_route_fails_the_last_retryable_error_or_not_configured_is_raised() -> None:
    gateway, _ = build(
        {"nano": [Route("a", "m", "nano")]},
        {"a": ScriptedProvider(ModelError("rate_limited", True))},
    )
    with pytest.raises(ModelError) as raised:
        gateway.complete(request())
    assert (raised.value.code, raised.value.retryable) == ("rate_limited", True)
    bare, _ = build({"nano": [Route("a", "m", "nano")]}, {"a": ScriptedProvider(answer())}, env={})
    with pytest.raises(ModelError) as none:
        bare.complete(request())
    assert none.value.code == "provider_not_configured"


def test_a_rotated_key_is_used_on_the_next_call_and_no_key_appears_in_any_repr() -> None:
    env = {"A_KEY": "first-key"}
    gateway, made = build(
        {"nano": [Route("a", "m", "nano")]},
        {"a": ScriptedProvider(answer(), answer(), answer())},
        env=env,
    )
    gateway.complete(request())
    gateway.complete(request())
    env["A_KEY"] = "second-key"
    gateway.complete(request())
    assert made["keys"] == ["first-key", "second-key"]  # built once per distinct key
    shown = repr(gateway) + repr(EnvKeyStore({"a": "A_KEY"}, env))
    assert "first-key" not in shown and "second-key" not in shown


def test_the_runner_reaches_models_only_through_the_gateway_and_usage_names_the_real_provider() -> (
    None
):
    inner = ScriptedProvider(answer("hi", 4, 2))
    gateway, _ = build(
        {MODEL: [Route("anthropic", "claude-real", "worker")]},
        {"anthropic": inner},
        allowed=lambda t: {MODEL},
    )
    h = Harness(None)
    h.runner = TaskRunner(h.rig.tasks, h.rig.executor, h.rig.sandbox, usage=h.usage, model=gateway)
    task = h.rig.task([model_step()])
    assert h.runner.run_once(OWNER, "w1").outcome == "completed"
    assert inner.requests[0].model == "claude-real" and inner.requests[0].tenant_id is not None
    providers = {r.provider for r in h.repo._records if r.category.value.startswith("model_")}
    assert (
        providers == {"anthropic"} and h.rig.tasks.get(OWNER, task.id).status.value == "completed"
    )


def test_a_tenant_not_allowed_the_alias_fails_the_task_with_a_fixed_non_retryable_code() -> None:
    gateway, _ = build(
        {MODEL: [Route("a", "m", "worker")]},
        {"a": ScriptedProvider(answer())},
        allowed=lambda t: None,
    )
    h = Harness(None)
    h.runner = TaskRunner(h.rig.tasks, h.rig.executor, h.rig.sandbox, usage=h.usage, model=gateway)
    h.rig.task([model_step()])
    report = h.runner.run_once(OWNER, "w1")
    assert (report.outcome, report.error_code) == (
        "failed",
        "model_not_allowed",
    ) and h.tokens() == []
