"""What an agent did on its computer, kept with the task for a later review (S7-T05).

Actions go to the task's append-only history: what was clicked or opened, how many characters were
typed, never the text and never the part of an address after ``?``. Pictures are kept for key
moments only: the one behind an approval question, the one after each click or text, and the
newest. A person's own use of the computer makes none: only the agent's screenshots come here.

Every limit is the store's own: ``MAX_PER_TASK`` (the first and the newest stay),
``MAX_CLIENT_BYTES`` (the oldest go) and ``KEEP_DAYS``, after which the database shows a
picture to nobody and ``purge`` deletes it. Off unless ``NEXORO_TASK_EVIDENCE=on``."""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final, Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.db.errors import DatabaseConfigError
from app.tasks.models import EventType, Task, TaskStatus
from app.tasks.repository import InMemoryRepository

logger = logging.getLogger("nexoro.evidence")

SWITCH: Final = "NEXORO_TASK_EVIDENCE"
KEEP_DAYS: Final = 14
MAX_PER_TASK: Final = 20
MAX_PICTURE_BYTES: Final = 1_000_000
MAX_CLIENT_BYTES: Final = 200_000_000
SEEN, ASKED, AFTER = "seen", "asked", "after"  # only the newest picture of a task may be "seen"
MOMENTS: Final = (SEEN, ASKED, AFTER)
CHANGES: Final = ("click", "type", "press", "fill")  # the next picture shows what they changed
MAX_PAGE_CHARS = 200
PURGE_SECONDS = 3600.0


@dataclass(frozen=True)
class Picture:
    id: UUID
    number: int  # counts a task's pictures; a gap is one that is no longer kept
    moment: str
    width: int
    height: int
    taken_at: datetime


class Evidence(Protocol):
    def act(self, principal: TenantPrincipal, task: Task, worker: str, **did: object) -> bool:
        """One action the agent has done. False: this worker no longer holds the task."""
        ...

    def see(
        self, principal: TenantPrincipal, task: Task, worker: str, png: bytes, size: tuple[int, int]
    ) -> bool:
        """The agent's newest screen. It replaces the one before, unless that was a key moment."""
        ...

    def asked(self, principal: TenantPrincipal, task: Task, worker: str) -> bool:
        """A person is asked about the newest picture: it stays."""
        ...

    def pictures(self, principal: TenantPrincipal, task_id: UUID) -> list[Picture]: ...

    def image(
        self, principal: TenantPrincipal, task_id: UUID, picture_id: UUID
    ) -> bytes | None: ...

    def delete(self, principal: TenantPrincipal, task_id: UUID) -> int:
        """Every picture of the task, now. Who did it is written to the task's history."""
        ...

    def purge(self) -> int:
        """Every client's pictures past ``KEEP_DAYS``."""
        ...


def evidence_enabled(environ: Mapping[str, str]) -> bool:
    value = environ.get(SWITCH, "").strip().lower()
    if value not in ("", "off", "on"):
        raise DatabaseConfigError(f"{SWITCH} must be on or off")
    return value == "on"


def page_of(url: object) -> str | None:
    """Host and path only: what follows ``?`` or ``#``, or stands before ``@``, can be a secret."""
    try:
        parts = urlsplit(str(url))
        return f"{parts.hostname}{parts.path}"[:MAX_PAGE_CHARS] if parts.hostname else None
    except ValueError:
        return None


def describe(tool_id: str, args: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, object]:
    """What the history says about one finished tool call; empty for one that only looks."""
    page = page_of(result.get("url"))
    if tool_id == "computer.click":
        return {"do": "click", "x": args["x"], "y": args["y"]}
    if tool_id == "computer.type":
        return {"do": "type", "characters": len(args["text"])}
    if tool_id == "browser.type":
        return {"do": "fill", "characters": len(args["text"]), "page": page}
    done = {"browser.navigate": "open", "browser.back": "back", "browser.click": "press"}
    return {"do": done[tool_id], "page": page} if tool_id in done else {}


def hourly(
    purge: Callable[[], object], quiet: bool, clock: Callable[[], float] = time.monotonic
) -> Callable[[], None]:
    """``purge`` at most once an hour, at the first call too. It runs even where pictures are
    switched off: some may be left from before. ``quiet``: there its failure is expected."""
    due = [clock()]

    def look() -> None:
        if clock() < due[0]:
            return
        due[0] = clock() + PURGE_SECONDS
        try:
            purge()
        except Exception:  # the next hour tries again; the database hides them meanwhile
            if not quiet:
                logger.warning("old pictures could not be deleted (details withheld)")

    return look


