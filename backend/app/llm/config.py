"""Model gateway and escalation configuration from an environment MAPPING (never a file, never
``os.environ`` by itself: the process entrypoint passes the mapping in).

Nothing is hardcoded: which providers, models, tenants and tiers exist is entirely configuration.
Only the list of provider ADAPTERS this code can speak (``SUPPORTED_PROVIDERS``) is code.

- ``NEXORO_MODEL_ROUTES``: JSON ``{"<alias>": [{"provider", "model", "tier"}, ...]}``
- ``NEXORO_MODEL_ALLOWED``: JSON ``{"<tenant-uuid>": ["<alias>"]}``. An explicit entry (even an
  empty list) always wins. A tenant with no entry gets the default below, or no model.
- ``NEXORO_MODEL_DEFAULT_ALLOWED`` (optional): JSON ``["<alias>"]``, the aliases a tenant WITHOUT
  an entry may use (S8-T07: a new client needs no restart). Only the worker calls models and it
  serves enrolled clients only; token limits and the platform limit still apply.
- ``NEXORO_PROVIDER_KEY_VARIABLES``: JSON ``{"<provider>": "<ENV_VAR_NAME>"}``: names the variable
  that holds the key; the key itself is read from the environment at call time (``EnvKeyStore``), so
  it is never in this configuration, a route, a log line or a health response.
- ``NEXORO_ESCALATION`` (optional): JSON, see ``EscalationConfig``.

Every error names the variable and the problem class, never a value."""

import json
import os
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from app.core.security.contracts import TenantPrincipal
from app.execution.escalation import EscalationPolicy
from app.llm.anthropic import AnthropicProvider
from app.llm.contracts import ModelProvider, Tier
from app.llm.gateway import EnvKeyStore, KeyStore, ModelGateway, Route
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from app.usage.models import PriceBook

ROUTES_VARIABLE = "NEXORO_MODEL_ROUTES"
ALLOWED_VARIABLE = "NEXORO_MODEL_ALLOWED"
DEFAULT_ALLOWED_VARIABLE = "NEXORO_MODEL_DEFAULT_ALLOWED"
KEY_VARIABLES_VARIABLE = "NEXORO_PROVIDER_KEY_VARIABLES"
ESCALATION_VARIABLE = "NEXORO_ESCALATION"
TIER_ALIASES_VARIABLE = "NEXORO_TIER_ALIASES"
TOKEN_BUDGET_VARIABLE = "NEXORO_TOKEN_BUDGET"  # noqa: S105 - a variable name; model tokens one execution chain may spend
PLATFORM_LIMIT_VARIABLE = "NEXORO_PLATFORM_TOKEN_LIMIT"  # noqa: S105 - a variable name
PRICE_BOOK_VARIABLE = "NEXORO_PRICE_BOOK"  # JSON PriceBook: the only source of cost estimates

# The adapters this code can build. Adding a vendor is adding a line here, not touching callers.
SUPPORTED_PROVIDERS: dict[str, Callable[[SecretStr], ModelProvider]] = {
    "anthropic": lambda key: AnthropicProvider(key),
    "nvidia": lambda key: OpenAICompatibleProvider(  # NVIDIA NIM, OpenAI-compatible
        key, options=request_options(os.environ)
    ),
}


