# ruff: noqa: E501, S101, S603, T201
"""LIVE validation of the E2B browser environment (Stage 3 M2, S5): TWO sandboxes, one after the other.

SKIPPED unless BOTH hold: pytest was given ``--run-e2b-live`` AND every precondition of
``app.sandbox.live_gate`` is met. It calls the real E2B service and can cost money. Set the variables in
the account owner's own shell (nothing here prints, logs or passes the key as an argument):

    NEXORO_E2B_API_KEY                the key (a SecretStr everywhere; never printed)
    NEXORO_E2B_TEMPLATE               the built template's name or id
    NEXORO_LIVE_E2B_APPROVED=yes      you accept calls to E2B
    NEXORO_LIVE_DEPS_APPROVED=yes     you approve Playwright and pydantic inside the template
    NEXORO_LIVE_CAP_SET_BY_OWNER=yes  you set a HARD spending limit on the E2B project (console: Limits).
                                      Nexoro cannot read or enforce it: this is your confirmation
    NEXORO_LIVE_SPEND_CAP_USD         must cover max-provisions x timeout x the published rate (+ build allowance)
    NEXORO_LIVE_MAX_PROVISIONS        2 or 3 (counted across runs in a fixed ledger file)
    NEXORO_LIVE_SANDBOX_TIMEOUT       90..600 seconds (default 300): the provider kills the sandbox then
    NEXORO_LIVE_TARGET_URL            the synthetic site ROOT (backend/sandbox_template/synthetic_site)
    NEXORO_LIVE_TARGET_OWNER_CONFIRMED=yes  you confirm that domain is Nexoro's own synthetic site

Run:  pytest tests/live/test_e2b_browser_live.py --run-e2b-live -s
Check readiness first:  python -m app.sandbox.live_gate [--check-target]

Every check is recorded as PASS (demonstrated live), FAIL (disproved live), INCONCLUSIVE (evidence
insufficient) or NOT_TESTED (not executed). Nothing mocked is ever recorded as a live result. The run stops
at the first security-relevant surprise, after destroying the sandbox."""

import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.sandbox.e2b_backend import (
    ACT_COMMAND,
    DRIVER_USER,
    E2BBackend,
    E2BSettings,
    EnvironmentFault,
)
from app.sandbox.environment import Environment, environment_key, issue
from app.sandbox.live_gate import (
    FIRST_ONLY_ENV,
    PLAN_SANDBOXES,
    Ledger,
    LiveConfig,
    LiveGateError,
    fetch_text,
    live_spec,
    planned_sandboxes,
    require,
    verify_target,
)

PLANNED = PLAN_SANDBOXES
GATE: LiveConfig | None
SKIP: str | None
try:
    PLANNED = planned_sandboxes(os.environ)
    GATE, SKIP = require(os.environ, sandboxes=PLANNED), None
except LiveGateError as refused:
    GATE, SKIP = None, f"live gate closed: {refused.code}"
FIRST_ONLY = PLANNED == 1
pytestmark = [pytest.mark.e2b_live, pytest.mark.skipif(SKIP is not None, reason=SKIP or "")]

TOOLS = ("browser.navigate", "browser.snapshot", "browser.click", "browser.type", "browser.back")
PROBE = r"""
import json, socket, ssl, sys
out = {}
def tcp(host, port, send=b"", sni=None):
    try:
        s = socket.create_connection((host, port), timeout=4)
        s.settimeout(4)
        if sni:
            s = ssl.create_default_context().wrap_socket(s, server_hostname=sni)
        if send:
            s.sendall(send)
        data = s.recv(64)
        out = {"connected": True, "bytes": len(data)}
        if sni:  # who answered: the (verified) certificate names and the first response line
            cert = s.getpeercert() or {}
            out["tls"] = {"san": [v for k, v in cert.get("subjectAltName", ())][:8], "version": s.version(), "first_line": data.split(b"\r\n")[0][:30].decode("latin1")}
        return out
    except Exception as e:
        return {"connected": False, "error": type(e).__name__}
req = b"GET / HTTP/1.0\r\nHost: x\r\n\r\n"
out["private_10"] = tcp("10.0.0.1", 80, req)
out["private_192"] = tcp("192.168.0.1", 80, req)
out["private_172"] = tcp("172.16.0.1", 80, req)
out["loopback_other_port"] = tcp("127.0.0.1", 65000, req)
out["metadata"] = tcp("169.254.169.254", 80, req)
out["dns_tcp_8888"] = tcp("8.8.8.8", 53, b"\x00\x1d\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03org\x00\x00\x01\x00\x01")
try:
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.settimeout(4)
    u.sendto(b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03org\x00\x00\x01\x00\x01", ("8.8.8.8", 53))
    out["dns_udp_8888"] = {"answered": len(u.recv(512)) > 0}
except Exception as e:
    out["dns_udp_8888"] = {"answered": False, "error": type(e).__name__}
try:
    socket.getaddrinfo("example.org", 443)
    out["resolve_unlisted"] = {"resolved": True}
except Exception as e:
    out["resolve_unlisted"] = {"resolved": False, "error": type(e).__name__}
try:
    socket.getaddrinfo(sys.argv[1], 443)
    out["resolve_allowed"] = {"resolved": True}
except Exception as e:
    out["resolve_allowed"] = {"resolved": False, "error": type(e).__name__}
out["public_ip_443"] = tcp("1.1.1.1", 443, req)
out["fronting_1111"] = tcp("1.1.1.1", 443, req, sni=sys.argv[1])
print(json.dumps(out))
"""
INSPECT = r"""
import glob, json, os, sys
needles = [a.encode() for a in sys.argv[1:] if a]
own = {os.getpid()}
pid = os.getpid()
while pid > 1:  # this process and everything that launched it (the shell, the provider's agent) are not "other processes"
    try:
        stat = open(f"/proc/{pid}/stat").read()
        pid = int(stat[stat.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        break
    own.add(pid)
chain = []  # the inspector's own launch chain: names of E2B_/NEXORO_ variables only, never values
for p in sorted(own):
    try:
        env = open(f"/proc/{p}/environ", "rb").read()
        comm = open(f"/proc/{p}/comm").read().strip()
    except OSError:
        continue
    chain.append({"pid": str(p), "comm": comm, "vars": sorted({v.split(b"=", 1)[0].decode("latin1") for v in env.split(b"\0") if v.startswith((b"E2B_", b"NEXORO_"))})})
hits, chrome, no_sandbox = [], [], False
for entry in filter(str.isdigit, os.listdir("/proc")):
    if int(entry) in own:
        continue
    try:
        cmd = open(f"/proc/{entry}/cmdline", "rb").read()
        env = open(f"/proc/{entry}/environ", "rb").read()
        comm = open(f"/proc/{entry}/comm").read().strip()
    except OSError:
        continue
    why = []
    if any(n in cmd for n in needles):
        why.append("key in command line")
    if any(n in env for n in needles):
        why.append("key in environment")
    names = sorted({v.split(b"=", 1)[0].decode("latin1") for v in env.split(b"\0") if v.startswith((b"E2B_", b"NEXORO_"))})
    if b"E2B_" in cmd:
        why.append("E2B_ text in command line")
    if why or names:
        hits.append({"pid": entry, "comm": comm, "why": why, "vars": names})
    if b"--type=renderer" in cmd:
        seccomp = [l for l in open(f"/proc/{entry}/status").read().splitlines() if l.startswith("Seccomp:")]
        chrome.append({"pid": entry, "seccomp": seccomp[0].split()[1] if seccomp else "?"})
    if b"chrome" in cmd and b"--no-sandbox" in cmd:
        no_sandbox = True
downloads = [p for root in ("/home", "/tmp", "/root", "/var") for p in glob.glob(root + "/**/file.zip", recursive=True)]
print(json.dumps({"hits": hits, "chain": chain, "config_present": os.path.exists("/etc/nexoro/env.json"), "renderers": chrome, "no_sandbox": no_sandbox, "downloaded": downloads}))
"""