class InMemoryEvidence:
    """The same rules over the in-memory task repository, for tests and local work."""

    def __init__(self, tasks: InMemoryRepository) -> None:
        self._tasks = tasks
        self._rows: dict[UUID, tuple[UUID, UUID, int, Picture, bytes]] = {}

    def _held(self, principal: TenantPrincipal, task: Task, worker: str) -> bool:
        now = self._tasks.get_task(principal, task.id)
        return now is not None and (now.status, now.attempts, now.claimed_by) == (
            TaskStatus.RUNNING, task.attempts, worker,
        )  # fmt: skip

    def _of(self, principal: TenantPrincipal, task_id: UUID) -> list[tuple[int, Picture, bytes]]:
        oldest = self._tasks.now(principal) - timedelta(days=KEEP_DAYS)
        return sorted(
            (
                (seq, p, image)
                for tenant, owner, seq, p, image in self._rows.values()
                if (tenant, owner) == (principal.tenant.tenant_id, task_id) and p.taken_at > oldest
            ),
            key=lambda row: row[1].number,
        )

    def act(self, principal: TenantPrincipal, task: Task, worker: str, **did: object) -> bool:
        if not self._held(principal, task, worker):
            return False
        self._tasks._event(principal, task, EventType.AGENT_ACTION, task.agent_id, **did)
        return True

    def see(
        self, principal: TenantPrincipal, task: Task, worker: str, png: bytes, size: tuple[int, int]
    ) -> bool:
        if not self._held(principal, task, worker):
            return False
        tenant, rows = principal.tenant.tenant_id, self._of(principal, task.id)
        since = rows[-1][0] if rows else 0
        changed = any(
            e.seq > since
            and (e.tenant_id, e.task_id, e.type) == (tenant, task.id, EventType.AGENT_ACTION)
            and e.data["do"] in CHANGES
            for e in self._tasks._events
        )
        number = rows[-1][1].number + 1 if rows else 1
        if rows and rows[-1][1].moment == SEEN:
            number -= 1
            del self._rows[rows.pop()[1].id]
        moment = AFTER if changed else SEEN
        new = Picture(uuid4(), number, moment, *size, self._tasks.now(principal))
        self._rows[new.id] = (tenant, task.id, len(self._tasks._events), new, png)
        if len(rows) + 1 > MAX_PER_TASK:
            del self._rows[rows[MAX_PER_TASK // 2][1].id]
        mine = [(p.id, len(image)) for t, _, _, p, image in self._rows.values() if t == tenant]
        total = sum(size for _, size in mine)
        for old, length in mine:  # kept in the order they were taken
            if total <= MAX_CLIENT_BYTES:
                break
            del self._rows[old]
            total -= length
        return True

    def asked(self, principal: TenantPrincipal, task: Task, worker: str) -> bool:
        rows = self._of(principal, task.id)
        if not rows or not self._held(principal, task, worker):
            return False
        newest = rows[-1][1]
        if newest.moment == SEEN:
            tenant, owner, seq, _, image = self._rows[newest.id]
            self._rows[newest.id] = (tenant, owner, seq, replace(newest, moment=ASKED), image)
        return True

    def pictures(self, principal: TenantPrincipal, task_id: UUID) -> list[Picture]:
        return [p for _, p, _ in self._of(principal, task_id)]

    def image(self, principal: TenantPrincipal, task_id: UUID, picture_id: UUID) -> bytes | None:
        return next((i for _, p, i in self._of(principal, task_id) if p.id == picture_id), None)

    def delete(self, principal: TenantPrincipal, task_id: UUID) -> int:
        rows, task = self._of(principal, task_id), self._tasks.get_task(principal, task_id)
        for _, picture, _ in rows:
            del self._rows[picture.id]
        if rows and task is not None:
            self._tasks._event(principal, task, EventType.PICTURES_DELETED, None, count=len(rows))
        return len(rows)

    def purge(self) -> int:
        oldest = self._tasks._clock() - timedelta(days=KEEP_DAYS)
        old = [key for key, row in self._rows.items() if row[3].taken_at <= oldest]
        for key in old:
            del self._rows[key]
        return len(old)
