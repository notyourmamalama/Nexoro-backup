"""The remote-environment seam (Stage 3 M1): an identity-bound, short-lived credential per action.

Today a ``SandboxContext`` is proven by object identity inside one process. A remote environment (a
microVM, a desktop) cannot see that registry, so every action it is asked to perform carries a
signed credential that binds it to ONE tenant, agent, task, attempt, environment and action:

- minted only by ``Environment`` (held by the live ``SandboxContext``), from identities the runtime
  fixed when the sandbox opened. Nothing the model supplies is ever a claim;
- signed with a PER-ENVIRONMENT key derived from a master key the environment never holds, so a
  compromised environment cannot forge a credential for another one;
- valid for seconds, for exactly one action (its digest is a claim) and one use (``jti``: the
  environment refuses a repeat);
- never part of a tool result, a log line or a model request.

The environment (``EnvironmentBackend.execute``) verifies it and compares every claim with what it
was provisioned for. HMAC-SHA256 from the standard library; no format beyond the claim set."""

import base64
import hashlib
import hmac
import json
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from app.sandbox.backend import SandboxBackend

KEY_BYTES = 32
TTL_SECONDS = 30
_VERSION = 1


class CredentialRejected(Exception):  # noqa: N818 - a security signal, not a plain error
    """Fixed ``code`` only: never the token, a claim or a key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def environment_key(master: bytes, handle: str) -> bytes:
    """The key one environment verifies with: HMAC(master, handle). The master stays in Nexoro."""
    if len(master) < KEY_BYTES:
        raise ValueError("the environment master key must be at least 32 bytes")
    return hmac.new(master, b"nexoro.environment.v1:" + handle.encode(), hashlib.sha256).digest()


def action_digest(action: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(action, sort_keys=True, default=str).encode()).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(
    key: bytes,
    *,
    tenant: UUID,
    agent: UUID,
    task: UUID,
    attempt: int,
    env: str,
    action: dict[str, Any],
    now: float,
    ttl: int = TTL_SECONDS,
    policy: str = "",
) -> str:
    claims = {
        "v": _VERSION, "tenant": str(tenant), "agent": str(agent), "task": str(task),
        "attempt": attempt, "env": env, "act": action_digest(action), "pol": policy,
        "exp": int(now) + ttl, "jti": uuid4().hex,
    }  # fmt: skip
    body = _b64(json.dumps(claims, sort_keys=True).encode())
    return f"{body}.{_b64(hmac.new(key, body.encode(), hashlib.sha256).digest())}"


def verify(key: bytes, token: str, *, now: float) -> dict[str, Any]:
    """The claims, or ``CredentialRejected``. Checks signature, version and expiry only; matching
    the claims to the environment and the action is the caller's job (and replay tracking)."""
    try:
        body, signature = token.split(".")
        expected = hmac.new(key, body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(signature)):
            raise CredentialRejected("credential_signature")
        claims = json.loads(_unb64(body))
    except CredentialRejected:
        raise
    except Exception:
        raise CredentialRejected("credential_malformed") from None
    if not isinstance(claims, dict) or claims.get("v") != _VERSION:
        raise CredentialRejected("credential_malformed")
    if not isinstance(claims.get("exp"), int) or claims["exp"] < now:
        raise CredentialRejected("credential_expired")
    return claims


@runtime_checkable
class EnvironmentBackend(SandboxBackend, Protocol):
    """A backend whose environment can be acted upon. ``credential`` is mandatory on every call."""

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]: ...


class Environment:
    """What a live sandbox holds to act on its own environment. Built by ``SandboxManager`` only."""

    def __init__(
        self,
        backend: EnvironmentBackend,
        handle: str,
        master: bytes,
        *,
        tenant: UUID,
        agent: UUID,
        task: UUID,
        attempt: int,
        live: Callable[[], None],
        wall: Callable[[], float] = time.time,
        policy: str = "",
    ) -> None:
        self._policy = policy  # digest of the egress policy this environment was opened with
        self._backend, self._handle, self._master = backend, handle, master
        self._ids = {"tenant": tenant, "agent": agent, "task": task, "attempt": attempt}
        self._live, self._wall = live, wall
        self._acting = threading.Lock()  # held while the agent, or someone who watches, uses it

    def __repr__(self) -> str:  # nothing to show: no handle, no key
        return "<Environment>"

    def rebind(self, live: Callable[[], None]) -> None:
        """The same environment, under the resumed attempt's context. Its identity is unchanged."""
        self._live = live

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        with self._acting:
            self._live()  # the sandbox must still be active and inside its deadline
            return self._send(action)

    def glimpse(self) -> dict[str, Any] | None:
        """The screen, for someone who watches the agent work (S7-T03). None while it acts."""
        if not self._acting.acquire(blocking=False):
            return None
        try:
            self._live()
            return self._send({"tool": "computer.screenshot"})
        finally:
            self._acting.release()

    def look(self) -> dict[str, Any]:
        """The screen, while the session waits for a person (S4-T17) and nothing may act in it."""
        return self._send({"tool": "computer.screenshot"})

    def use(self, action: dict[str, Any]) -> None:
        """One action of the person who took control of a paused session (S7-T06). The agent's own
        way is ``act``, which refuses while its session is closed."""
        self._send(action)

    def _send(self, action: dict[str, Any]) -> dict[str, Any]:
        key = environment_key(self._master, self._handle)
        credential = issue(
            key,
            env=self._handle,
            action=action,
            now=self._wall(),
            policy=self._policy,
            **self._ids,  # type: ignore[arg-type]
        )
        return self._backend.execute(self._handle, credential, action)