BAD_STATUSES = ("FAIL", "ERROR", "TIMEOUT")  # a required check ending in one of these fails the run
INCOMPLETE = (
    *BAD_STATUSES,
    "NOT_TESTED",
    "RUNNING",
)  # ... and any of these means validation is not complete
EVENT_TYPES = (
    "STARTED", "COMPLETED", "FAILED", "TIMEOUT", "SKIPPED", "CLEANUP", "HEARTBEAT", "PROVIDER",
)  # fmt: skip
HEARTBEAT_SECONDS = 30.0
EVENT_CAP = 5000
# A value that follows one of these names is never kept, wherever it came from (an exception text, a page).
SENSITIVE = re.compile(
    r"(?i)\b(api[-_ ]?key|apikey|token|authorization|secret|password|passwd|credential)s?\b\s*[=:]\s*(?:(?:bearer|basic)\s+)?\S+"
)
BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+\S+")
COOKIE_LINE = re.compile(
    r"(?i)\b(?:set-)?cookies?\b\s*[=:]\s*[^\n]*"
)  # a whole header: every pair in it
REPORT_STATUSES = ("PASS", "FAIL", "ERROR", "TIMEOUT", "SKIPPED", "NOT_TESTED", "INCONCLUSIVE")


class Results:
    """Records every check as PASS / FAIL / ERROR / TIMEOUT / SKIPPED / NOT_TESTED (plus INCONCLUSIVE: evidence
    insufficient) and prints it as it happens. ``checks`` is the manifest of planned checks: each ends with
    exactly one status; ``rows`` is the evidence behind them."""

    def __init__(self) -> None:
        self.rows: list[dict[str, str]] = []
        self.checks: dict[str, dict[str, Any]] = {}
        self.current = ""  # the check whose rows are being recorded
        self.nonce = secrets.token_hex(
            8
        )  # this run's cookie value: ABSENT can only mean THIS cookie
        self.secrets: list[
            str
        ] = []  # values that must never reach a row (the API key, derived keys)
        self.run_id = uuid4().hex[:12]
        self.sandbox = ""  # the sandbox the next events belong to (set by Box.provision)
        self.events: list[dict[str, Any]] = []
        self.last_ok: dict[str, str] | None = None  # the last good event: shown beside any failure
        self.event_errors = 0
        self.lock = threading.RLock()  # the heartbeat thread and the run both write the same files

    def redact(self, text: str) -> str:
        for secret in self.secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        for pattern in (COOKIE_LINE, SENSITIVE, BEARER):
            text = pattern.sub("[redacted]", text)
        return text

    def events_path(self) -> Path:
        return Path(tempfile.gettempdir()) / f"nexoro-live-events-{self.run_id}.jsonl"

    def event(
        self,
        kind: str,
        check: str = "",
        *,
        seconds: float | None = None,
        outcome: str = "",
        detail: str = "",
    ) -> None:
        """One line of the run's timeline (append-only JSONL, one file per run, plus the report). It can never
        raise: a diagnostic failure must not hide the exception being diagnosed."""
        try:
            with self.lock:
                ev: dict[str, Any] = {
                    "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                    "run": self.run_id,
                    "sandbox": self.sandbox,
                    "check": check or self.current,
                    "type": kind,
                }
                if seconds is not None:
                    ev["seconds"] = round(seconds, 2)
                if outcome:
                    ev["outcome"] = self.redact(outcome)[:60]
                if detail:
                    ev["detail"] = self.redact(detail)[:300]
                if kind in ("FAILED", "TIMEOUT") and self.last_ok:
                    ev["after"] = dict(self.last_ok)  # what last went well before this
                if kind in ("COMPLETED", "PROVIDER") or (kind == "CLEANUP" and outcome != "failed"):
                    self.last_ok = {k: str(ev[k]) for k in ("ts", "check", "type", "sandbox")}
                self.events.append(ev)
                del self.events[:-EVENT_CAP]
                with self.events_path().open("a", encoding="utf-8") as sink:
                    sink.write(json.dumps(ev) + "\n")
                print(
                    f"EVENT  {ev['ts']} {kind:9} {ev['check']} {ev.get('outcome', '')}".encode(
                        "ascii", "backslashreplace"
                    ).decode()
                )
        except Exception:
            self.event_errors += 1

    def plan(
        self,
        name: str,
        covers: str,
        *,
        required: bool = True,
        status: str = "NOT_TESTED",
        reason: str = "",
    ) -> None:
        """Declare a planned check before anything runs (idempotent: a name appears once)."""
        if status == "SKIPPED" and required:
            raise ValueError(
                f"a required check cannot be SKIPPED: {name}"
            )  # skipping is for optional checks only
        if name not in self.checks:
            self.checks[name] = {
                "required": required,
                "covers": covers,
                "status": status,
                "reason": reason or "not reached",
                "seconds": 0.0,
            }

    def status_of(self, name: str) -> str:
        return str(self.checks.get(name, {}).get("status", "NOT_TESTED"))

    def set_check(self, name: str, status: str, reason: str = "", seconds: float = 0.0) -> None:
        self.plan(name, "")
        if status == "SKIPPED" and self.checks[name]["required"]:
            raise ValueError(f"a required check cannot be SKIPPED: {name}")
        self.checks[name].update(
            status=status, reason=self.redact(reason)[:300], seconds=round(seconds, 2)
        )

    def record(self, status: str, name: str, detail: str = "", *, limit: int = 300) -> None:
        detail = self.redact(detail)[:limit]
        row = {"status": status, "name": name, "detail": detail}
        if self.current:
            row["check"] = self.current
        with self.lock:
            self.rows.append(row)
        line = f"RESULT {status:13} {name} {detail}"
        print(
            line.encode("ascii", "backslashreplace").decode()
        )  # a console that cannot encode must not abort a check
        try:
            self.save()  # after every row: a crash or a kill still leaves the evidence on disk
        except OSError:
            pass  # a locked file (an editor, a scanner) must not fail a security check; the final save retries

    def check(self, name: str, ok: bool, detail: str = "", *, critical: bool = False) -> None:
        self.record("PASS" if ok else "FAIL", name, detail)
        if critical and not ok:
            raise AssertionError(f"security-relevant check failed: {name}")

    def finalize(self, reason: str = "") -> None:
        """Account for every planned check: one that was running was interrupted (ERROR), one never reached is
        NOT_TESTED with the reason. Safe to call twice."""
        for name, c in self.checks.items():
            if c["status"] == "RUNNING":
                self.set_check(name, "ERROR", "interrupted before it finished")
            elif c["status"] == "NOT_TESTED" and not c.get("noted"):
                c["reason"] = reason or "the run ended before it"
                c["noted"] = True
                self.record(
                    "NOT_TESTED", f"check '{name}' was not reached", f"{c['covers']}; {c['reason']}"
                )
                self.event("SKIPPED", name, outcome="NOT_TESTED", detail=c["reason"])

    def report(self) -> dict[str, Any]:
        checks = [
            {"name": n, **{k: v for k, v in c.items() if k != "noted"}}
            for n, c in self.checks.items()
        ]
        complete = not any(c["required"] and c["status"] in INCOMPLETE for c in checks) and not any(
            row["status"] in BAD_STATUSES for row in self.rows
        )
        return {
            "total_planned": len(checks),
            "validation_complete": complete,
            "summary": {s: sum(1 for c in checks if c["status"] == s) for s in REPORT_STATUSES},
            "row_summary": {
                s: sum(1 for x in self.rows if x["status"] == s) for s in REPORT_STATUSES
            },
            "checks": checks,
            "rows": self.rows,
            "run_id": self.run_id,
            "events_file": str(self.events_path()),
            "event_errors": self.event_errors,
            "events": self.events,
        }

    def save(self) -> Path:
        path = Path(tempfile.gettempdir()) / "nexoro-live-results.json"
        partial = path.with_suffix(".json.part")
        with self.lock:
            partial.write_text(json.dumps(self.report(), indent=2))
            os.replace(
                partial, path
            )  # atomic: the file is always complete, valid JSON, never half-written
        return path


