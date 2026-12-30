"""The seam between Nexoro and whatever actually contains a worker execution.

A backend provisions an isolated environment for one attempt and destroys it afterwards.
It is given a ``SandboxSpec`` (identities, tool ids, limits) and nothing else: no credential
ever crosses this interface, and every tool call still goes through the capability gateway and
``ToolExecutor``.

``InProcessBackend`` is the only backend today and it is honest about what it is: ``isolation`` is
``"logical"``. Nothing in Nexoro executes untrusted code yet (a step is a declared tool call, run by
Nexoro's own executor), so there is nothing for an operating-system boundary to contain, and the
choice of runtime (container, gVisor, microVM, a managed sandbox service) is a deployment decision
this repository does not make. When untrusted code or model output is executed, that backend
implements this Protocol and the audit record says ``isolation`` is stronger; nothing else
changes."""

import threading
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID, uuid4

from app.sandbox.models import SandboxSpec

Profile = Literal["production", "local", "test"]


class SandboxBackend(Protocol):
    name: str
    isolation: str
    profile: Profile  # only "production" is accepted as the production boundary

    def provision(self, spec: SandboxSpec) -> str:
        """Create the environment; return an opaque handle."""
        ...

    def destroy(self, handle: str) -> None:
        """Remove everything the environment held. Must be safe to call twice."""
        ...


@runtime_checkable
class RecoverableBackend(SandboxBackend, Protocol):
    """A backend whose environments can outlive the worker that made them (a provider-hosted
    sandbox), so ANOTHER process can find and destroy them from identities alone."""

    def destroy_task(self, task_id: UUID, attempts_before: int) -> int:
        """Destroy every environment of ``task_id`` made by an attempt earlier than
        ``attempts_before``; return how many. Idempotent. Raises when the provider could not
        be asked or a kill failed."""
        ...


@runtime_checkable
class PingableBackend(SandboxBackend, Protocol):
    def ping(self, handle: str) -> bool:
        """Does the environment still answer? Never raises."""
        ...


class InProcessBackend:
    """Logical isolation only: the same process, the capability gateway and the limits."""

    name = "in_process"
    isolation = "logical"

    def __init__(self, profile: Profile = "local") -> None:
        # the composition root says "production" explicitly; the default is never production
        self.profile: Profile = profile
        self._lock = threading.Lock()
        self._live: dict[str, SandboxSpec] = {}

    def provision(self, spec: SandboxSpec) -> str:
        handle = uuid4().hex
        with self._lock:
            self._live[handle] = spec
        return handle

    def destroy(self, handle: str) -> None:
        with self._lock:
            self._live.pop(handle, None)

    def live(self) -> int:
        with self._lock:
            return len(self._live)

    def destroy_task(self, task_id: UUID, attempts_before: int) -> int:
        """Forget this task's environments from earlier attempts (a retry in the same process).
        Nothing outlives its process: a dead worker's environments died with it."""
        with self._lock:
            stale = [
                handle
                for handle, spec in self._live.items()
                if spec.task_id == task_id and spec.attempt < attempts_before
            ]
            for handle in stale:
                del self._live[handle]
        return len(stale)
