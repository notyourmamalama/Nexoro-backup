# ruff: noqa: E501
"""S4-T12 safety rails for the ONE live run, installed into the dev stack process only when asked
(``NEXORO_S4T12_GUARD=<log file>`` at ``tools/dev_stack.py`` start). Nothing in ``app/`` changes.

Two guards, one shared state, one JSON-lines log (no keys, no addresses of third parties, no bodies):

* ``GuardedTransport`` wraps the Agent Identity HTTP transport. It allows ONLY read requests to the mailbox
  list, the ``mail.received`` events and a thread read with ``mark_read=false`` (at most ``MAX_GETS`` in
  total) and ONE ``POST .../mail/drafts``. Every other method or path (send, delete, patch, put, a second
  draft, a 15th read) trips the guard, and a tripped guard refuses EVERY later request.
* ``TokenGuard`` wraps the NVIDIA provider: at most ``MAX_CALLS`` inferences, and before each one the
  remaining output allowance (``OUTPUT_CEILING`` minus the output tokens already reported) must cover that
  request's ``max_tokens``. The first real provider error trips it: no later inference, no retry."""

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.connectors.http import HttpResponse, HttpTransport, UrllibTransport
from app.connectors.provider import ProviderError
from app.llm.contracts import ModelError, ModelProvider, ModelRequest, ModelResponse

MAX_GETS = 14  # 1 list + 3 event pages + 10 thread reads: the sync's own structural maximum
MAX_DRAFT_POSTS = 1
MAX_CALLS = 3  # absolute: the draft step's three turns
OUTPUT_CEILING = 3_000  # output tokens across the whole run
HOST = "https://api.agent-identity.dev/v1"
_GET_OK = re.compile(
    r"^/(identities/[^/]+/mail/messages|events|identities/[^/]+/mail/threads/[^/]+)$"
)
_POST_OK = re.compile(r"^/identities/[^/]+/mail/drafts$")
_STATE_KEYS = {
    "read",
    "is_read",
    "unread",
    "seen",
    "labels",
    "status",
    "folder",
    "direction",
    "archived",
    "starred",
    "deleted",
}


class Guard:
    """Shared by both guards (the API and the worker run in one process). Thread-safe."""

    def __init__(self, log: Path) -> None:
        self.log, self.lock = log, threading.Lock()
        self.gets = self.posts = self.calls = self.output_tokens = 0
        self.tripped: str | None = None

    def record(self, **row: Any) -> None:
        row["t"] = time.time()
        with self.lock, self.log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")

    def trip(self, why: str) -> None:
        self.tripped = self.tripped or why
        self.record(kind="trip", why=why)


class GuardedTransport:
    def __init__(self, inner: HttpTransport, guard: Guard) -> None:
        self._inner, self._guard = inner, guard

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        form: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        g = self._guard
        path = url[len(HOST) :] if url.startswith(HOST + "/") else None
        with g.lock:
            if g.tripped:
                why = "refused_after_trip"
            elif path is None or form is not None:
                why = "host_or_form"
            elif method == "GET" and _GET_OK.match(path):
                why = "get_limit" if g.gets >= MAX_GETS else ""
                if (
                    not why
                    and "/threads/" in path
                    and str((params or {}).get("mark_read")) != "false"
                ):
                    why = "thread_read_would_mark_read"
                g.gets += 0 if why else 1
            elif method == "POST" and _POST_OK.match(path):
                why = "second_draft" if g.posts >= MAX_DRAFT_POSTS else ""
                g.posts += 0 if why else 1
            else:
                why = "method_or_path_not_allowed"
        if why:
            g.trip(f"{why}: {method} {path.split('/')[-1] if path else 'other-host'}")
            raise ProviderError("forbidden")  # a definite refusal: no request left this process
        started = time.monotonic()
        response = self._inner.request(
            method, url, headers=headers, params=params, form=form, body=body, timeout=timeout
        )
        row: dict[str, Any] = {
            "kind": "http",
            "method": method,
            "path": re.sub(r"/identities/[^/]+", "/identities/{inbox}", path or ""),
            "status": response.status,
            "ms": int((time.monotonic() - started) * 1000),
        }
        if (
            method == "POST" and body is not None
        ):  # the request AS SENT: recipient, reply target, subject, body fingerprint
            sent = json.loads(body)
            row["sent"] = {
                "to": sent.get("to"),
                "subject": sent.get("subject"),
                "in_reply_to_message_id": sent.get("in_reply_to_message_id"),
                "text_sha256": hashlib.sha256(str(sent.get("text", "")).encode()).hexdigest(),
                "text_len": len(str(sent.get("text", ""))),
                "keys": sorted(sent),
            }
        g.record(**row)
        if method == "GET" and path and ("/threads/" in path or path.endswith("/mail/messages")):
            try:
                data = json.loads(response.body)
            except ValueError:
                data = {}
            listing = path.endswith("/mail/messages")
            items = (
                data.get("items" if listing else "messages", []) if isinstance(data, dict) else []
            )
            seen = [
                {
                    "id": m.get("id"),
                    **{
                        k: v
                        for k, v in m.items()
                        if k in _STATE_KEYS and isinstance(v, bool | str | list)
                    },
                }
                for m in items
                if isinstance(m, dict)
            ]
            g.record(kind="list_state" if listing else "thread_state", messages=seen)
        return response