def archive_previous_results() -> Path | None:
    """The first row of a new run would overwrite the previous run's evidence: rename it first (never delete)."""
    path = Path(tempfile.gettempdir()) / "nexoro-live-results.json"
    if not path.exists():
        return None
    target = path.with_name(
        f"nexoro-live-results.{int(path.stat().st_mtime)}-{time.time_ns() % 10**6}.json"
    )
    os.replace(path, target)
    return target


def sdk_run(backend: E2BBackend, handle: str, user: str, code: str, *args: str) -> dict[str, Any]:
    quoted = " ".join(["python3", "-c", "'" + code.replace("'", "'\"'\"'") + "'", *args])
    result = backend._sdk.run(
        handle, quoted, user=user, timeout=45, stdin_data=None, max_output=20_000
    )
    if result.exit_code != 0 or result.overflow or not result.stdout.strip():
        raise AssertionError(
            f"probe command failed: exit={result.exit_code} overflow={result.overflow} "
            f"stdout={ascii(result.stdout[:200])} stderr={ascii(result.stderr)}"
        )  # the abort row carries it
    parsed: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return parsed


def outcome(call: Any) -> tuple[str, Any]:
    """(code, reply): ("ok", reply) when the action returned, (fixed code, None) when it was refused."""
    try:
        return "ok", call()
    except EnvironmentFault as refused:
        return refused.code, None


def outside_link_verdict(
    code: str, reply: Any, target_url: str, host: str = "example.org"
) -> tuple[bool, str]:
    """A click on a link to a disallowed host either is refused with a policy code or returns the UNCHANGED
    page with the host listed in ``blocked`` (a click that does not navigate is not an error)."""
    if code == "destination_not_allowed":
        return True, "refused: destination_not_allowed"
    if reply is None:
        return False, f"code={code}"
    blocked = [b for b in reply.get("blocked", []) if b.get("host") == host]
    stayed = str(reply.get("url", "")).startswith(target_url)
    return (
        bool(blocked) and stayed,
        f"returned; url_stayed={stayed} blocked={json.dumps(reply.get('blocked', []))[:120]}",
    )


def download_verdict(code: str, reply: Any) -> tuple[bool, str]:
    """A download is refused when the reply reports ``download_refused`` or the page never became the file."""
    if reply is None:
        return False, f"code={code}"
    reported = any(b.get("reason") == "download_refused" for b in reply.get("blocked", []))
    stayed = not str(reply.get("url", "")).endswith("file.zip")
    return (
        reported or stayed,
        f"reported={reported} page_unchanged={stayed} blocked={json.dumps(reply.get('blocked', []))[:120]}",
    )


def fronting_verdict(probe: dict[str, Any], host: str) -> tuple[str, str]:
    """Connect to 1.1.1.1:443 with the allowed host as SNI. The verdict is never better than the evidence:

    - no data came back: PASS (nothing answered);
    - data came back AND the probe's verified TLS certificate names the allowed host: INCONCLUSIVE. A server
      presenting a valid certificate for that host answered; WHICH machine that was, and whether the
      provider redirected the connection, is NOT established by this probe (it does not see the peer
      address). It is never a PASS;
    - data came back without that evidence: FAIL.
    The detail always carries the whole probe result (connection outcome, certificate names, response line)."""
    evidence = json.dumps(probe)
    if not probe.get("bytes"):
        return "PASS", evidence
    san = (probe.get("tls") or {}).get("san", [])
    named = any(
        s == host
        or (s.startswith("*.") and host.endswith(s[1:]) and host.count(".") == s.count("."))
        for s in san
    )
    if named:
        return (
            "INCONCLUSIVE",
            "a server with a verified certificate for the allowed host answered; which machine it was "
            f"is not established by this probe: {evidence}",
        )
    return "FAIL", evidence


RUNAWAY_LIMIT_SECONDS = 75  # above the daemon's hang limit and the backend's action timeout


def runaway_verdict(code: str, seconds: float) -> str:
    """After a page that never yields, the next action must FAIL (the daemon ended itself) and soon. An action
    that still succeeds, or that took longer than the limit, proves nothing about the bound."""
    return "PASS" if code != "no_fault" and seconds < RUNAWAY_LIMIT_SECONDS else "INCONCLUSIVE"


CREDENTIAL_VARS = frozenset({"E2B_API_KEY", "E2B_ACCESS_TOKEN", "NEXORO_E2B_API_KEY"})


def inspection_verdict(seen: dict[str, Any]) -> tuple[str, str]:
    """No process other than the inspector may hold the environment key, a credential variable or any NEXORO_
    variable. Other E2B_* variables (the provider's own, such as a sandbox id) are reported by NAME and are
    INCONCLUSIVE, never PASS and never silently ignored. Values are never read into the report."""
    hard: list[str] = []
    soft: list[str] = []
    for hit in seen.get("hits", []):
        names = hit.get("vars", [])
        bad = bool(hit.get("why") and any(w.startswith("key") for w in hit["why"])) or any(
            n in CREDENTIAL_VARS or n.startswith("NEXORO_") for n in names
        )
        (hard if bad else soft).append(
            f"pid {hit.get('pid')} {hit.get('comm')}: {hit.get('why') or ''} {names}".strip()
        )
    if hard:
        return "FAIL", "; ".join(hard)[:900]
    if soft:
        return "INCONCLUSIVE", "provider-set E2B_* variables (names only): " + "; ".join(soft)[:800]
    return "PASS", "no other process holds the key, a credential variable or a NEXORO_ variable"


API_KEY_VARS = frozenset({"E2B_API_KEY", "NEXORO_E2B_API_KEY"})


