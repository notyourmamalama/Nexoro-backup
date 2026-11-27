"""The read-only build diagnosis (offline: the three provider reads are faked)."""

import app.sandbox.template_diag as diag
from app.sandbox.template_diag import BuildRef, Entry, Port, Status

KEY = "e2b_secret_key_value"
OLD = BuildRef("old-build", "error", "2026-11-22T14:39:38")
NEW = BuildRef("new-build", "building", "2026-11-22T20:50:00")


def entry(i: int, step: str, message: str) -> Entry:
    return Entry(f"t{i}", "error", step, message)


def port(per_build: dict[str, Status | Exception], *, builds: list[BuildRef] | None = None) -> Port:
    def status(_: str, build_id: str, offset: int) -> Status:
        found = per_build[build_id]
        if isinstance(found, Exception):
            raise found
        return Status(found.status, found.reason, found.step, found.entries[offset : offset + 2])

    return Port(lambda _: "tpl", lambda _: [OLD, NEW] if builds is None else builds, status)


def failed(entries: list[Entry]) -> Status:
    return Status("error", "failed to run command: exit status 1", "1", entries)


def test_every_build_is_reported_newest_first_each_with_its_own_status_step_and_logs() -> None:
    old = failed([entry(0, "0", "apt ok"), entry(1, "1", "name resolution"), entry(2, "1", "pip")])
    new = Status("building", "", "", [entry(0, "3", "playwright downloading")])
    text = "\n".join(diag.report(port({"old-build": old, "new-build": new}), "n", KEY))
    assert "builds: 2" in text and "=== build 1 of 2: new-build" in text
    assert "=== build 2 of 2: old-build" in text
    assert text.index("new-build") < text.index("old-build")  # newest first
    assert "status: building" in text and "playwright downloading" in text
    assert "status: error" in text and "failing step: 1" in text
    assert "reason: failed to run command: exit status 1" in text
    assert (
        "name resolution" in text and "pip" in text and "apt ok" not in text
    )  # failing step's lines
    assert "2 of 3 entries" in text and "1 of 1 entries" in text  # paged through all entries


def test_one_unreadable_build_does_not_hide_the_others() -> None:
    old = failed([entry(0, "1", "pip failed")])
    text = "\n".join(
        diag.report(port({"old-build": old, "new-build": RuntimeError("HTTP 500")}), "n", KEY)
    )
    assert "new-build" in text and "status unavailable: RuntimeError: HTTP 500" in text
    assert "pip failed" in text


def test_a_secret_in_a_log_line_is_redacted() -> None:
    only = [OLD]
    text = "\n".join(
        diag.report(
            port({"old-build": failed([entry(0, "1", f"token {KEY} leaked")])}, builds=only),
            "n",
            KEY,
        )
    )
    assert KEY not in text and "[redacted]" in text


def test_unknown_name_or_no_builds_is_reported_not_invented() -> None:
    unknown = Port(lambda _: None, lambda _: [], lambda *_: failed([]))
    assert "nothing to recover" in diag.report(unknown, "n", KEY)[0]
    assert "no builds" in diag.report(port({}, builds=[]), "n", KEY)[0]
