# ruff: noqa: E501
"""Read-only diagnosis of a template build that already ran (Stage 3 M2, S5). It starts NOTHING: it asks the
provider three read questions (what template id is behind this name, which builds does it have, what does
the newest failed build's status and log say) and prints the failing step, the reason and the log lines.
Needs only ``NEXORO_E2B_API_KEY`` (never printed; any log line containing it is redacted). Build ids are
not stored by Nexoro (``template.build`` prints them only on success), so they are recovered from the name.

    python -m app.sandbox.template_diag nexoro-browser
"""

import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TextIO


@dataclass(frozen=True)
class BuildRef:
    build_id: str
    status: str
    created: str


@dataclass(frozen=True)
class Entry:
    time: str
    level: str
    step: str
    message: str


@dataclass(frozen=True)
class Status:
    status: str
    reason: str
    step: str
    entries: list[Entry]


@dataclass(frozen=True)
class Port:  # the three provider reads, so the report logic is testable without a provider
    template_id: Callable[[str], str | None]
    builds: Callable[[str], list[BuildRef]]
    status: Callable[[str, str, int], Status]


def report(port: Port, name: str, secret: str, *, tail: int = 80) -> list[str]:
    def clean(text: str) -> str:
        return text.replace(secret, "[redacted]") if secret else text

    template_id = port.template_id(name)
    if template_id is None:
        return [
            f"no template is registered under {name!r}: nothing to recover (the build left no record)"
        ]
    builds = sorted(port.builds(template_id), key=lambda b: b.created, reverse=True)
    if not builds:
        return [f"template {template_id} has no builds"]
    lines = [f"template {template_id}  builds: {len(builds)}"]
    for number, build in enumerate(builds, 1):  # EVERY build, newest first
        lines.append(f"=== build {number} of {len(builds)}: {build.build_id}")
        try:
            first = port.status(template_id, build.build_id, 0)
            entries = list(first.entries)
            while page := port.status(template_id, build.build_id, len(entries)):
                if not page.entries:  # the endpoint returns at most 100 entries per call
                    break
                entries += page.entries
        except Exception as exc:  # one unreadable build must not hide the others
            lines.append(f"status unavailable: {type(exc).__name__}: {exc}")
            continue
        lines += [
            f"status: {first.status}  created: {build.created}",
            f"reason: {first.reason or '(none given)'}",
            f"failing step: {first.step or '(none given)'}",
        ]
        shown = [e for e in entries if first.step and e.step == first.step][-tail:] or entries[
            -tail:
        ]
        lines.append(f"--- log ({len(shown)} of {len(entries)} entries) ---")
        lines += [f"{e.time} {e.level} [{e.step or '-'}] {e.message}" for e in shown]
    return [clean(line) for line in lines]


def sdk_port(api_key: str) -> Port:
    from e2b.api.client.api.templates import (
        get_templates_aliases_alias,
        get_templates_template_id,
        get_templates_template_id_builds_build_id_status,
    )
    from e2b.api.client.models import TemplateBuildInfo
    from e2b.api.client_sync import get_api_client
    from e2b.connection_config import ConnectionConfig

    client = get_api_client(
        ConnectionConfig(
            api_key=api_key, domain="e2b.app", api_url="https://api.e2b.app", debug=False
        )
    )

    def template_id(name: str) -> str | None:
        res = get_templates_aliases_alias.sync_detailed(alias=name, client=client)
        return None if res.status_code == 404 else getattr(res.parsed, "template_id", None)

    def builds(tid: str) -> list[BuildRef]:
        parsed = get_templates_template_id.sync_detailed(tid, client=client).parsed
        return [
            BuildRef(str(b.build_id), b.status.value, b.created_at.isoformat())
            for b in getattr(parsed, "builds", [])
        ]

    def status(tid: str, build_id: str, offset: int) -> Status:
        res = get_templates_template_id_builds_build_id_status.sync_detailed(
            tid, build_id, client=client, logs_offset=offset
        )
        s = res.parsed
        if res.status_code >= 300 or not isinstance(s, TemplateBuildInfo):
            raise RuntimeError(f"build status request failed (HTTP {res.status_code})")
        reason = getattr(s, "reason", None)
        return Status(
            s.status.value,
            getattr(reason, "message", "") or "",
            str(getattr(reason, "step", "") or ""),
            [
                Entry(e.timestamp.isoformat(), str(e.level.value), str(e.step or ""), e.message)
                for e in s.log_entries
            ],
        )

    return Port(template_id, builds, status)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # all control characters except tab and newline


def emit(lines: Iterable[str], stream: TextIO) -> None:
    """Write lines to a stream that may not encode every character (a Windows console is cp1252 and the
    build log carries progress glyphs): unprintable characters are escaped, never raised. Control characters
    (carriage returns of progress bars, ANSI escapes from provider-supplied log text) are escaped too, so a
    log line cannot rewrite the console."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    for line in lines:
        safe = _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", line)
        stream.write(safe.encode(encoding, "backslashreplace").decode(encoding) + "\n")


if __name__ == "__main__":
    from app.sandbox.live_gate import api_key_shape_ok

    key = os.environ.get("NEXORO_E2B_API_KEY", "").strip()
    if not key:
        print("refused: NEXORO_E2B_API_KEY is not set")  # noqa: T201
        raise SystemExit(2)
    if not api_key_shape_ok(key):
        print("refused: NEXORO_E2B_API_KEY is not shaped like a key (never shown)")  # noqa: T201
        raise SystemExit(2)
    try:
        lines = report(sdk_port(key), sys.argv[1] if len(sys.argv) > 1 else "nexoro-browser", key)
        emit(lines, sys.stdout)
    except (
        Exception
    ) as failed:  # no traceback: an HTTP library can quote a header value, which is the key
        print(
            f"diagnostic failed: {type(failed).__name__}: {str(failed).replace(key, '[redacted]')[:300]}"
        )  # noqa: T201
        raise SystemExit(1) from None
