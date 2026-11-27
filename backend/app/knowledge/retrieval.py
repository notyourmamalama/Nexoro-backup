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
import re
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


_WORD = re.compile(r"[a-z0-9]{4,}")


def _terms(query: str, limit: int = 6) -> list[str]:
    """Distinctive words (4+ chars, first ``limit``) searched one by one: the stores AND every word
    of a query, which would find nothing for a task title. shortcut: no ranking across terms; hybrid
    ranking belongs behind ``SectionSearch`` when needed."""
    return list(dict.fromkeys(_WORD.findall(query.lower())))[:limit]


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
        facts, claims = self._memory_items(principal, text, subject_ref, task_id)
        work = self._work(principal, task_id) if task_id is not None else []
        history = self._history(principal, subject_ref, conversation_id, task_id)
        hits: dict[UUID, tuple[Section, Source]] = {}
        for term in _terms(text):
            for section, source in self._knowledge.search_sections(
                principal, term, LIMITS["documents"]
            ):
                hits.setdefault(section.id, (section, source))
        documents = [
            ContextItem(
                kind="document",
                ref=f"knowledge:{source.id}:{section.seq}",
                trust="untrusted_document",
                text=_trim(section.text),
                timestamp=source.updated_at,
                source_ref=f"knowledge:{source.id}:v{section.version}#{section.id}",
                title=source.title,
            )
            for section, source in list(hits.values())[: LIMITS["documents"]]
        ]
        conflicts = self._conflicts(principal, subject_ref)
        used = 0
        omitted = 0
        kept: dict[str, list[ContextItem]] = {}
        # priority: verified facts, then claims, history, documents; each keeps its own cap first
        for name, items in (
            ("facts", facts),
            ("unverified", claims),
            ("work", work),
            ("history", history),
            ("documents", documents),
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
    def _memory_item(memory: Memory, trust: Trust) -> ContextItem:
        return ContextItem(
            kind="memory",
            ref=f"memory:{memory.id}",
            trust=trust,
            text=_trim(memory.content),
            timestamp=memory.updated_at,
            source_ref=memory.source_ref,
        )

    def _memory_items(
        self,
        principal: TenantPrincipal,
        query: str,
        subject_ref: str | None,
        task_id: UUID | None = None,
    ) -> tuple[list[ContextItem], list[ContextItem]]:
        found: list[Memory] = []
        scopes: list[tuple[MemoryCategory, str | None]] = [(MemoryCategory.BUSINESS, None)]
        if subject_ref is not None:
            scopes.append((MemoryCategory.CUSTOMER, subject_ref))
        if task_id is not None:
            scopes.append((MemoryCategory.TASK, f"task:{task_id}"))  # this task's own progress
        for category, subject in scopes:
            terms: list[str | None] = [*_terms(query)] or [None]
            for term in terms:
                for m in self._memories.search_memories(
                    principal, category, subject, term, LIMITS["facts"]
                ):
                    if all(m.id != f.id for f in found):
                        found.append(m)
        found.sort(key=lambda m: m.verification.value != "verified")  # verified first, stable
        facts = [
            self._memory_item(m, "verified_fact")
            for m in found
            if m.verification.value == "verified"
        ]
        claims = [
            self._memory_item(m, "unverified_claim")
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
