"""Execution telemetry: spans, metrics and structured logs, vendor-neutral and safe by construction.

Reuse decision (recorded because it is a standing rule): the standard is OpenTelemetry, through its
API package ``opentelemetry-api``. It is Apache-2.0, maintained by the CNCF project, has a single
dependency (``typing-extensions``) and is ALREADY a locked runtime dependency of FastAPI, so no
dependency is added. The API alone is a no-op: nothing is exported, stored or sent anywhere until a
deployer installs the OpenTelemetry SDK and an exporter (OTLP to Grafana, Hermes, a vendor, or none)
and configures it. Exporters and storage backends are therefore replaceable and none is required.
Nexoro's own durable execution history lives in PostgreSQL (tasks, steps, events, executions,
approvals, evaluations); telemetry is a second, optional, redacted view of the same lifecycle.

Safety. Every attribute passes ``safe_attributes``: only allow-listed keys, only short plain values.
There is no way to attach a payload, a message body, a token or a free-text field: those keys are
simply not allowed, and values that are not identifiers, enums or numbers are dropped. Metric labels
use a smaller, low-cardinality allow-list (no ids).

Usage::

    with telemetry.span("nexoro.step.run", task_id=task.id) as sp:
        ...
        sp.set("outcome", "completed")
    telemetry.count("nexoro.tool.invocations", tool_id="gmail.search_messages", outcome="succeeded")
"""

import logging
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Protocol
from uuid import UUID

logger = logging.getLogger("nexoro.telemetry")

# Correlation identifiers and fixed enums: the only things a span or log may carry.
SPAN_KEYS = frozenset(
    {
        "tenant_id", "task_id", "agent_id", "step_id", "step_order", "execution_id",
        "approval_id", "connection_id", "skill_id", "skill_version", "tool_id", "tool_version",
        "attempt", "worker", "outcome", "status", "error_code", "risk", "decision", "origin",
        "verdict", "profile", "kind", "retryable",
    }
)  # fmt: skip
# Metric labels: bounded sets only. Ids are never labels (unbounded cardinality).
METRIC_KEYS = frozenset(
    {
        "outcome",
        "status",
        "error_code",
        "tool_id",
        "risk",
        "decision",
        "origin",
        "verdict",
        "profile",
        "kind",
    }
)
_PLAIN = re.compile(r"^[A-Za-z0-9._:@-]{0,128}$")


def safe_attributes(
    attrs: Mapping[str, Any], allowed: frozenset[str] = SPAN_KEYS
) -> dict[str, Any]:
    """Keep allow-listed keys with short plain values (ids, enums, numbers); drop the rest."""
    out: dict[str, Any] = {}
    for key, value in attrs.items():
        if key not in allowed or value is None:
            continue
        if isinstance(value, UUID):
            value = str(value)
        elif hasattr(value, "value") and isinstance(value.value, str):  # an Enum
            value = value.value
        if isinstance(value, bool | int | float):
            out[key] = value
        elif isinstance(value, str) and _PLAIN.fullmatch(value):
            out[key] = value
    return out


class SpanHandle(Protocol):
    def set(self, key: str, value: Any) -> None: ...

    def error(self, code: str) -> None: ...


class TelemetryBackend(Protocol):
    def span(self, name: str, attrs: Mapping[str, Any]) -> AbstractContextManager[SpanHandle]: ...

    def counter(self, name: str, value: float, attrs: Mapping[str, Any]) -> None: ...

    def histogram(self, name: str, value: float, attrs: Mapping[str, Any]) -> None: ...


class _NullSpan:
    def set(self, key: str, value: Any) -> None:
        return None

    def error(self, code: str) -> None:
        return None


