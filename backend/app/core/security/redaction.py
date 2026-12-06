"""Log redaction (SEC-C4): credentials never reach a log line.

``redact_text`` scrubs ``Authorization``/cookie header values, bearer tokens, JWT-shaped strings and
``token=...``/``password=...`` style pairs from a string. ``RedactionFilter`` applies it to log
records. ``install_redaction()`` wires it in; call it once at startup AFTER the logging handlers
have been configured (it is safe to call again).

Design notes:
- Redaction errs on the side of hiding too much (a header value is hidden to the end of its line).
- It runs on the fully formatted message, so a secret hidden in a ``%s`` argument is caught. A
  record without secrets is left untouched (``uvicorn`` access records rely on their ``args``).
- Two layers: a record factory (covers every logger, message, arguments and exceptions) and a
  filter on the handlers that exist at install time (also covers ``extra=`` attributes).
- Known limit: a secret hidden in a non-string ``extra=`` attribute under an innocent name is not
  scrubbed. Do not log credentials; this is a safety net, not permission.
"""

import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

REDACTED = "[REDACTED]"
_UNFORMATTABLE = "[log message could not be formatted]"

# Header-like keys whose whole value is secret: ``Authorization: Bearer abc``, ``'cookie': 'a=b'``,
# ``(b'authorization', b'Bearer abc')``. The value runs to a quote or the end of the line.
_HEADER_VALUE = re.compile(
    r"(?P<key>\b(?:proxy-)?authorization|\b(?:set-)?cookie|\bx-api-key|\bx-auth-token)"
    r"(?P<sep>[\"']?\s*[:=,]\s*(?:b?[\"'])?)"
    r"(?P<value>[^\r\n\"']+)",
    re.IGNORECASE,
)
# ``Bearer <token>`` anywhere in free text.
_BEARER = re.compile(r"(?P<scheme>\bbearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
# JWT/JWS-shaped: a base64url header (``{"`` encodes to ``eyJ``) followed by one or two more
# dot-separated segments (the signature may be empty, as in an ``alg: none`` token).
_JWT = re.compile(r"\bey[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{2,}(?:\.[A-Za-z0-9_-]*)?")
# ``access_token=...``, ``"password": "..."``, ``?api_key=...``.
_SECRET_PAIR = re.compile(
    r"(?P<key>\b(?:access_token|refresh_token|id_token|token|jwt|api_key|apikey|password|passwd|"
    r"secret|client_secret)\b)(?P<sep>[\"']?\s*[:=]\s*[\"']?)(?P<value>[^\s,;\"'&}]+)",
    re.IGNORECASE,
)
# Supabase SSR cookie, wherever it shows up: ``sb-<ref>-auth-token(.0)=...``.
_SUPABASE_COOKIE = re.compile(r"\bsb-[A-Za-z0-9-]+-auth-token(?:\.\d+)?=[^\s;,\"']+", re.IGNORECASE)

# OAuth callback query values (``?code=...&state=...``): single use, still not for a log.
_OAUTH_QUERY = re.compile(r"(?P<key>[?&](?:code|state|session_state)=)[^&#\s\"']+", re.IGNORECASE)

_SENSITIVE_ATTRIBUTE = re.compile(
    r"authorization|cookie|token|secret|password|passwd|api_?key|jwt|credential", re.IGNORECASE
)
_STANDARD_RECORD_ATTRIBUTES = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


def redact_text(text: str) -> str:
    """Return ``text`` with credentials replaced by ``[REDACTED]``. Idempotent."""
    text = _HEADER_VALUE.sub(lambda m: f"{m['key']}{m['sep']}{REDACTED}", text)
    text = _SUPABASE_COOKIE.sub(REDACTED, text)
    text = _BEARER.sub(lambda m: f"{m['scheme']}{REDACTED}", text)
    text = _JWT.sub(REDACTED, text)
    text = _OAUTH_QUERY.sub(lambda m: f"{m['key']}{REDACTED}", text)
    return _SECRET_PAIR.sub(lambda m: f"{m['key']}{m['sep']}{REDACTED}", text)


def _redact_exception(record: logging.LogRecord) -> None:
    """Replace the exception and stack text with redacted text. Never raises."""
    if record.exc_info:
        try:
            formatted = logging.Formatter().formatException(record.exc_info)
        except Exception:
            formatted = "[exception could not be formatted]"
        clean = redact_text(formatted)
        if clean != formatted:
            record.exc_text = clean
            record.exc_info = None  # handlers must use only the redacted text
    elif record.exc_text:
        record.exc_text = redact_text(record.exc_text)
    if record.stack_info:
        record.stack_info = redact_text(record.stack_info)


def _redact_message(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:
        record.msg = _UNFORMATTABLE
        record.args = None
        return
    clean = redact_text(message)
    if clean == message:
        return  # nothing sensitive: leave msg and args exactly as they were
    # Try to keep the argument structure by scrubbing string arguments one by one.
    args = record.args
    if isinstance(args, tuple) and isinstance(record.msg, str):
        scrubbed = tuple(redact_text(a) if isinstance(a, str) else a for a in args)
        try:
            candidate = redact_text(record.msg) % scrubbed
        except Exception:
            candidate = None
        if candidate is not None and redact_text(candidate) == candidate:
            record.msg = redact_text(record.msg)
            record.args = scrubbed
            return
    record.msg = clean
    record.args = None


def _redact_attributes(record: logging.LogRecord) -> None:
    for name, value in list(record.__dict__.items()):
        if name in _STANDARD_RECORD_ATTRIBUTES:
            continue
        if _SENSITIVE_ATTRIBUTE.search(name):
            record.__dict__[name] = REDACTED
        elif isinstance(value, str):
            record.__dict__[name] = redact_text(value)


def scrub_record(record: logging.LogRecord) -> None:
    """Redact ``record`` in place (message, arguments, exception, stack and ``extra`` values)."""
    _redact_message(record)
    _redact_exception(record)
    _redact_attributes(record)


class RedactionFilter(logging.Filter):
    """Scrubs every record it sees and never drops one."""

    def filter(self, record: logging.LogRecord) -> bool:
        scrub_record(record)
        return True


class _RedactingRecordFactory:
    """A ``logging`` record factory that scrubs each record as it is created."""

    def __init__(self, inner: Callable[..., logging.LogRecord]) -> None:
        self.inner = inner

    def __call__(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record = self.inner(*args, **kwargs)
        _redact_message(record)
        _redact_exception(record)
        return record


_DEFAULT_LOGGERS = ("", "uvicorn", "uvicorn.error", "uvicorn.access")


def install_redaction(logger_names: Iterable[str] = _DEFAULT_LOGGERS) -> None:
    """Turn log redaction on for the whole process. Idempotent.

    Wraps the log record factory (every record, whichever logger made it) and adds a
    ``RedactionFilter`` to each handler currently attached to the named loggers (the root logger
    and ``uvicorn``'s by default). Call it again after adding handlers later.
    """
    if not isinstance(logging.getLogRecordFactory(), _RedactingRecordFactory):
        logging.setLogRecordFactory(_RedactingRecordFactory(logging.getLogRecordFactory()))
    for name in logger_names:
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, RedactionFilter) for f in handler.filters):
                handler.addFilter(RedactionFilter())


def uninstall_redaction(logger_names: Iterable[str] = _DEFAULT_LOGGERS) -> None:
    """Undo ``install_redaction`` (used by tests; the API never needs it)."""
    factory = logging.getLogRecordFactory()
    if isinstance(factory, _RedactingRecordFactory):
        logging.setLogRecordFactory(factory.inner)
    for name in logger_names:
        for handler in logging.getLogger(name).handlers:
            for existing in [f for f in handler.filters if isinstance(f, RedactionFilter)]:
                handler.removeFilter(existing)