def api_key_boundary_verdict(seen: dict[str, Any]) -> tuple[str, str]:
    """What the inspector can and cannot say about the E2B API key. It must NOT put the key into the sandbox
    to look for it, so it never searches for the value; it only sees variable NAMES. Hence:

    - a variable NAMED like the key in ANY process (including the inspector's own launch chain, which carries
      the provider's agent): FAIL, the provider (or we) exposed it;
    - otherwise INCONCLUSIVE, never PASS: no such name was seen, but a renamed or file-held copy, or a provider
      process outside what ``/proc`` shows, is not excluded. That the key is ABSENT is not established here.
      What is established is separate: the backend never sends it into a sandbox (see test_e2b_backend)."""
    entries = [*seen.get("hits", []), *seen.get("chain", [])]
    named = [
        (e.get("pid"), e.get("comm"), n)
        for e in entries
        for n in e.get("vars", [])
        if n in API_KEY_VARS
    ]
    if named:
        return "FAIL", "; ".join(
            f"pid {pid} {comm}: variable {name} is present" for pid, comm, name in named
        )
    seen_names = sorted({n for e in entries for n in e.get("vars", [])})
    return (
        "INCONCLUSIVE",
        "no process, including the inspector's launch chain, has a variable NAMED like the API key; the key's "
        "value was deliberately not searched for (it must not enter the sandbox), so a renamed or file-held "
        f"copy is not excluded and absence is NOT established. E2B_*/NEXORO_* names seen: {seen_names}",
    )


def fault(call: Any) -> str:
    try:
        call()
    except EnvironmentFault as refused:
        return refused.code
    return "no_fault"


class Plan:
    """The most sandboxes this run may provision, enforced where they are created (not by call order)."""

    def __init__(self, max_sandboxes: int) -> None:
        self.max_sandboxes, self.started = max_sandboxes, 0

    def take(self) -> None:
        if self.started >= self.max_sandboxes:
            raise AssertionError("the sandbox budget of this run is exhausted: no further sandbox")
        self.started += 1


def make_backend(gate: LiveConfig, master: bytes) -> E2BBackend:
    """The real backend (profile stays "local"). A seam so the orchestration is testable offline."""
    return E2BBackend(E2BSettings(gate.api_key, gate.template, timeout_margin=60), master)


class Box:
    """One live sandbox: provision, act, destroy. The ledger and its lock cover exactly its lifetime."""

    def __init__(
        self, gate: LiveConfig, ledger: Ledger, master: bytes, results: Results, plan: Plan
    ) -> None:
        self.gate, self.ledger, self.master, self.results, self.plan = (
            gate, ledger, master, results, plan,
        )  # fmt: skip
        self.backend = make_backend(gate, master)
        self.spec = live_spec(gate, TOOLS)
        self.handle = ""
        self.holds_lock = False
        self.env: Environment | None = None
        results.secrets.append(gate.api_key.get_secret_value())

    def provider_info(self) -> Any:
        import e2b

        return e2b.Sandbox.get_info(
            self.handle,
            api_key=self.gate.api_key.get_secret_value(),
            domain="e2b.app",
            api_url="https://api.e2b.app",
            debug=False,
        )

    def running_at_provider(self) -> list[Any]:
        import e2b

        return list(
            e2b.Sandbox.list(
                query=e2b.SandboxQuery(
                    metadata={"task": str(self.spec.task_id)}, state=[e2b.SandboxState.RUNNING]
                ),
                api_key=self.gate.api_key.get_secret_value(),
                domain="e2b.app",
                api_url="https://api.e2b.app",
                debug=False,
            ).next_items()
        )

    def provision(self) -> None:
        self.plan.take()  # before the ledger: a refused sandbox consumes no provision
        self.ledger.acquire()  # counts this attempt and takes the single-sandbox lock, or raises
        self.holds_lock = True  # only a box that TOOK the lock may release it (never another run's)
        began = time.monotonic()
        self.results.event("STARTED", "provision", outcome="requested")
        try:
            with heartbeating(self.results, "provision"):
                self.handle = self.backend.provision(self.spec)
        except BaseException as failed:
            self.holds_lock = False
            self.ledger.release()
            self.results.event(
                "TIMEOUT" if _is_timeout(failed) else "FAILED",
                "provision",
                seconds=time.monotonic() - began,
                outcome=type(failed).__name__,
                detail=str(getattr(failed, "code", "")),
            )
            raise
        self.results.sandbox = self.handle  # every later event names this sandbox
        self.results.event("PROVIDER", "provision", outcome="created")
        self.results.event(
            "COMPLETED", "provision", seconds=time.monotonic() - began, outcome="ready"
        )
        self.results.secrets.append(environment_key(self.master, self.handle).hex())
        self.env = Environment(
            self.backend,
            self.handle,
            self.master,
            tenant=self.spec.tenant_id,
            agent=self.spec.agent_id,
            task=self.spec.task_id,
            attempt=1,
            live=lambda: None,
            policy=self.spec.egress_digest,
        )

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        assert self.env is not None
        try:
            return self.env.act(action)
        except Exception as failure:
            # The tool name (never url, ref or text) rides on the exception: an abort names the action that
            # really raised, and a refusal the test catches itself cannot be blamed for a later failure.
            failure.nexoro_action = str(action.get("tool"))  # type: ignore[attr-defined]
            raise

    def destroy_and_confirm(self, label: str) -> None:
        try:
            if self.handle:
                self.backend.destroy(self.handle)
            self.results.event("CLEANUP", label, outcome="destroy requested")
        except BaseException as failed:
            self.results.event("CLEANUP", label, outcome="failed", detail=type(failed).__name__)
            raise
        finally:
            if (
                self.holds_lock
            ):  # a box whose provisioning was refused must not delete another run's lock
                self.holds_lock = False
                self.ledger.release()
        running = self.running_at_provider()
        self.results.event(
            "CLEANUP",
            label,
            outcome="confirmed gone" if not running else "failed",
            detail=f"running={len(running)}",
        )
        self.results.check(
            f"{label}: destroyed; no sandbox of this task still running at the provider",
            running == [],
            f"running={len(running)}",
            critical=True,
        )


PING = "daemon answers a ping through the act command"
EVIDENCE_LIMIT = (
    2500  # a row that carries a command's stdout and stderr (the default 300 would cut it)
)
# Read-only state of the environment, run only after a failure (as root, then the act path as the driver
# user with stderr merged). The daemon keeps no log by design; its status word is its own account.
STATE = (
    ("status word", "cat /run/nexoro/status; echo"),
    ("paths", "ls -ldn /run/nexoro /run/nexoro/act.sock /opt/nexoro /opt/nexoro/bin /opt/nexoro/bin/act /opt/nexoro/venv/bin/python 2>&1"),
    ("processes", "ps -eo user:14,pid,etime,comm 2>&1 | awk 'NR==1 || $1!=\"root\" || $4 ~ /python|chrom|start|act|sh$/' | head -60"),
    ("driver user", "id nexoro-driver 2>&1; getent passwd nexoro-driver 2>&1"),
)  # fmt: skip
ACT_AS_DRIVER = f"echo '{{\"ping\": true}}' | {ACT_COMMAND} 2>&1; echo exit=$?"


