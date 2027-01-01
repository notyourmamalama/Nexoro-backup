"""TEST-ONLY scripted environment backend: plays the REMOTE side of the credential seam.

It verifies every credential exactly as a real environment must (signature, expiry, every claim
against what it was provisioned for, the action digest, no replay) and then performs a scripted
action. Its ``isolation`` is a parameter: a test claims "microvm" for it; nothing here isolates
anything. It holds only the per-environment KEY, never the master."""

import base64
import struct
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.sandbox.environment import CredentialRejected, action_digest, environment_key, verify
from app.sandbox.models import SandboxSpec


def screen_png(width: int, height: int, shade: int = 255) -> str:
    """A real, blank greyscale PNG of that size, base64 encoded."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    raw = zlib.compress((b"\x00" + bytes([shade]) * width) * height)
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")
    return base64.b64encode(png).decode()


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
        screen_override: dict[str, Any] | None = None,
    ) -> None:
        self.screen_override = screen_override or {}
        self.isolation = isolation
        self.wall = wall
        self._master = master  # stands in for "the key was injected into the environment at start"
        self._lock = threading.Lock()
        self._live: dict[str, _Env] = {}
        self.provisioned = 0
        self.answers = True  # to a health check
        self.executed: list[dict[str, Any]] = []

    def provision(self, spec: SandboxSpec) -> str:
        handle = uuid4().hex
        with self._lock:
            self._live[handle] = _Env(spec, environment_key(self._master, handle))
            self.provisioned += 1
        return handle

    def ping(self, handle: str) -> bool:
        return self.answers and handle in self._live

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
            screen = {"width": 640, "height": 480, "image": screen_png(640, 480)}
            return {"frame": env.frames, **screen, **self.screen_override}
