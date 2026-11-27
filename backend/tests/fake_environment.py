"""TEST-ONLY scripted environment backend: plays the REMOTE side of the credential seam.

It verifies every credential exactly as a real environment must (signature, expiry, every claim
against what it was provisioned for, the action digest, no replay) and then performs a scripted
action. Its ``isolation`` is a parameter: a test claims "microvm" for it; nothing here isolates
anything. It holds only the per-environment KEY, never the master."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.sandbox.environment import CredentialRejected, action_digest, environment_key, verify
from app.sandbox.models import SandboxSpec


@dataclass
class _Env:
    spec: SandboxSpec
    key: bytes
    seen: set[str] = field(default_factory=set)
    frames: int = 0


class FakeEnvironmentBackend:
    name = "scripted_fake"
    profile = "test"

    def __init__(
        self,
        master: bytes,
        isolation: str = "microvm",
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.isolation = isolation
        self.wall = wall
        self._master = master  # stands in for "the key was injected into the environment at start"
        self._lock = threading.Lock()
        self._live: dict[str, _Env] = {}
        self.provisioned = 0
        self.executed: list[dict[str, Any]] = []

    def provision(self, spec: SandboxSpec) -> str:
        handle = uuid4().hex
        with self._lock:
            self._live[handle] = _Env(spec, environment_key(self._master, handle))
            self.provisioned += 1
        return handle

    def destroy(self, handle: str) -> None:
        with self._lock:
            self._live.pop(handle, None)

    def live(self) -> int:
        with self._lock:
            return len(self._live)

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            env = self._live.get(handle)
        if env is None:
            raise CredentialRejected("environment_unknown")
        claims = verify(env.key, credential, now=self.wall())
        spec = env.spec
        expected = {
            "tenant": str(spec.tenant_id), "agent": str(spec.agent_id), "task": str(spec.task_id),
            "attempt": spec.attempt, "env": handle, "act": action_digest(action),
        }  # fmt: skip
        if any(claims.get(k) != v for k, v in expected.items()):
            raise CredentialRejected("credential_binding")
        jti = claims.get("jti")
        with self._lock:
            if not isinstance(jti, str) or jti in env.seen:
                raise CredentialRejected("credential_replayed")
            env.seen.add(jti)
            self.executed.append(action)
            tool = action.get("tool")
            if tool == "computer.click":
                return {"clicked": [action["x"], action["y"]]}
            if tool == "computer.type":
                return {"typed": len(action["text"])}
            env.frames += 1
            return {"frame": env.frames}