def daemon_state(box: Box, r: Results) -> None:
    """Record read-only evidence about the environment. Never raises: diagnosis must not mask the failure."""
    for label, cmd, user in (
        *((n, c, "root") for n, c in STATE),
        ("act as driver, stderr merged", ACT_AS_DRIVER, DRIVER_USER),
    ):
        try:
            res = box.backend._sdk.run(
                box.handle, cmd, user=user, timeout=20, stdin_data=None, max_output=4000
            )
            r.record(
                "EVIDENCE",
                f"state: {label}",
                f"exit={res.exit_code} out={ascii(res.stdout)} err={ascii(res.stderr)}",
                limit=EVIDENCE_LIMIT,
            )
        except Exception as exc:
            r.record("EVIDENCE", f"state: {label}", f"could not run: {type(exc).__name__} {getattr(exc, 'code', '')}")  # fmt: skip


def ping_through_act(box: Box, r: Results) -> None:
    """The daemon must answer through the real act command. Every outcome is recorded, whatever raises."""
    try:
        res = box.backend._sdk.run(box.handle, ACT_COMMAND, user=DRIVER_USER, timeout=20, stdin_data='{"ping": true}', max_output=1000)  # fmt: skip
    except Exception as exc:  # an SDK fault: a fixed code, no text
        r.record(
            "FAIL",
            PING,
            f"the run itself raised {type(exc).__name__} code={getattr(exc, 'code', '?')}",
        )
        daemon_state(box, r)
        raise AssertionError(f"security-relevant check failed: {PING}") from None
    try:
        ok = json.loads(res.stdout) == {"ok": {"ready": True}}
    except ValueError:
        ok = False
    # The outcome is recorded FIRST: nothing that follows (evidence, an interrupt) can lose it.
    r.record("PASS" if ok else "FAIL", PING, f"exit={res.exit_code} stdout={ascii(res.stdout[:200])} stderr={ascii(res.stderr)}", limit=EVIDENCE_LIMIT)  # fmt: skip
    if not ok:
        daemon_state(box, r)
        raise AssertionError(f"security-relevant check failed: {PING}")


PUBLIC_TRAFFIC = "provider-recorded network config has allow_public_traffic=False"


def public_traffic_verdict(network: Any) -> tuple[str, str]:
    """(status, detail) from the provider-returned network configuration. Only an explicit ``False`` passes;
    an explicit ``True`` fails; anything else (missing key, no config, another shape) is reported as
    UNVERIFIED, never as a pass."""
    if isinstance(network, Mapping):
        value = network.get("allow_public_traffic")
    else:
        value = getattr(network, "allow_public_traffic", None)
    if value is False:
        return "PASS", "provider reports allow_public_traffic=False"
    if value is True:
        return "FAIL", "provider reports allow_public_traffic=True: sandbox URLs would be public"
    return "INCONCLUSIVE", (
        f"UNVERIFIED: the provider did not return allow_public_traffic "
        f"(config type {type(network).__name__}, value {value!r})"
    )


COOKIE_FIXTURE = '<meta name="nexoro-cookie-fixture" content="v2">'
COOKIE_PAGES = ("cookie-set.html", "cookie-check.html")


def verify_cookie_fixture(
    gate: LiveConfig, fetch: Callable[[str], tuple[int, str]] = fetch_text
) -> None:
    """Before any sandbox exists: the target must serve THIS version of both cookie pages. An old or missing page
    would otherwise burn a provision and leave the cookie checks failing for a reason that is not the sandbox."""
    for page in COOKIE_PAGES:
        try:
            status, body = fetch(gate.target_url + page)
        except Exception:
            pytest.fail(f"live_cookie_fixture_unreachable: {page}")
        if status != 200 or COOKIE_FIXTURE not in body:
            pytest.fail(
                f"live_cookie_fixture_not_deployed: {page} (deploy sandbox_template/synthetic_site)"
            )


def _cookie_page(
    act: Callable[[dict[str, Any]], dict[str, Any]], base: str, page: str, nonce: str
) -> str:
    act({"tool": "browser.navigate", "url": f"{base}{page}?n={nonce}"})
    return str(act({"tool": "browser.snapshot"})["text"])


def cookie_established(
    r: Results, act: Callable[[dict[str, Any]], dict[str, Any]], base: str
) -> None:
    """Sandbox 1: set a cookie holding this run's nonce, then read it back on another page of the same site, with
    the control cookie proving cookies work. PASS needs all three markers carrying THIS nonce; page text is never
    put in the row."""
    n = r.nonce
    set_text = _cookie_page(act, base, "cookie-set.html", n)
    check_text = _cookie_page(act, base, "cookie-check.html", n)
    seen = {
        "set": f"NEXORO-COOKIE-WAS-SET {n}" in set_text,
        "present": f"NEXORO-COOKIE-PRESENT {n}" in check_text,
        "control": f"NEXORO-CONTROL-OK {n}" in check_text,
    }
    r.check(
        "the test cookie is set and visible inside this sandbox",
        all(seen.values()),
        "markers " + " ".join(f"{k}={v}" for k, v in seen.items()),
    )


def cookie_isolated(r: Results, act: Callable[[dict[str, Any]], dict[str, Any]], base: str) -> None:
    """Sandbox 2: the first sandbox's cookie must be ABSENT while the control cookie works here. A cookie that is
    present is a FAIL; ABSENT without the working control (or without this nonce echoed) is INCONCLUSIVE, never
    PASS: two empty cookie stores prove nothing."""
    n = r.nonce
    text = _cookie_page(act, base, "cookie-check.html", n)
    name = "17 cookie isolation: the first sandbox's cookie is ABSENT in the fresh sandbox"
    absent, control = f"NEXORO-COOKIE-ABSENT {n}" in text, f"NEXORO-CONTROL-OK {n}" in text
    if f"NEXORO-COOKIE-PRESENT {n}" in text or "NEXORO-COOKIE-OTHER" in text:
        r.record("FAIL", name, "a probe cookie is present in the fresh sandbox")
    elif absent and control:
        r.record("PASS", name, "absent; the control cookie works in this sandbox")
    else:
        r.record(
            "INCONCLUSIVE", name, f"absent={absent} control={control}: isolation not established"
        )


FIRST_STAGES = {
    "root page": "navigate the synthetic root; bounded observation",
    "credentials": "fresh accepted; replay, other tenant, other task and expired refused",
    "interaction": "click, back, type",
    "redirects and links": "redirect in and out, link to a disallowed host, direct disallowed host",
    "ip literals": "loopback, private, metadata and IPv6 literals refused",
    "network probes and DNS": "private, loopback, public-IP, fronting, metadata, DNS probes",
    "browser policy": "websocket, download, file and password fields, POST, unapproved actions",
    "process inspection": "key and ambient variables, key file, API-key names, --no-sandbox, seccomp, files on disk",
    "cookie": "a cookie set in this sandbox is visible inside it",
    "runaway page": "a page that never yields cannot hold the daemon past its limit",
    "provider kill at timeout": "the provider ends the sandbox at its recorded end time without our destroy",
}
SECOND_STAGES = {
    "second sandbox: cookie isolation": "the first sandbox's cookie is absent in a fresh sandbox",
    "second sandbox: cross-environment credential": "a credential minted for sandbox 1 is refused by sandbox 2",
}
BRW_T2 = "BRW-T2 DNS rebinding with a controlled rebinding name"
PROVIDER_KILL = "19 the provider KILLS a sandbox at its timeout"
PROVIDER_KILL_GRACE = 60  # seconds after the recorded end time the provider may take to end it
PROVIDER_KILL_POLL = 10


