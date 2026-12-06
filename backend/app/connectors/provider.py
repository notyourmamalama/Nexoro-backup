"""The common provider interface and the registry. Provider-specific code (``app.connectors.gmail``)
implements ``Provider``; nothing outside it knows a provider's URLs, scopes or wire formats."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from app.connectors.models import ConnectorSpec, ToolDefinition


class ProviderError(Exception):
    """A provider call failed. Carries only a fixed ``code``: never a response body, a token or
    a message from the provider, so nothing sensitive can reach a log or an API response."""

    def __init__(self, code: str, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        # a fixed word for HOW a call failed before any answer (``timeout``, ``dns``, ...): set only
        # by the HTTP transport, never derived from provider text, and never part of the message
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: datetime | None
    scopes: tuple[str, ...]


class Provider(Protocol):
    @property
    def spec(self) -> ConnectorSpec: ...

    @property
    def tools(self) -> tuple[ToolDefinition, ...]: ...

    @property
    def configured(self) -> bool: ...

    def authorization_url(
        self, *, state: str, code_challenge: str, scopes: Sequence[str]
    ) -> str: ...

    def exchange_code(self, code: str, code_verifier: str) -> TokenSet: ...

    def refresh(self, refresh_token: str) -> TokenSet: ...

    def revoke(self, token: str) -> None: ...

    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]: ...


#: ``ProviderError`` codes of a token refresh that mean "refused", not an outage or a rate limit.
REFRESH_REFUSALS = frozenset({"bad_request", "unauthorized", "forbidden"})


@runtime_checkable
class IdentityProvider(Protocol):
    """An OAuth provider that can say which account a token belongs to."""

    def account_identity(self, access_token: str) -> str:
        """The provider's own answer for this token; ``ProviderError`` if it will not say."""
        ...


@runtime_checkable
class ApiKeyProvider(Protocol):
    """Extra surface of a provider whose connections are API keys, not OAuth grants."""

    def validate_key(self, api_key: str) -> None:
        """Raises ``ProviderError`` unless the key works at the provider."""
        ...

    def register_webhook(self, api_key: str, url: str) -> str:
        """Subscribe ``url`` to inbound events; returns the signing secret."""
        ...


@runtime_checkable
class EnvironmentProvider(Protocol):
    """A provider whose tools act inside the task's sandbox environment, not at a remote service. It
    holds no credential: the executor hands it the live context (and so the environment)."""

    def execute_in_environment(
        self, context: Any, tool_id: str, args: dict[str, Any]
    ) -> dict[str, Any]: ...


class ToolRegistry:
    """The connectors and tools this deployment knows. Built once from provider objects; ids are
    unique and every tool names a registered connector and only scopes that connector offers."""

    def __init__(self, providers: Sequence[Provider]) -> None:
        self._providers: dict[str, Provider] = {}
        self._tools: dict[str, ToolDefinition] = {}
        for provider in providers:
            if provider.spec.id in self._providers:
                raise ValueError(f"duplicate connector {provider.spec.id}")
            self._providers[provider.spec.id] = provider
            for tool in provider.tools:
                if tool.id in self._tools or tool.connector_id != provider.spec.id:
                    raise ValueError(f"invalid or duplicate tool {tool.id}")
                if not set(tool.required_scopes) <= set(provider.spec.scopes):
                    raise ValueError(f"tool {tool.id} needs a scope its connector does not offer")
                self._tools[tool.id] = tool

    def providers(self) -> list[Provider]:
        return sorted(self._providers.values(), key=lambda p: p.spec.id)

    def provider(self, connector_id: str) -> Provider | None:
        return self._providers.get(connector_id)

    def tools(self, connector_id: str | None = None) -> list[ToolDefinition]:
        found = [t for t in self._tools.values() if connector_id in (None, t.connector_id)]
        return sorted(found, key=lambda t: t.id)

    def tool(self, tool_id: str) -> ToolDefinition | None:
        return self._tools.get(tool_id)
