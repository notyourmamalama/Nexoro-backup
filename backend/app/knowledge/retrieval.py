# ruff: noqa: E501 - prose in the module docstring
"""Unified retrieval and the bounded context package for an AI employee.

Retrieval strategy (evaluated, then chosen): PostgreSQL full-text search over the existing
``tsvector`` columns (memories and messages) and the new section column (``simple`` configuration,
GIN, ``websearch_to_tsquery``). It needs no extension, no embedding provider and no extra store,
it is exact and explainable, and it is what the memory system already uses. pgvector is NOT
chosen for now: the extension has not been assessed on the Supabase project (DECISIONS: pgsodium, pg_cron and
others are unassessed), and vectors need an embedding provider with its cost, latency and data
policy. ``SectionSearch`` is the seam: a vector or hybrid search can be added behind it without
touching the context builder.

Sources, all through the existing tenant repositories (RLS and the signed tenant context apply):

- the memory system: verified facts first, unverified claims separately, and the recorded conflicts;
- the conversation (recent messages) and the customer's other conversations;
- recent task history for the same subject;
- knowledge documents, as UNTRUSTED excerpts.

The package is bounded by item counts per kind, a per-item length and a total character budget, so
no company history is ever loaded wholesale. Nothing is merged into prose: every item keeps its
source reference, trust label and timestamp, and anything left out is counted in ``budget``.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.agents.models import AgentVersionOut
from app.agents.service import MANAGE_ROLES
from app.continuity.models import render
from app.continuity.repository import HandoverRepository
from app.continuity.safety import redact
from app.core.security.contracts import PermissionDeniedError, TenantPrincipal
from app.knowledge.models import (
    ContextBudget,
    ContextConflict,
    ContextIdentity,
    ContextItem,
    ContextPackage,
    Section,
    Source,
    Trust,
)
from app.knowledge.repository import KnowledgeRepository
from app.knowledge.text import WORD_CHARS
from app.memory.models import Memory, MemoryCategory
from app.memory.repository import MemoryRepository
from app.tasks.models import Task, TaskStatus
from app.tasks.repository import TaskRepository

ITEM_CHARS = 500
TOTAL_CHARS = 6_000
LIMITS = {"facts": 10, "unverified": 5, "work": 12, "history": 8, "documents": 5}
STEP_RESULTS = 6  # the newest completed step results
CHILD_RESULTS = 5
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _trim(text: str, limit: int = ITEM_CHARS) -> str:
    flat = " ".join(_CONTROL.sub("", text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


_WORD = re.compile(f"[{WORD_CHARS}]+")
MAX_QUESTION = 8_000
CANDIDATES = 30  # sections read before the best excerpts are chosen
# Words that say nothing about a document. English only: in another language they only add noise.
_STOP = frozenset(
    "a about after all also am an and any are as ask at be been but by can could did do does for from "
    "give had has have hello help hey hi how i if in into is it its just know let like make may me more "
    "my need no not of on one or our out please should so some tell than thank thanks that the their "
    "them then there these they this to us want was we were what when where which who why will with "
    "would write you your".split()
)


def _same_word(word: str) -> str:
    """``haircuts`` and ``haircut`` count as one word. shortcut: English plurals only, no stemming."""
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _terms(query: str, limit: int = 32) -> list[str]:
    """The distinctive words of a question, in order."""
    words = (w for w in _WORD.findall(query[:MAX_QUESTION].lower()) if w not in _STOP)
    return list(dict.fromkeys(_same_word(w) for w in words if len(w) > 1 or w.isdigit()))[:limit]


def _any_of(terms: Sequence[str]) -> str:
    """One full-text query that matches ANY of the words (the stores AND the words of a query)."""
    return " OR ".join(w for t in terms for w in ((t,) if t.isdigit() else (t, f"{t}s")))


def _pieces(text: str) -> list[str]:
    """Lines, with a long line cut into its sentences; a table's cells stay apart."""
    out: list[str] = []
    for line in _CONTROL.sub("", text).split("\n"):
        parts = [line] if len(line) <= 200 else re.split(r"(?<=[.!?])\s+", line)
        for part in parts:
            flat = " ".join(part.replace("\t", " | ").split())
            out += [flat[i : i + 300] for i in range(0, len(flat), 300)]
    return out