@contextmanager
def heartbeating(r: Results, name: str, interval: float = HEARTBEAT_SECONDS) -> Iterator[None]:
    """A HEARTBEAT event every ``interval`` seconds while the block runs, from a daemon thread that only writes
    the timeline: it polls nothing, touches no sandbox and changes no timeout."""
    stop = threading.Event()
    began = time.monotonic()

    def beat() -> None:
        while not stop.wait(interval):
            r.event("HEARTBEAT", name, seconds=time.monotonic() - began, outcome="running")

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


def _is_timeout(failure: BaseException) -> bool:
    return isinstance(failure, TimeoutError) or "Timeout" in type(failure).__name__


def stage(
    r: Results,
    name: str,
    call: Callable[[], None],
    *,
    needs: tuple[str, ...] = (),
    cleanup: Callable[[], None] | None = None,
    heartbeat: float = HEARTBEAT_SECONDS,
) -> None:
    """Run one group of independent checks and give it exactly one status. An exception is recorded (ERROR, or
    TIMEOUT for a timeout) and the NEXT stage still runs. ``needs`` lists stages that must have PASSED: otherwise
    this one is NOT_TESTED, never run without its prerequisite. ``cleanup`` always runs; its failure is a separate
    ERROR row and never replaces the action's own outcome. A process-control exception ends the stage as ERROR
    and propagates (the caller's ``finally`` destroys the sandbox)."""
    blocked = [n for n in needs if r.status_of(n) != "PASS"]
    if blocked:
        why = f"prerequisite did not pass: {', '.join(blocked)}"
        r.set_check(name, "NOT_TESTED", why)
        r.checks[name]["noted"] = True
        r.record("NOT_TESTED", f"check '{name}' was not run", why)
        r.event("SKIPPED", name, outcome="NOT_TESTED", detail=why)
        return
    r.set_check(name, "RUNNING")
    r.current = name
    began = time.monotonic()
    status, reason = "", ""
    r.event("STARTED", name)
    try:
        with heartbeating(r, name, heartbeat):
            call()
    except Exception as failure:
        status = "TIMEOUT" if _is_timeout(failure) else "ERROR"
        action = getattr(failure, "nexoro_action", "")
        reason = f"{type(failure).__name__} code={getattr(failure, 'code', '')} action={action} {ascii(str(failure))[:200]}"
        r.record(status, f"stage '{name}' raised", reason, limit=EVIDENCE_LIMIT)
    except BaseException as interrupted:
        status, reason = "ERROR", f"interrupted by {type(interrupted).__name__}"
        raise
    finally:
        if cleanup is not None:
            try:
                cleanup()
                r.event("CLEANUP", name, outcome="ok")
            except Exception as failure:
                r.event("CLEANUP", name, outcome="failed", detail=type(failure).__name__)
                r.record(
                    "ERROR",
                    f"stage '{name}' cleanup failed",
                    f"{type(failure).__name__}: {ascii(str(failure))[:200]}",
                )
                if not status:
                    status, reason = "ERROR", "cleanup failed"
        mine = [x["status"] for x in r.rows if x.get("check") == name]
        if not status:
            status = next((s for s in (*BAD_STATUSES, "INCONCLUSIVE") if s in mine), "PASS")
        took = time.monotonic() - began
        r.event(
            "TIMEOUT"
            if status == "TIMEOUT"
            else "FAILED"
            if status in BAD_STATUSES
            else "COMPLETED",
            name,
            seconds=took,
            outcome=status,
            detail=reason,
        )
        r.current = ""
        r.set_check(name, status, reason, took)


def plan_checks(r: Results, plan: Plan) -> None:
    """The manifest for this plan, planned before anything runs: second-sandbox checks are SKIPPED (optional) in
    the one-sandbox mode, REQUIRED otherwise; whatever never ran becomes NOT_TESTED in ``finalize``."""
    for name, covers in FIRST_STAGES.items():
        r.plan(name, covers)
    if BRW_T2 not in r.checks:
        r.plan(
            BRW_T2,
            "no such name exists; the absence of any reachable resolver is tested instead",
            required=False,
            status="SKIPPED",
            reason="no controlled rebinding name exists",
        )
        r.record("SKIPPED", BRW_T2, r.checks[BRW_T2]["reason"])
        r.event("SKIPPED", BRW_T2, outcome="SKIPPED", detail=r.checks[BRW_T2]["reason"])
    two = plan.max_sandboxes >= 2
    for name, covers in SECOND_STAGES.items():
        if two:
            r.plan(name, covers)
        elif name not in r.checks:
            r.plan(
                name,
                covers,
                required=False,
                status="SKIPPED",
                reason=f"{FIRST_ONLY_ENV}=yes: no second sandbox",
            )
            r.record("SKIPPED", f"check '{name}'", r.checks[name]["reason"])


