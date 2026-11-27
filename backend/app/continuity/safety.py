# ruff: noqa: E501 - prose and SQL text
"""Keeps secrets out of persistent state. A small, deliberately conservative screen: it refuses text
that looks like a credential before it can be stored as a decision, a handover or a learning, and
redacts such text where stored tool output is shown in a context package. It is a guard against
accidents, not a substitute for never passing secrets to the agent."""

import re

_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),  # a JWT
    re.compile(r"\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)\s*[:=]\s*\S{6,}", re.IGNORECASE),
)  # fmt: skip
REDACTED = "[redacted]"


def looks_secret(text: str) -> bool:
    return any(p.search(text) for p in _PATTERNS)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def reject_secrets(text: str) -> str:
    if looks_secret(text):
        raise ValueError("looks like a credential or secret and cannot be stored")
    return text