def _words_in(text: str) -> set[str]:
    return {_same_word(w) for w in _WORD.findall(text.lower())}


def _excerpts(
    hits: Sequence[tuple[Section, Source]], terms: Sequence[str], limit: int
) -> list[tuple[Section, Source, str]]:
    """The best sections, each as the lines that answer the question (and their neighbours), not as
    its beginning. A word that few lines contain counts for more than one that many contain."""
    wanted = set(terms)
    split = [(section, source, _pieces(section.text)) for section, source in hits]
    found = [[_words_in(p) & wanted for p in pieces] for _, _, pieces in split]
    headed = [_words_in(section.heading or "") & wanted for section, _, _ in split]
    seen = Counter(w for lines in [*found, headed] for words in lines for w in words)
    lines_total = sum(len(lines) for lines in found) + 1

    def score(words: set[str]) -> float:
        return sum(math.log(1 + lines_total / seen[w]) for w in words)

    ranked: list[tuple[float, int, Section, Source, str]] = []
    for at, (section, source, pieces) in enumerate(split):
        scores = [score(words) for words in found[at]]
        best = max(range(len(pieces)), key=lambda i: scores[i], default=0)
        order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])
        order += sorted(range(len(pieces)), key=lambda i: abs(i - best))
        head = _trim(section.heading, 100) + "\n" if section.heading else ""
        room, kept = ITEM_CHARS - len(head), set[int]()
        for i in dict.fromkeys(order):
            if len(pieces[i]) + 1 <= room:
                kept.add(i)
                room -= len(pieces[i]) + 1
        text = head + "\n".join(pieces[i] for i in sorted(kept))
        total = max(scores, default=0.0) + score(headed[at])
        ranked.append((total, at, section, source, text.strip()))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return [(section, source, text) for _, _, section, source, text in ranked[:limit]]


_FROM_SOURCE = re.compile(r"^knowledge:([0-9a-f-]{36}):v")


def _source_id(item_ref: str | None) -> UUID | None:
    match = _FROM_SOURCE.match(item_ref or "")
    try:
        return UUID(match.group(1)) if match else None
    except ValueError:
        return None


def given_documents(package: ContextPackage | None) -> list[dict[str, Any]]:
    """The company documents an agent had in front of it: as an excerpt, or as a fact from one."""
    out: dict[UUID, str] = {}
    for item in (*package.facts, *package.unverified, *package.documents) if package else ():
        source = _source_id(item.source_ref)
        if source is not None and item.title:
            out.setdefault(source, item.title)
    return [{"id": str(source), "title": title} for source, title in out.items()]


def _origin(task: Task, agent_id: UUID | None, version: int | None) -> str:
    base = f"task:{task.id}"
    return base if agent_id is None or version is None else f"{base}@agent:{agent_id}:v{version}"


def _identity(version: AgentVersionOut | None) -> ContextIdentity | None:
    if version is None:
        return None
    return ContextIdentity(
        agent_id=version.agent_id,
        version=version.version,
        instructions=version.instructions,
        source_ref=f"agent:{version.agent_id}:v{version.version}",
    )


