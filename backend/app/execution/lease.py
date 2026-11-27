"""Task-lease timing and the heartbeat that keeps a live claim alive.

A claim is a lease (``claim_expires_at``). Model and tool calls can block for longer than any
sensible lease, so a second thread renews it while the worker runs: ``renew`` is a fenced
compare-and-set on ``(status = running, attempts, claimed_by)``, the same fence every task write
already uses, so a worker that lost its claim (expired, reclaimed, cancelled) never extends it.

Correctness never depends on cancelling in-flight work. The heartbeat only reports ownership:

- ``renew`` returned False: the claim is gone for good. ``lost`` is set at once.
- ``renew`` raised (database unreachable): keep trying every interval. The worker still believes it
  owns the lease until the last SUCCESSFUL renewal plus the lease length has passed; after that the
  database may already have handed the task to another worker, so ``lost`` is set.

The runner calls ``require`` before it records anything; ``lost`` makes that raise ``ConflictError``
(its existing "this worker may write nothing" path). A late write from a stale worker is refused
anyway by the generation fence in the database; ``require`` just stops it trying."""

import logging
import threading
import time
from collections.abc import Callable
from types import TracebackType

from app.skills.errors import ConflictError
from app.tasks.service import DEFAULT_LEASE_SECONDS, MAX_LEASE_SECONDS

DEFAULT_HEARTBEAT_SECONDS = 15.0
MIN_LEASE_SECONDS = 6  # below this the heartbeat would be sub-two-second chatter
JOIN_SECONDS = 5.0  # how long a finishing run waits for a heartbeat blocked in the database

logger = logging.getLogger("nexoro.lease")

__all__ = [
    "DEFAULT_HEARTBEAT_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "MAX_LEASE_SECONDS",
    "MIN_LEASE_SECONDS",
    "LeaseHeartbeat",
    "validate_timing",
]


def validate_timing(lease_seconds: float, heartbeat_seconds: float) -> None:
    """Three renewal attempts must fit inside one lease, so one missed beat is survivable."""
    if not MIN_LEASE_SECONDS <= lease_seconds <= MAX_LEASE_SECONDS:
        raise ValueError(
            f"the task lease must be {MIN_LEASE_SECONDS} to {MAX_LEASE_SECONDS} seconds"
        )
    if not 0 < heartbeat_seconds or heartbeat_seconds * 3 > lease_seconds:
        raise ValueError("the heartbeat must be positive and at most a third of the task lease")


class LeaseHeartbeat:
    def __init__(
        self,
        renew: Callable[[], bool],
        lease_seconds: float,
        interval: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._renew = renew
        self._lease = lease_seconds
        self._interval = interval
        self._clock = clock
        self._deadline = clock() + lease_seconds  # the claim was taken just before this
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="task-lease-heartbeat", daemon=True)

    def __enter__(self) -> "LeaseHeartbeat":
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(JOIN_SECONDS)  # a daemon: a beat stuck in the database never blocks exit

    @property
    def lost(self) -> bool:
        """True once the claim is known gone, or could have lapsed unseen (no renewal in time)."""
        return self._lost.is_set() or self._clock() >= self._deadline

    def require(self) -> None:
        if self.lost:
            raise ConflictError  # the runner's existing path: this worker writes nothing more

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            began = self._clock()
            try:
                renewed = self._renew()
            except Exception:  # database unreachable: no detail kept; retry until the deadline
                logger.warning("task lease renewal failed (details withheld)")
                renewed = None
            if renewed is False:
                logger.warning("task lease lost: another worker or a cancel took the claim")
                self._lost.set()
                return
            if renewed:
                self._deadline = began + self._lease  # from BEFORE the call: never optimistic
            elif self._clock() >= self._deadline:
                self._lost.set()
                return