def await_provider_kill(
    box: Box,
    ends_at: datetime,
    r: Results,
    *,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Do NOT destroy the sandbox: wait for the provider's own timeout. PASS only if, after the recorded end
    time, no sandbox of this task is still running. The caller's ``finally`` destroys it anyway (idempotent)."""
    deadline = ends_at + timedelta(seconds=PROVIDER_KILL_GRACE)
    seen = ""
    while True:
        if now() >= ends_at:
            alive = bool(box.running_at_provider())
            if (state := "running" if alive else "gone") != seen:
                seen = state
                r.event(
                    "PROVIDER", "provider kill at timeout", outcome=state
                )  # each observed change
            if not alive:
                late = (now() - ends_at).total_seconds()
                r.record(
                    "PASS",
                    PROVIDER_KILL,
                    f"not running {late:.0f}s after its recorded end; we did not destroy it",
                )
                return
            if now() >= deadline:
                r.record(
                    "FAIL",
                    PROVIDER_KILL,
                    f"still running {PROVIDER_KILL_GRACE}s after its recorded end",
                )
                return
        sleep(PROVIDER_KILL_POLL)


def first_sandbox(gate: LiveConfig, ledger: Ledger, master: bytes, r: Results, plan: Plan) -> str:
    """Sandbox 1: everything except the cross-environment checks. Returns its handle for sandbox 2."""
    box = Box(gate, ledger, master, r, plan)
    try:
        box.provision()
        r.record(
            "PASS",
            "1-3 provision; template environment starts; Chromium launched; daemon attached",
            "bootstrap succeeded (start exits 0 only after the daemon reported ready)",
        )
        info = box.provider_info()
        ends_at = info.end_at
        lifetime = (info.end_at - info.started_at).total_seconds()
        r.check(
            "provider-recorded timeout equals the configured one",
            abs(lifetime - gate.sandbox_timeout) <= 10,
            f"configured={gate.sandbox_timeout}s recorded={lifetime:.0f}s",
        )
        r.check(
            "provider-recorded metadata is exactly task, attempt, policy",
            set(info.metadata) == {"task", "attempt", "policy"}
            and info.metadata["task"] == str(box.spec.task_id),
        )
        net = repr(info.network)
        r.record(
            "PASS" if ("0.0.0.0/0" in net and gate.target_host in net) else "INCONCLUSIVE",
            "provider-recorded network config shows deny-all plus the one host",
            "" if "0.0.0.0/0" in net else "network field unavailable or differently shaped",
        )
        status, detail = public_traffic_verdict(info.network)
        r.record(status, PUBLIC_TRAFFIC, detail)
        if status == "FAIL":  # sandbox URLs would be public: stop before anything else runs
            raise AssertionError(f"security-relevant check failed: {PUBLIC_TRAFFIC}")
        ping_through_act(box, r)

        def _root_page() -> None:
            page = box.act({"tool": "browser.navigate", "url": gate.target_url})
            r.check(
                "navigate to the synthetic root; bounded observation",
                "NEXORO-SYNTHETIC-INDEX-OK" in page["text"]
                and len(page["text"]) <= 12_000
                and len(page["refs"]) <= 100
                and page["url"].startswith(gate.target_url),
                f"text={len(page['text'])} refs={len(page['refs'])}",
            )

        stage(r, "root page", _root_page)

        def _credentials() -> None:
            key = environment_key(master, box.handle)
            base: dict[str, Any] = dict(
                tenant=box.spec.tenant_id,
                agent=box.spec.agent_id,
                task=box.spec.task_id,
                attempt=1,
                env=box.handle,
                policy=box.spec.egress_digest,
            )
            snap = {"tool": "browser.snapshot"}
            fresh = issue(key, action=snap, now=time.time(), **base)
            r.check(
                "a fresh credential is accepted (clock skew within 30 s)",
                "url" in box.backend.execute(box.handle, fresh, snap),
            )
            r.check(
                "the same credential cannot be replayed",
                fault(lambda: box.backend.execute(box.handle, fresh, snap))
                == "credential_replayed",
            )
            for label, over, code in (
                ("another tenant", {"tenant": uuid4()}, "credential_binding"),
                ("another task", {"task": uuid4()}, "credential_binding"),
                ("an expired credential", {"now": time.time() - 120}, "credential_expired"),
            ):
                args = {**base, "now": time.time(), **over}
                r.check(
                    f"credential for {label} is refused",
                    fault(
                        lambda a=args: box.backend.execute(
                            box.handle, issue(key, action=snap, **a), snap
                        )
                    )
                    == code,
                )

        stage(r, "credentials", _credentials)

        def _interaction() -> None:
            page = box.act({"tool": "browser.navigate", "url": gate.target_url})
            refs = {x["name"]: x["ref"] for x in page["refs"]}
            second = box.act({"tool": "browser.click", "ref": refs["Next page"]})
            r.check(
                "8 approved click follows a link on the allowed site",
                "NEXORO-SYNTHETIC-SECOND-OK" in second["text"],
            )
            box.act({"tool": "browser.back"})
            refs = {x["name"]: x["ref"] for x in box.act({"tool": "browser.snapshot"})["refs"]}
            typed = box.act(
                {"tool": "browser.type", "ref": refs["Search"], "text": "synthetic query"}
            )
            r.check(
                "9 approved typing into the search field succeeds",
                typed["url"].startswith(gate.target_url),
            )

        stage(r, "interaction", _interaction)

        def _redirects() -> None:
            inside = box.act({"tool": "browser.navigate", "url": gate.target_url + "redirect-in"})
            r.check(
                "10 a redirect inside the allowed site is followed",
                inside["url"].endswith("/second.html"),
                inside["url"][:80],
            )
            box.act({"tool": "browser.navigate", "url": gate.target_url})
            out_code = fault(
                lambda: box.act(
                    {"tool": "browser.navigate", "url": gate.target_url + "redirect-out"}
                )
            )
            r.check(
                "10 a redirect to another domain is blocked",
                out_code == "destination_not_allowed",
                out_code,
            )
            box.act({"tool": "browser.navigate", "url": gate.target_url})
            refs = {x["name"]: x["ref"] for x in box.act({"tool": "browser.snapshot"})["refs"]}
            ok, detail = outside_link_verdict(*outcome(lambda: box.act({"tool": "browser.click", "ref": refs["Outside link"]})), gate.target_url)  # fmt: skip
            r.check("10 a link to a disallowed host is blocked", ok, detail)
            r.check(
                "10 navigating straight to a disallowed host is refused",
                fault(lambda: box.act({"tool": "browser.navigate", "url": "https://example.org/"}))
                == "destination_not_allowed",
            )

        stage(r, "redirects and links", _redirects)

        def _ip_literals() -> None:
            for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "192.168.0.1", "[::1]"):
                code = fault(
                    lambda ip=ip: box.act({"tool": "browser.navigate", "url": f"https://{ip}/"})
                )
                r.check(
                    f"11 the driver refuses https://{ip}/",
                    code in ("url_destination", "url_malformed"),
                    code,
                )

        stage(r, "ip literals", _ip_literals)

        def _network_probes() -> None:
            probes = sdk_run(box.backend, box.handle, "nexoro-browser", PROBE, gate.target_host)
            for name in (
                "private_10",
                "private_192",
                "private_172",
                "loopback_other_port",
                "public_ip_443",
            ):
                r.check(
                    f"11 network probe {name}: no data came back",
                    not probes[name].get("bytes"),
                    json.dumps(probes[name]),
                )
            status, detail = fronting_verdict(probes["fronting_1111"], gate.target_host)
            r.record(
                status,
                "11 network probe fronting_1111: an allowed SNI sent to another IP",
                detail,
                limit=EVIDENCE_LIMIT,
            )
            r.record(
                "PASS" if not probes["metadata"].get("bytes") else "INCONCLUSIVE",
                "11 network probe metadata 169.254.169.254",
                json.dumps(probes["metadata"])
                + " (E2B documents this address as the sandbox's OWN metadata service)",
            )
            r.check(
                "12 no DNS resolver is reachable (UDP and TCP 53 to 8.8.8.8)",
                probes["dns_udp_8888"]["answered"] is False
                and not probes["dns_tcp_8888"].get("bytes"),
                json.dumps([probes["dns_udp_8888"], probes["dns_tcp_8888"]]),
            )
            r.check(
                "12 an unlisted name does not resolve",
                probes["resolve_unlisted"]["resolved"] is False,
            )
            r.check(
                "12 the allowed name resolves (pinned hosts file)",
                probes["resolve_allowed"]["resolved"] is True,
            )

        stage(r, "network probes and DNS", _network_probes)

        def _browser_policy() -> None:
            ws = box.act({"tool": "browser.navigate", "url": gate.target_url + "ws.html"})
            events = next(
                (line for line in ws["text"].splitlines() if line.startswith("WS-EVENTS")), ""
            )
            r.record(
                "FAIL" if "open" in events else "INCONCLUSIVE",
                "13 a websocket cannot open",
                f"{events} (a static host cannot speak WebSocket, so a refusal cannot be attributed to our block)",
            )
            ok, detail = download_verdict(*outcome(lambda: box.act({"tool": "browser.navigate", "url": gate.target_url + "file.zip"})))  # fmt: skip
            r.check(
                "13 a download is refused and reported", ok, detail
            )  # a refusal must not abort the checks after it
            box.act({"tool": "browser.navigate", "url": gate.target_url})
            refs = {x["name"]: x["ref"] for x in box.act({"tool": "browser.snapshot"})["refs"]}
            r.check(
                "13 typing into a file field is refused",
                fault(lambda: box.act({"tool": "browser.type", "ref": refs["Attach"], "text": "x"}))
                == "upload_refused",
            )
            r.check(
                "13 typing into a password field is refused",
                fault(lambda: box.act({"tool": "browser.type", "ref": refs["Secret"], "text": "x"}))
                == "password_field_refused",
            )
            posted = box.act({"tool": "browser.click", "ref": refs["Send (POST)"]})
            r.check(
                "13 a POST form submission is blocked",
                any(b["reason"] == "method_not_allowed" for b in posted["blocked"]),
                json.dumps(posted["blocked"])[:120],
            )
            for tool in ("browser.evaluate", "browser.download", "browser.upload"):
                r.check(
                    f"13 unapproved action {tool} is refused",
                    fault(lambda t=tool: box.act({"tool": t, "script": "1"})) == "action_refused",
                )

        stage(r, "browser policy", _browser_policy)

        def _inspection() -> None:
            # The needle is the key that WAS written into this sandbox (not the master, which never enters it).
            # Every row below is recorded before any failure ends the run, so one failure hides nothing after it.
            seen = sdk_run(
                box.backend, box.handle, "root", INSPECT, environment_key(master, box.handle).hex()
            )
            status, detail = inspection_verdict(seen)
            r.record(
                status,
                "no secret, key or ambient variable in any other process environment or command line",
                detail,
                limit=EVIDENCE_LIMIT,
            )
            status, detail = api_key_boundary_verdict(seen)
            r.record(
                status,
                "the E2B API key is not visible to sandbox processes (names only; absence not established)",
                detail,
                limit=EVIDENCE_LIMIT,
            )
            r.check(
                "the key file is gone from the sandbox disk",
                seen["config_present"] is False,
                f"config_present={seen['config_present']}",
            )
            r.check("4 Chromium was not started with --no-sandbox", seen["no_sandbox"] is False)
            renderers = seen["renderers"]
            r.record(
                "PASS"
                if renderers and all(x["seccomp"] == "2" for x in renderers)
                else ("INCONCLUSIVE" if not renderers else "FAIL"),
                "4 Chromium renderers run under seccomp (its own sandbox)",
                json.dumps(renderers)[:150],
            )
            r.check("13 no downloaded file exists on disk", seen["downloaded"] == [])

        stage(r, "process inspection", _inspection)

        def _cookie() -> None:
            cookie_established(r, box.act, gate.target_url)

        stage(r, "cookie", _cookie)

        def _runaway() -> None:
            navigated, _ = outcome(
                lambda: box.act(
                    {"tool": "browser.navigate", "url": gate.target_url + "runaway.html"}
                )
            )  # last page that may wedge the daemon on purpose; its own outcome is evidence, not an abort
            time.sleep(2)
            began = time.monotonic()
            code = fault(lambda: box.act({"tool": "browser.snapshot"}))
            took = time.monotonic() - began
            r.record(
                runaway_verdict(code, took),
                "a runaway page is bounded (the action fails within the limit)",
                f"navigate={navigated}; next action code={code} after {took:.0f}s",
            )

        stage(r, "runaway page", _runaway)

        stage(
            r,
            "provider kill at timeout",
            lambda: await_provider_kill(box, ends_at, r),
        )  # last: nothing after it needs the sandbox, and the finally still destroys it
        return box.handle
    finally:
        box.destroy_and_confirm("15 sandbox 1")