class ContextBuilder:
    def __init__(
        self,
        memories: MemoryRepository,
        knowledge: KnowledgeRepository,
        tasks: TaskRepository | None = None,
        max_chars: int = TOTAL_CHARS,
        handovers: HandoverRepository | None = None,
    ) -> None:
        self._handovers = handovers
        self._memories = memories
        self._knowledge = knowledge
        self._tasks = tasks
        self._max_chars = max_chars

    def build(
        self,
        principal: TenantPrincipal,
        query: str,
        *,
        subject_ref: str | None = None,
        conversation_id: UUID | None = None,
        task_id: UUID | None = None,
        identity: AgentVersionOut | None = None,
    ) -> ContextPackage:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError
        text = _trim(query, 500)
        terms = _terms(query)
        facts, claims = self._memory_items(principal, terms, subject_ref, task_id)
        work = self._work(principal, task_id) if task_id is not None else []
        history = self._history(principal, subject_ref, conversation_id, task_id)
        hits = (
            self._knowledge.search_sections(principal, _any_of(terms), CANDIDATES) if terms else []
        )
        documents = [
            ContextItem(
                kind="document",
                ref=f"knowledge:{source.id}:{section.seq}",
                trust="untrusted_document",
                text=excerpt,
                timestamp=source.updated_at,
                source_ref=f"knowledge:{source.id}:v{section.version}#{section.id}",
                title=source.title,
            )
            for section, source, excerpt in _excerpts(hits, terms, LIMITS["documents"])
        ]
        conflicts = self._conflicts(principal, subject_ref)
        used = 0
        omitted = 0
        kept: dict[str, list[ContextItem]] = {}
        # priority: verified facts, then claims, work, documents, history; each keeps its own cap first
        for name, items in (
            ("facts", facts),
            ("unverified", claims),
            ("work", work),
            ("documents", documents),
            ("history", history),
        ):
            kept[name] = []
            for item in items[: LIMITS[name]]:
                if used + len(item.text) > self._max_chars:
                    omitted += 1
                    continue
                used += len(item.text)
                kept[name].append(item)
            omitted += max(len(items) - LIMITS[name], 0)
        uncertainty: list[str] = []
        if not kept["facts"]:
            uncertainty.append("no_verified_facts")
        if conflicts:
            uncertainty.append("conflicting_claims")
        if kept["documents"] and not kept["facts"]:
            uncertainty.append("document_content_unverified")
        if any(i.trust == "agent_result" for i in kept["work"]):
            uncertainty.append("agent_results_unverified")
        if omitted:
            uncertainty.append("context_truncated")
        return ContextPackage(
            query=text,
            facts=kept["facts"],
            unverified=kept["unverified"],
            history=kept["history"],
            documents=kept["documents"],
            conflicts=conflicts,
            identity=_identity(identity),
            work=kept["work"],
            uncertainty=uncertainty,
            budget=ContextBudget(
                max_chars=self._max_chars,
                used_chars=used,
                omitted_items=omitted,
                truncated=omitted > 0,
            ),
        )

    # ------------------------------------------------------------------ sources

    @staticmethod
    def _memory_item(memory: Memory, trust: Trust, titles: dict[UUID, str]) -> ContextItem:
        source = _source_id(memory.source_ref)
        return ContextItem(
            kind="memory",
            ref=f"memory:{memory.id}",
            trust=trust,
            text=_trim(memory.content),
            timestamp=memory.updated_at,
            source_ref=memory.source_ref,
            title=titles.get(source) if source else None,
        )

    def _memory_items(
        self,
        principal: TenantPrincipal,
        terms: list[str],
        subject_ref: str | None,
        task_id: UUID | None = None,
    ) -> tuple[list[ContextItem], list[ContextItem]]:
        found: list[Memory] = []
        scopes: list[tuple[MemoryCategory, str | None]] = []
        if terms:  # a greeting asks for nothing about the company
            scopes.append((MemoryCategory.BUSINESS, None))
        if subject_ref is not None:
            scopes.append((MemoryCategory.CUSTOMER, subject_ref))
        if task_id is not None:
            scopes.append((MemoryCategory.TASK, f"task:{task_id}"))  # this task's own progress
        query = _any_of(terms) if terms else None
        for category, subject in scopes:
            found += self._memories.search_memories(
                principal, category, subject, query, LIMITS["facts"]
            )
        found.sort(key=lambda m: m.verification.value != "verified")  # verified first, stable
        sources = {s for m in found if (s := _source_id(m.source_ref)) is not None}
        titles = self._knowledge.source_titles(principal, sorted(sources)) if sources else {}
        facts = [
            self._memory_item(m, "verified_fact", titles)
            for m in found
            if m.verification.value == "verified"
        ]
        claims = [
            self._memory_item(m, "unverified_claim", titles)
            for m in found
            if m.verification.value != "verified"
        ]
        return facts, claims

    def _conflicts(
        self, principal: TenantPrincipal, subject_ref: str | None
    ) -> list[ContextConflict]:
        pairs = self._memories.list_conflicts(principal, MemoryCategory.BUSINESS, None, 5)
        if subject_ref is not None:
            pairs += self._memories.list_conflicts(
                principal, MemoryCategory.CUSTOMER, subject_ref, 5
            )
        return [
            ContextConflict(
                verified_ref=f"memory:{verified.id}",
                claim_ref=f"memory:{claim.id}",
                summary=_trim(f"verified: {verified.content} | unverified: {claim.content}", 300),
            )
            for claim, verified in pairs  # the repository returns (claim, established)
        ]

    def _work(self, principal: TenantPrincipal, task_id: UUID) -> list[ContextItem]:
        """Layer C: where this execution stands, from the authoritative task records (the handover
        is a checkpoint over them, never a replacement). Only this tenant's records are read."""
        if self._tasks is None:
            return []
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            return []
        items: list[ContextItem] = []
        if self._handovers is not None:
            note = self._handovers.latest(principal, task_id)
            if note is not None:
                items.append(
                    ContextItem(
                        kind="handover", ref=f"handover:{note.seq}", trust="working_record",
                        text=_trim(render(note.state)), timestamp=note.created_at,
                        source_ref=_origin(task, note.agent_id, note.agent_version),
                    )
                )  # fmt: skip
        done = [
            s
            for s in self._tasks.list_steps(principal, task_id)
            if s.status.value == "completed" and s.output is not None
        ]
        for step in done[-STEP_RESULTS:]:
            items.append(
                ContextItem(
                    kind="step", ref=f"step:{step.id}", trust="tool_result",
                    text=_trim(redact(json.dumps(step.output, sort_keys=True, default=str))),
                    timestamp=step.completed_at or step.created_at, title=step.title,
                    source_ref=f"task:{task.id}",
                )
            )  # fmt: skip
        children = self._tasks.list_tasks(
            principal,
            status=TaskStatus.COMPLETED,
            agent_id=None,
            parent_task_id=task.id,
            limit=CHILD_RESULTS,
        )
        for child in children:
            if child.output is None:
                continue
            items.append(
                ContextItem(
                    kind="child_task", ref=f"task:{child.id}", trust="agent_result",
                    text=_trim(redact(f"{child.title}: " + json.dumps(child.output, sort_keys=True, default=str))),
                    timestamp=child.completed_at or child.updated_at, title=child.title,
                    source_ref=_origin(child, child.agent_id, child.agent_version),  # ITS identity, not the parent's
                )
            )  # fmt: skip
        return items

    def _history(
        self,
        principal: TenantPrincipal,
        subject_ref: str | None,
        conversation_id: UUID | None,
        task_id: UUID | None,
    ) -> list[ContextItem]:
        items: list[ContextItem] = []
        if conversation_id is not None:
            for message in self._memories.recent_messages(principal, conversation_id, 5, None):
                items.append(
                    ContextItem(
                        kind="message", ref=f"message:{message.id}", trust="customer_content",
                        text=_trim(message.content), timestamp=message.created_at,
                    )
                )  # fmt: skip
        if self._tasks is not None and subject_ref is not None:
            recent = self._tasks.list_tasks(
                principal, status=None, agent_id=None, parent_task_id=None, limit=50
            )
            for task in [t for t in recent if t.subject_ref == subject_ref and t.id != task_id][:3]:
                note = f"{task.title} [{task.status.value}" + (
                    f", {task.error_code}]" if task.error_code else "]"
                )
                items.append(
                    ContextItem(
                        kind="task", ref=f"task:{task.id}", trust="system_record",
                        text=_trim(note), timestamp=task.updated_at,
                    )
                )  # fmt: skip
        return items