class ModelConfigError(ValueError):
    """Invalid model configuration. The message names a variable, never a value."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class RouteConfig(_Strict):
    provider: str
    model: str
    tier: Tier
    max_output_tokens: int = 4096


class EscalationConfig(_Strict):
    # tenant uuid -> {"worker": agent uuid, "boss": agent uuid}: which agent serves a tier
    targets: dict[str, dict[Tier, str]]
    tier_aliases: dict[Tier, str]
    escalating_tiers: list[Tier] = ["nano"]
    max_depth: int = 2
    max_child_attempts: int = 2
    token_budget: int = 50_000
    child_max_turns: int = 4
    child_max_tokens: int = 1024
    failure_codes: list[str] = ["rate_limited", "provider_unavailable"]
    failure_after_attempts: int = 2


def _json(environ: Mapping[str, str], name: str) -> Any | None:
    raw = environ.get(name, "")
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise ModelConfigError(f"{name} is not valid JSON") from None


def _parse[T: BaseModel](model: type[T], value: Any, name: str) -> T:
    try:
        return model.model_validate(value)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['type']}" for e in error.errors())
        raise ModelConfigError(f"{name} is invalid ({problems})") from None


def _uuid(text: str, name: str) -> UUID:
    try:
        return UUID(text)
    except ValueError:
        raise ModelConfigError(f"{name} has a malformed id") from None


class ModelSettings:
    """Parsed, validated configuration. Holds no key: only variable NAMES."""

    def __init__(
        self,
        routes: dict[str, tuple[Route, ...]],
        allowed: dict[UUID, frozenset[str]],
        key_variables: dict[str, str],
        escalation: EscalationConfig | None,
        tier_aliases: dict[str, str] | None = None,
        token_budget: int | None = None,
        price_book: PriceBook | None = None,
        platform_token_limit: int | None = None,
        default_allowed: frozenset[str] = frozenset(),
    ) -> None:
        self.routes = routes
        self.allowed = allowed
        self.default_allowed = default_allowed  # for a tenant with no entry in ``allowed``
        self.key_variables = key_variables
        self.escalation = escalation
        # tier -> gateway alias a conversation turn asks for (empty: turns create no task)
        self.tier_aliases = tier_aliases or {}
        self.token_budget = token_budget
        self.price_book = price_book
        self.platform_token_limit = platform_token_limit  # all tenants together, lifetime

    def providers(self) -> set[str]:
        return {route.provider for chain in self.routes.values() for route in chain}


def load_model_settings(environ: Mapping[str, str]) -> ModelSettings | None:
    """None when no routes are configured (the worker then runs scripted steps only)."""
    raw_routes = _json(environ, ROUTES_VARIABLE)
    if raw_routes is None:
        return None
    if not isinstance(raw_routes, dict) or not raw_routes:
        raise ModelConfigError(f"{ROUTES_VARIABLE} must be a non-empty object")
    routes: dict[str, tuple[Route, ...]] = {}
    for alias, chain in raw_routes.items():
        if not isinstance(chain, list) or not chain:
            raise ModelConfigError(f"{ROUTES_VARIABLE} alias needs a non-empty route list")
        parsed = [_parse(RouteConfig, item, ROUTES_VARIABLE) for item in chain]
        for item in parsed:
            if item.provider not in SUPPORTED_PROVIDERS:
                raise ModelConfigError(f"{ROUTES_VARIABLE} names an unsupported provider")
        routes[str(alias)] = tuple(
            Route(r.provider, r.model, r.tier, r.max_output_tokens) for r in parsed
        )
    allowed_raw = _json(environ, ALLOWED_VARIABLE) or {}
    if not isinstance(allowed_raw, dict):
        raise ModelConfigError(f"{ALLOWED_VARIABLE} must be an object")
    allowed: dict[UUID, frozenset[str]] = {}
    for tenant, aliases in allowed_raw.items():
        if not isinstance(aliases, list) or not set(aliases) <= routes.keys():
            raise ModelConfigError(f"{ALLOWED_VARIABLE} names an alias that has no route")
        allowed[_uuid(str(tenant), ALLOWED_VARIABLE)] = frozenset(map(str, aliases))
    default_raw = _json(environ, DEFAULT_ALLOWED_VARIABLE) or []
    if not isinstance(default_raw, list) or not set(default_raw) <= routes.keys():
        raise ModelConfigError(f"{DEFAULT_ALLOWED_VARIABLE} must list aliases that have a route")
    key_variables = _json(environ, KEY_VARIABLES_VARIABLE) or {}
    if not isinstance(key_variables, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and v for k, v in key_variables.items()
    ):
        raise ModelConfigError(
            f"{KEY_VARIABLES_VARIABLE} must map provider names to variable names"
        )
    settings_providers = {r.provider for chain in routes.values() for r in chain}
    if not settings_providers <= key_variables.keys():
        raise ModelConfigError(f"{KEY_VARIABLES_VARIABLE} has no variable for a routed provider")
    escalation_raw = _json(environ, ESCALATION_VARIABLE)
    escalation = (
        _parse(EscalationConfig, escalation_raw, ESCALATION_VARIABLE) if escalation_raw else None
    )
    if escalation is not None:
        _check_escalation(escalation, routes)
    aliases = _json(environ, TIER_ALIASES_VARIABLE)
    if aliases is None and escalation is not None:
        aliases = dict(escalation.tier_aliases)
    return ModelSettings(
        routes,
        allowed,
        dict(key_variables),
        escalation,
        _check_tier_aliases(aliases or {}, routes),
        _token_budget(environ),
        _price_book(environ),
        _token_budget(environ, PLATFORM_LIMIT_VARIABLE),
        frozenset(map(str, default_raw)),
    )


def _token_budget(environ: Mapping[str, str], name: str = TOKEN_BUDGET_VARIABLE) -> int | None:
    raw = environ.get(name, "").strip()
    if not raw:
        return None
    if not raw.isdigit() or not 1 <= int(raw) <= 10**12:
        raise ModelConfigError(f"{name} must be a whole number of tokens")
    return int(raw)


def _price_book(environ: Mapping[str, str]) -> PriceBook | None:
    value = _json(environ, PRICE_BOOK_VARIABLE)
    return None if value is None else _parse(PriceBook, value, PRICE_BOOK_VARIABLE)


def _check_tier_aliases(value: object, routes: dict[str, tuple[Route, ...]]) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(a, str) for a in value.values()):
        raise ModelConfigError(f"{TIER_ALIASES_VARIABLE} must map tiers to aliases")
    for tier, alias in value.items():
        chain = routes.get(alias)
        if tier not in ("nano", "worker", "boss") or chain is None:
            raise ModelConfigError(f"{TIER_ALIASES_VARIABLE} names an unknown tier or alias")
        if any(r.tier != tier for r in chain):
            raise ModelConfigError(f"{TIER_ALIASES_VARIABLE} alias does not match its tier")
    return dict(value)


def _check_escalation(config: EscalationConfig, routes: dict[str, tuple[Route, ...]]) -> None:
    for tier, alias in config.tier_aliases.items():
        chain = routes.get(alias)
        if chain is None or any(r.tier != tier for r in chain):
            raise ModelConfigError(f"{ESCALATION_VARIABLE} tier alias does not match its routes")
    for tenant, per_tier in config.targets.items():
        _uuid(tenant, ESCALATION_VARIABLE)
        for agent in per_tier.values():
            _uuid(agent, ESCALATION_VARIABLE)
        if not set(per_tier) <= config.tier_aliases.keys():
            raise ModelConfigError(f"{ESCALATION_VARIABLE} target tier has no alias")


def build_gateway(
    settings: ModelSettings, environ: Mapping[str, str], keys: KeyStore | None = None
) -> ModelGateway:
    store = keys or EnvKeyStore(settings.key_variables, environ)
    allowed, default = settings.allowed, settings.default_allowed
    return ModelGateway(
        settings.routes,
        store,
        SUPPORTED_PROVIDERS,
        # default deny: no entry means the platform default, which is empty unless set
        lambda tenant: allowed.get(tenant, default or None),
    )


def build_escalation(config: EscalationConfig) -> EscalationPolicy:
    targets = {
        UUID(t): {tier: UUID(a) for tier, a in per.items()} for t, per in config.targets.items()
    }

    def resolve(principal: TenantPrincipal, tier: Tier) -> UUID | None:
        return targets.get(principal.tenant.tenant_id, {}).get(tier)

    return EscalationPolicy(
        resolve,
        config.tier_aliases,
        escalating_tiers=frozenset(config.escalating_tiers),
        max_depth=config.max_depth,
        max_child_attempts=config.max_child_attempts,
        token_budget=config.token_budget,
        child_max_turns=config.child_max_turns,
        child_max_tokens=config.child_max_tokens,
        failure_codes=frozenset(config.failure_codes),
        failure_after_attempts=config.failure_after_attempts,
    )


def missing_keys(settings: ModelSettings, environ: Mapping[str, str]) -> list[str]:
    """Providers whose key variable is empty in ``environ`` (names only, for readiness)."""
    store = EnvKeyStore(settings.key_variables, environ)
    return sorted(p for p in settings.providers() if store.key(p) is None)