class NullBackend:
    @contextmanager
    def span(self, name: str, attrs: Mapping[str, Any]) -> Iterator[SpanHandle]:
        yield _NullSpan()

    def counter(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        return None

    def histogram(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        return None


class OtelBackend:
    """OpenTelemetry API instrumentation. Without a configured SDK this does nothing; with one, the
    deployer's exporters receive the redacted spans and metrics. Parent/child relations between the
    task, step and tool spans come from the OpenTelemetry context, not from Nexoro code."""

    def __init__(self) -> None:
        from opentelemetry import metrics, trace

        self._trace = trace
        self._tracer = trace.get_tracer("nexoro")
        self._meter = metrics.get_meter("nexoro")
        self._counters: dict[str, Any] = {}
        self._histograms: dict[str, Any] = {}
        self._lock = threading.Lock()

    @contextmanager
    def span(self, name: str, attrs: Mapping[str, Any]) -> Iterator[SpanHandle]:
        with self._tracer.start_as_current_span(name, attributes=dict(attrs)) as raw:
            trace = self._trace

            class _Handle:
                def set(self, key: str, value: Any) -> None:
                    raw.set_attribute(key, value)

                def error(self, code: str) -> None:
                    raw.set_attribute("error_code", code)
                    raw.set_status(trace.Status(trace.StatusCode.ERROR))

            yield _Handle()

    def counter(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        with self._lock:
            counter = self._counters.get(name) or self._counters.setdefault(
                name, self._meter.create_counter(name)
            )
        counter.add(value, dict(attrs))

    def histogram(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        with self._lock:
            histogram = self._histograms.get(name) or self._histograms.setdefault(
                name, self._meter.create_histogram(name, unit="ms")
            )
        histogram.record(value, dict(attrs))


class RecordedSpan:
    def __init__(self, name: str, attrs: dict[str, Any], parent: "RecordedSpan | None") -> None:
        self.name, self.attrs, self.parent = name, attrs, parent
        self.error_code: str | None = None

    def set(self, key: str, value: Any) -> None:
        self.attrs.update(safe_attributes({key: value}))

    def error(self, code: str) -> None:
        self.error_code = code


class RecordingBackend:
    """Keeps everything it is given, for tests and for an in-process local view. Thread-safe; the
    parent of a span is the span open in the same thread, like an OpenTelemetry context."""

    def __init__(self) -> None:
        self.spans: list[RecordedSpan] = []
        self.counters: list[tuple[str, float, dict[str, Any]]] = []
        self.histograms: list[tuple[str, float, dict[str, Any]]] = []
        self._local = threading.local()
        self._lock = threading.Lock()

    @contextmanager
    def span(self, name: str, attrs: Mapping[str, Any]) -> Iterator[SpanHandle]:
        stack: list[RecordedSpan] = getattr(self._local, "stack", None) or []
        self._local.stack = stack
        recorded = RecordedSpan(name, dict(attrs), stack[-1] if stack else None)
        with self._lock:
            self.spans.append(recorded)
        stack.append(recorded)
        try:
            yield recorded
        except BaseException:
            recorded.error_code = recorded.error_code or "exception"
            raise
        finally:
            stack.pop()

    def counter(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        with self._lock:
            self.counters.append((name, value, dict(attrs)))

    def histogram(self, name: str, value: float, attrs: Mapping[str, Any]) -> None:
        with self._lock:
            self.histograms.append((name, value, dict(attrs)))


def _default() -> TelemetryBackend:
    try:
        return OtelBackend()
    except ImportError:  # the API package is absent: telemetry is simply off
        return NullBackend()


_backend: TelemetryBackend = _default()


def set_backend(backend: TelemetryBackend) -> TelemetryBackend:
    """Replace the backend (tests, or a deployment that wants another one); returns the old one."""
    global _backend
    previous, _backend = _backend, backend
    return previous


def span(name: str, **attrs: Any) -> AbstractContextManager[SpanHandle]:
    return _backend.span(name, safe_attributes(attrs))


def count(name: str, value: float = 1, **attrs: Any) -> None:
    _backend.counter(name, value, safe_attributes(attrs, METRIC_KEYS))


def observe(name: str, value: float, **attrs: Any) -> None:
    _backend.histogram(name, value, safe_attributes(attrs, METRIC_KEYS))


def log(event: str, **attrs: Any) -> None:
    """A structured log line with the same redaction: the event name and safe ids only."""
    logger.info("%s %s", event, safe_attributes(attrs))
