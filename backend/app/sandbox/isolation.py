"""Isolation levels and the fail-closed rule (Stage 3 M1).

A workload REQUIRES a level; a backend PROVIDES one. The sandbox manager refuses a backend that
provides less than the workload requires. There is no fallback to a weaker level: the refusal is a
fixed, retryable error, and nothing is provisioned. An unknown level, on either side, never passes.

``logical`` is today's in-process boundary. The others are what a real backend must declare:
``container`` (shared host kernel), ``userspace_kernel`` (gVisor class) and ``microvm`` (a guest
kernel per workload: Firecracker, Kata, a VM)."""

from collections.abc import Iterable
from typing import Literal, get_args

IsolationLevel = Literal["logical", "container", "userspace_kernel", "microvm"]
_RANK = {name: i for i, name in enumerate(get_args(IsolationLevel))}


def meets(actual: str, required: str) -> bool:
    return _RANK.get(required, -1) >= 0 and _RANK.get(actual, -1) >= _RANK[required]


def strongest(levels: Iterable[str]) -> str:
    """The most demanding level among ``levels`` (an unknown one counts as the strongest, so it
    can only ever be refused); ``logical`` when there are none."""
    found = list(levels)
    if any(level not in _RANK for level in found):
        return "unknown"
    return max(found, key=_RANK.__getitem__, default="logical")


class IsolationUnavailableError(Exception):
    """The backend cannot provide the isolation this workload requires. Nothing was provisioned."""

    def __init__(self, required: str, actual: str) -> None:
        super().__init__("isolation_unavailable")
        self.required = required
        self.actual = actual
