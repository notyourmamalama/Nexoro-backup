"""Alert signals from the worker to an outside watcher (Healthchecks.io, or any with its ping form).

Up to three checks, each on only when its address is set: the worker is alive, tasks fail, the queue
waits too long. A normal signal goes to the address, a problem to the address plus ``/fail``; the
watcher emails the owner, also when the signals stop. Sent: counts and fixed codes. Never a client,
an id, task text or a key.

Called from the worker's one loop thread. A signal that cannot be delivered is dropped: alerts never
stop work."""

import logging
import re
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit

from app.core.security.contracts import TenantPrincipal
from app.db.errors import DatabaseConfigError
from app.execution.dispatcher import TenantResult
from app.tasks.models import Task, TaskStatus

logger = logging.getLogger("nexoro.alerts")

WORKER, FAILURES, QUEUE = "worker", "failures", "queue"
VARIABLES = {
    WORKER: "NEXORO_ALERT_WORKER_URL",
    FAILURES: "NEXORO_ALERT_FAILURES_URL",
    QUEUE: "NEXORO_ALERT_QUEUE_URL",
}
EVERY_SECONDS = 60.0  # the watcher accepts at most five signals a minute for one check
QUIET_SECONDS = 3600.0  # the failure alert clears after this long without a new failure
MAX_WAIT_SECONDS = 600.0
MAX_QUEUED = 200  # one client's waiting tasks; also how many are read
_DECISIONS = frozenset({"approval_rejected", "approval_expired"})  # a person's choice, not a fault
_CODE = re.compile(r"[a-z0-9_]{1,64}")


class QueueReader(Protocol):
    def tenant_suspended(self, principal: TenantPrincipal) -> bool: ...
    def execution_stopped(self, principal: TenantPrincipal) -> bool: ...
    def list_tasks(
        self,
        principal: TenantPrincipal,
        *,
        status: TaskStatus | None,
        agent_id: None,
        parent_task_id: None,
        limit: int,
    ) -> list[Task]: ...


def post(url: str, body: str) -> None:
    # urllib, not httpx: httpx logs every address it calls, and here the address is the secret
    request = urllib.request.Request(url, data=body.encode(), method="POST")  # noqa: S310 - https, checked at start
    with urllib.request.urlopen(request, timeout=5):  # noqa: S310
        pass


class Alerts:
    def __init__(
        self,
        urls: Mapping[str, str],
        *,
        clock: Callable[[], float] = time.monotonic,
        send: Callable[[str, str], None] = post,
    ) -> None:
        self._urls = dict(urls)
        self._clock = clock
        self._send = send
        self._next: dict[str, float] = {}  # check -> no routine signal before
        self._failing: set[str] = set()
        self._codes: Counter[str] = Counter()
        self._last_failure: float | None = None  # shortcut: a restart clears an open failure alert
        self._waited = 0.0
        self._queued = 0
        self._unseen = False  # a client's queue was not read in this pass

    # ------------------------------------------------------------------ what the worker saw

    def failed(self, code: str | None) -> None:
        """A task ended failed for good, or something stopped a client's work."""
        if code in _DECISIONS:
            return
        self._codes[code if code and _CODE.fullmatch(code) else "other"] += 1
        self._last_failure = self._clock()

    def look(self, tasks: QueueReader, principal: TenantPrincipal) -> None:
        """Read how long one client's tasks have waited, before the worker takes any of them."""
        if QUEUE not in self._urls:
            return
        if not self._due(QUEUE):
            self._unseen = True
            return
        try:
            if tasks.tenant_suspended(principal) or tasks.execution_stopped(principal):
                return  # staff stopped the work on purpose
            waiting = tasks.list_tasks(
                principal,
                status=TaskStatus.QUEUED,
                agent_id=None,
                parent_task_id=None,
                limit=MAX_QUEUED,
            )
        except Exception:  # the task run itself reports a database problem
            return
        self._queued = max(self._queued, len(waiting))
        now = datetime.now(UTC)
        for task in waiting:  # queueing a task is the last change made to it
            self._waited = max(self._waited, (now - task.updated_at).total_seconds())

    # ------------------------------------------------------------------ after each pass

    def pass_failed(self) -> None:
        self._signal(WORKER, ok=False)

    def passed(self, results: Iterable[TenantResult]) -> None:
        for result in results:
            if result.outcome == "backoff" and result.reason != "resting":
                self.failed(result.reason)
            for report in result.reports:
                if report.outcome == "failed":
                    self.failed(report.error_code)
        self._signal(WORKER, ok=True)
        if self._codes:
            body = " ".join(f"{code}={n}" for code, n in sorted(self._codes.items()))
            if self._signal(FAILURES, ok=False, body=body):
                self._codes.clear()
        elif self._last_failure is None or self._clock() - self._last_failure >= QUIET_SECONDS:
            self._signal(FAILURES, ok=True)
        if not self._unseen:
            late = self._waited > MAX_WAIT_SECONDS or self._queued >= MAX_QUEUED
            body = f"waited_minutes={self._waited / 60:.0f} queued={self._queued}" if late else ""
            self._signal(QUEUE, ok=not late, body=body)
        self._waited, self._queued, self._unseen = 0.0, 0, False

    # ------------------------------------------------------------------ sending

    def _due(self, name: str) -> bool:
        return self._clock() >= self._next.get(name, 0.0)

    def _signal(self, name: str, *, ok: bool, body: str = "") -> bool:
        """At most one a minute, except that a new problem is sent at once. True when attempted."""
        url = self._urls.get(name)
        if url is None or (not self._due(name) and (ok or name in self._failing)):
            return False
        self._next[name] = self._clock() + EVERY_SECONDS
        (self._failing.discard if ok else self._failing.add)(name)
        try:
            self._send(url if ok else f"{url}/fail", body)
        except Exception:  # no detail: the error can hold the address
            logger.warning("alert signal not delivered: %s", name)
        return True


def ping_address(environ: Mapping[str, str], variable: str) -> str:
    """The address in ``variable``, or "" when it is not set."""
    url = environ.get(variable, "").strip().rstrip("/")
    parts = urlsplit(url)
    if url and (parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment):
        raise DatabaseConfigError(f"{variable} is not a plain https address")
    return url


def alerts_from_environ(environ: Mapping[str, str]) -> Alerts:
    urls: dict[str, str] = {}
    for name, variable in VARIABLES.items():
        if url := ping_address(environ, variable):
            urls[name] = url
    logger.info("alerts on: %s", ", ".join(urls) or "none")
    return Alerts(urls)
