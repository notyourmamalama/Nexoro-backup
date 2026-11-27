"""The central model gateway: the ONE ``ModelProvider`` the runtime talks to.

Callers name an alias ("nano", "worker", ...), never a vendor, a model id or a key. The gateway:

- refuses any tenant that is not explicitly allowed that alias (default deny; an unknown tenant, a
  missing tenant id and an unknown alias all end the same way, so aliases cannot be probed);
- maps the alias to an ordered list of routes (provider, real model id, tier, output cap) and tries
  the next route only when the failure may pass by itself (outage, rate limit) or the provider has
  no key; a rejected or unauthorised call is never retried elsewhere, so misconfiguration is not
  hidden;
- resolves provider keys at call time from a ``KeyStore``, so a rotated key is used on the next
  call and no key lives in a route, a request, a response, a log or a ``repr``.

Keys here are PLATFORM keys supplied through the process environment. Per-tenant keys stored in the
database need an encryption and approval decision and are deliberately not built."""

import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr

from app.llm.contracts import (
    MAX_OUTPUT_TOKENS,
    TIER_RANK,
    ModelError,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    Tier,
)


@dataclass(frozen=True)
class Route:
    provider: str  # a key of the gateway's factories and of the key store
    model: str  # the vendor's real model id
    tier: Tier
    max_output_tokens: int = MAX_OUTPUT_TOKENS


class KeyStore(Protocol):
    def key(self, provider: str) -> SecretStr | None: ...


class EnvKeyStore:
    """Provider -> environment variable NAME. Values are read at call time and never stored here."""

    def __init__(
        self, variables: Mapping[str, str], environ: Mapping[str, str] | None = None
    ) -> None:
        self._variables = dict(variables)
        self._environ = os.environ if environ is None else environ

    def key(self, provider: str) -> SecretStr | None:
        name = self._variables.get(provider)
        value = self._environ.get(name, "") if name else ""
        return SecretStr(value) if value else None

    def __repr__(self) -> str:
        return f"<EnvKeyStore providers={sorted(self._variables)}>"


class ModelGateway:
    name = "gateway"

    def __init__(
        self,
        routes: Mapping[str, Sequence[Route]],
        keys: KeyStore,
        factories: Mapping[str, Callable[[SecretStr], ModelProvider]],
        allowed: Callable[[UUID], Collection[str] | None],
    ) -> None:
        self._routes = {alias: tuple(chain) for alias, chain in routes.items()}
        self._keys = keys
        self._factories = dict(factories)
        self._allowed = allowed
        self._built: dict[str, tuple[str, ModelProvider]] = {}  # provider -> (key used, instance)

    def __repr__(self) -> str:
        return f"<ModelGateway aliases={sorted(self._routes)}>"

    def tier_of(self, alias: str) -> Tier | None:
        """The tier of the alias's first route (what a caller escalates between)."""
        chain = self._routes.get(alias)
        return chain[0].tier if chain else None

    def _provider(self, name: str) -> ModelProvider | None:
        factory, key = self._factories.get(name), self._keys.key(name)
        if factory is None or key is None:
            return None
        secret = key.get_secret_value()
        cached = self._built.get(name)
        if cached is None or cached[0] != secret:  # a rotated key is picked up on the next call
            cached = (secret, factory(key))
            self._built[name] = cached
        return cached[1]

    def complete(self, request: ModelRequest) -> ModelResponse:
        allowed = self._allowed(request.tenant_id) if request.tenant_id is not None else None
        chain = self._routes.get(request.model)
        if not allowed or request.model not in allowed or not chain:
            raise ModelError("model_not_allowed")
        if request.max_tier is None:  # every request states its ceiling: no ceiling, no model
            raise ModelError("model_not_allowed")
        ceiling = TIER_RANK[request.max_tier]
        chain = tuple(route for route in chain if TIER_RANK[route.tier] <= ceiling)
        if not chain:  # a weaker agent never reaches a stronger tier, directly or by fallback
            raise ModelError("model_tier_not_allowed")
        failure = ModelError("provider_not_configured")
        for route in chain:
            provider = self._provider(route.provider)
            if provider is None:
                continue
            routed = request.model_copy(
                update={
                    "model": route.model,
                    "max_tokens": min(request.max_tokens, route.max_output_tokens),
                }
            )
            try:
                response = provider.complete(routed)
            except ModelError as failed:
                if not failed.retryable:
                    raise
                failure = failed
                continue
            return response.model_copy(update={"provider": route.provider})
        raise failure
