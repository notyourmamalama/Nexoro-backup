# ruff: noqa: E501 - prose docstrings
"""Egress policy: which hosts an environment may reach (Stage 3 M2, S2).

``effective = tenant_owner_hosts ∩ platform_hosts``. Both sides are server-controlled: the tenant
owner's list is a connection's ``allowed_domains`` metadata (only an owner can set it), the platform
list is deployment configuration. The model supplies neither.

Rules, all fail-closed:

- A host entry is an EXACT lowercase ASCII DNS name with at least two labels and an alphabetic TLD.
  No wildcard, no implicit subdomains (``example.com`` never covers ``www.example.com``: list both),
  no IP literal in any encoding, no port, path, userinfo or trailing dot, no internationalised name
  (use punycode), no single-label or reserved internal name. Exact matching removes suffix and
  subdomain confusion and the "overly broad entry" class altogether.
- Empty or missing configuration is DENY ALL. A malformed entry is an error, never skipped: the
  environment is not opened on a policy nobody can read unambiguously.
- Hosts that must never be reachable from an environment (model providers, the database host, the
  sandbox provider's own control plane) are refused even when someone lists them.
- Only HTTPS on port 443 exists in this policy.

This module defines the CONTRACT and checks what Nexoro can check. It is not a network boundary: a
URL check is an additional control. The real boundary is the provider's egress firewall and the
driver's request filter, which must be proven live (see SECURITY_PLAN §4.8). Nothing here claims that
traffic is actually blocked."""

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

HTTPS_PORT = 443
MAX_HOSTS = 20
MAX_URL = 2048
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_TLD = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")
# names that mean "inside somebody's network", whatever the public DNS says
RESERVED_TLDS = frozenset({"localhost", "local", "internal", "lan", "corp", "intranet", "arpa"})
# never reachable from an environment: model providers, the database host, the sandbox control plane
FORBIDDEN_SUFFIXES = (
    "anthropic.com",
    "openai.com",
    "nvidia.com",
    "supabase.co",
    "supabase.com",
    "e2b.dev",
    "e2b.app",
)


class EgressPolicyError(Exception):
    """The configuration cannot be read unambiguously. ``code`` is fixed; the entry is never echoed."""

    def __init__(self, code: str = "egress_policy_invalid") -> None:
        super().__init__(code)
        self.code = code


class UrlRejected(Exception):  # noqa: N818 - a security signal, not a plain error
    """A destination the policy refuses. ``code`` is fixed; the URL is never echoed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def normalize_domain(raw: object) -> str:
    """The canonical form of one allowed host, or ``EgressPolicyError``."""
    if not isinstance(raw, str) or not raw or raw != raw.strip() or not raw.isascii():
        raise EgressPolicyError
    host = raw.lower()
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        raise EgressPolicyError  # wildcards, ports, paths, '@', '%', '_', trailing dots land here
    if not _TLD.match(labels[-1]) or labels[-1] in RESERVED_TLDS:
        raise EgressPolicyError  # numeric or hex last labels are IP literals in disguise
    return host


def _forbidden(host: str) -> bool:
    return any(host == s or host.endswith("." + s) for s in FORBIDDEN_SUFFIXES)


def _entries(raw: str | Iterable[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        if not raw.strip():
            return []
        parts = [p.strip() for p in raw.split(",")]
        if any(not p for p in parts):
            raise EgressPolicyError  # ",," or a trailing comma is ambiguous
        return parts
    return list(raw)


def parse_hosts(raw: str | Iterable[str] | None) -> frozenset[str]:
    hosts = {normalize_domain(e) for e in _entries(raw)}
    if len(hosts) > MAX_HOSTS or any(_forbidden(h) for h in hosts):
        raise EgressPolicyError
    return frozenset(hosts)


@dataclass(frozen=True)
class EgressPolicy:
    hosts: tuple[str, ...] = ()  # sorted, canonical; empty = deny all

    @property
    def digest(self) -> str:
        """Deterministic: the same hosts always give the same digest, whatever their input order."""
        canonical = json.dumps({"v": 1, "hosts": list(self.hosts), "https": HTTPS_PORT})
        return hashlib.sha256(canonical.encode()).hexdigest()

    def permits_host(self, host: str) -> bool:
        return host in self.hosts

    def check_url(self, url: str) -> str:
        """The normalised URL if it is a plain HTTPS URL to a permitted host; ``UrlRejected`` otherwise."""
        host, normal = parse_https_url(url)
        if not self.permits_host(host):
            raise UrlRejected("destination_not_allowed")
        return normal


def resolve_policy(tenant: str | Iterable[str] | None, platform: frozenset[str]) -> EgressPolicy:
    """The tenant owner's hosts that the platform also allows. Any malformed or forbidden tenant entry
    raises ``EgressPolicyError`` (fail closed); an empty side yields deny-all."""
    return EgressPolicy(tuple(sorted(parse_hosts(tenant) & platform)))


def parse_https_url(url: object) -> tuple[str, str]:
    """(host, normalised URL) for a plain HTTPS URL, else ``UrlRejected`` with a fixed code. No
    userinfo, no IP literal in any encoding, no port but 443, no fragment, no whitespace or control
    character, no backslash."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL:
        raise UrlRejected("url_malformed")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url):
        raise UrlRejected("url_malformed")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlRejected("url_malformed") from None
    if parts.scheme.lower() != "https":
        raise UrlRejected("url_scheme")
    if "@" in parts.netloc:
        raise UrlRejected("url_userinfo")
    if port not in (None, HTTPS_PORT):
        raise UrlRejected("url_port")
    if not parts.hostname:
        raise UrlRejected("url_malformed")
    try:
        host = normalize_domain(parts.hostname)  # rejects IP literals, single labels, '%'-encoding
    except EgressPolicyError:
        raise UrlRejected("url_destination") from None
    query = f"?{parts.query}" if parts.query else ""
    return host, f"https://{host}{parts.path or '/'}{query}"