class TokenGuard:
    def __init__(self, inner: ModelProvider, guard: Guard) -> None:
        self._inner, self._guard = inner, guard
        self.name = getattr(inner, "name", "nvidia")

    def complete(self, request: ModelRequest) -> ModelResponse:
        g = self._guard
        with g.lock:
            if g.tripped:
                why = "refused_after_trip"
            elif g.calls >= MAX_CALLS:
                why = "call_limit"
            elif g.output_tokens + request.max_tokens > OUTPUT_CEILING:
                why = "output_allowance_insufficient"
            else:
                why = ""
                g.calls += 1
        if why:
            g.trip(f"{why}: inference")
            raise ModelError("s4t12_halted")  # not retryable: the task fails, nothing else is sent
        started = time.monotonic()
        try:
            response = self._inner.complete(request)
        except ModelError as error:
            g.trip(f"provider_error: {error.code}")  # the first real failure ends the run: no retry
            g.record(kind="model", n=g.calls, error=error.code)
            raise
        with g.lock:
            g.output_tokens += response.usage.output_tokens
        g.record(
            kind="model",
            n=g.calls,
            model=response.model,
            max_tokens=request.max_tokens,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            stop=response.stop_reason,
            tool_uses=[u.name for u in response.tool_uses],
            ms=int((time.monotonic() - started) * 1000),
            output_total=g.output_tokens,
        )
        if g.output_tokens > OUTPUT_CEILING:
            g.trip("output_ceiling_exceeded")
        return response


def install(log: Path) -> Guard:
    """Patch the two construction points BEFORE the production composition builds its providers."""
    from app.connectors import agentidentity
    from app.llm import config

    global MAX_GETS, MAX_DRAFT_POSTS, MAX_CALLS, OUTPUT_CEILING  # noqa: PLW0603 - a run sets its own limits
    MAX_CALLS = int(os.environ.get("NEXORO_S4T12_MAX_CALLS", MAX_CALLS))
    OUTPUT_CEILING = int(os.environ.get("NEXORO_S4T12_OUTPUT_CEILING", OUTPUT_CEILING))
    MAX_GETS = int(os.environ.get("NEXORO_S4T12_MAX_GETS", MAX_GETS))
    MAX_DRAFT_POSTS = int(os.environ.get("NEXORO_S4T12_MAX_DRAFT_POSTS", MAX_DRAFT_POSTS))
    guard = Guard(log)
    setattr(  # noqa: B010 - rebinding a module name on purpose
        agentidentity, "UrllibTransport", lambda: GuardedTransport(UrllibTransport(), guard)
    )
    real_nim = config.SUPPORTED_PROVIDERS["nvidia"]
    config.SUPPORTED_PROVIDERS["nvidia"] = lambda key: TokenGuard(real_nim(key), guard)
    guard.record(
        kind="installed",
        max_posts=MAX_DRAFT_POSTS,
        max_gets=MAX_GETS,
        max_calls=MAX_CALLS,
        output_ceiling=OUTPUT_CEILING,
    )
    return guard