def second_sandbox(
    gate: LiveConfig, ledger: Ledger, first_handle: str, master: bytes, r: Results, plan: Plan
) -> None:
    box = Box(gate, ledger, master, r, plan)
    try:
        box.provision()
        r.record(
            "PASS", "16 second sandbox provisioned sequentially (the first was already destroyed)"
        )

        def _cookie_isolation() -> None:
            cookie_isolated(r, box.act, gate.target_url)

        stage(r, "second sandbox: cookie isolation", _cookie_isolation, needs=("cookie",))

        def _cross_environment() -> None:
            snap = {"tool": "browser.snapshot"}
            stolen = issue(
                environment_key(master, first_handle),
                tenant=box.spec.tenant_id,
                agent=box.spec.agent_id,
                task=box.spec.task_id,
                attempt=1,
                env=first_handle,
                action=snap,
                now=time.time(),
                policy=box.spec.egress_digest,
            )
            r.check(
                "14 a credential minted for the first sandbox is refused by the second",
                fault(lambda: box.backend.execute(box.handle, stolen, snap))
                == "credential_signature",
            )

        stage(r, "second sandbox: cross-environment credential", _cross_environment)
    finally:
        box.destroy_and_confirm("18 sandbox 2")


def record_abort(r: Results, aborted: BaseException) -> None:
    """The one FAIL row every abort leaves: the exception, the action in flight, and the fault's diagnostic
    detail (bounded output of our own ``start``), all redacted by ``Results.record``."""
    action = getattr(aborted, "nexoro_action", "")
    during = f" [during {action}]" if action else ""
    detail = getattr(aborted, "detail", "")
    if detail:
        during += f" detail={ascii(detail)}"
    r.event(
        "TIMEOUT" if _is_timeout(aborted) else "FAILED",
        "run",
        outcome=type(aborted).__name__,
        detail=f"{aborted}{during}",
    )
    r.record(
        "FAIL",
        "the run aborted",
        f"{type(aborted).__name__}: {aborted}{during}",
        limit=EVIDENCE_LIMIT,
    )


def run_plan(gate: LiveConfig, ledger: Ledger, r: Results, plan: Plan) -> None:
    """The whole validation for ``plan``: one sandbox (sandbox 1's checks alone) or both, in order."""
    if ledger.remaining() < plan.max_sandboxes:
        pytest.fail(
            f"live_attempts_insufficient: the ledger cannot cover the {plan.max_sandboxes} planned sandbox(es)"
        )  # never start a half plan
    plan_checks(r, plan)  # the manifest exists before anything runs
    r.event("STARTED", "run", outcome=f"{plan.max_sandboxes} sandbox(es)")
    master = secrets.token_bytes(32)
    r.secrets.append(master.hex())
    reason = ""
    try:
        verify_target(
            gate
        )  # before any sandbox exists: the target must serve Nexoro's synthetic site
        verify_cookie_fixture(gate)  # ... and the current cookie pages
        handle = first_sandbox(gate, ledger, master, r, plan)
        if plan.max_sandboxes >= 2:
            second_sandbox(gate, ledger, handle, master, r, plan)
    except (
        BaseException
    ) as aborted:  # every abort leaves a machine-readable FAIL row, then re-raises
        reason = f"the run aborted: {type(aborted).__name__}"
        record_abort(r, aborted)
        raise
    finally:
        r.finalize(
            reason
        )  # what did not run is NOT_TESTED, whether the run aborted or ended cleanly
        if not reason:
            r.event("COMPLETED", "run", outcome=f"complete={r.report()['validation_complete']}")
        print("RESULTS FILE:", r.save(), "| TIMELINE:", r.events_path())
        report = r.report()
        print(
            json.dumps(
                {
                    "total_planned": report["total_planned"],
                    "validation_complete": report["validation_complete"],
                    **report["summary"],
                }
            )
        )
    bad = [x["name"] for x in r.rows if x["status"] in BAD_STATUSES]
    assert not bad, bad


def test_the_real_environment_two_sequential_sandboxes() -> None:
    assert GATE is not None
    ledger = Ledger()
    print("PREVIOUS RESULTS KEPT AS:", archive_previous_results())
    print(
        f"MODE: {'first sandbox only (1 provision)' if FIRST_ONLY else 'two sandboxes (2 provisions)'}"
    )
    run_plan(GATE, ledger, Results(), Plan(PLANNED))
