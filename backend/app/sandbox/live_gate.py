# ruff: noqa: E501 - prose docstrings
"""The gate in front of every REAL E2B action (a template build, the live validation).

Nothing live runs unless every condition below holds. Each is checked here, in code, before any SDK
call; a failure raises ``LiveGateError`` with a fixed code and the run stops. The API key lives only in a
``SecretStr`` read from the owner's own environment: it is never an argument, never written to a file,
never printed.

What this gate can and cannot do about money (stated plainly):
- It CANNOT read, observe or enforce E2B's billing. The account owner must set a hard spending limit on
  the E2B project (console: Limits) and say so (``NEXORO_LIVE_CAP_SET_BY_OWNER=yes``). Nexoro takes that
  on trust; a documented limit that "blocks the project" is the provider's promise, not something this
  code has seen work.
- It DOES enforce an upper bound it can compute for the SANDBOXES: the provider's own timeout is the
  longest one can run, so ``provisions x timeout x published rate`` must fit under the cap, and the ledger
  (a fixed file, not configurable) refuses any provision beyond the allowed number across runs.
- E2B publishes no price for a template BUILD. The owner supplies an explicit allowance
  (``NEXORO_LIVE_BUILD_ALLOWANCE_USD``); it is added to the bound and must fit under the cap too. It is an
  assumption the owner makes, not a published figure.
- The target must be one exact HTTPS site root, confirmed by the owner to be Nexoro's own synthetic site,
  and (before any sandbox exists) it must actually serve the synthetic site's fingerprint."""

import json
import os
import re
import secrets
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import SecretStr

from app.sandbox.egress import (
    EgressPolicy,
    EgressPolicyError,
    UrlRejected,
    parse_hosts,
    parse_https_url,
)
from app.sandbox.models import Limits, SandboxSpec

RATE_PER_SECOND_USD = (
    2 * 0.000014 + 4 * 0.0000045
)  # 2 vCPU + 4 GiB at the published per-second rates
MAX_PROVISIONS = (
    18  # raised from 15 by the owner on 2026-12-30 (ledger attempts: 15): three more, for S7-T01
)
PLAN_SANDBOXES = 2  # the live validation runs two sandboxes, one after the other
# NEXORO_LIVE_FIRST_SANDBOX_ONLY=yes runs sandbox 1's checks alone (ONE provision). Unset: the full plan. Any
# other value is refused: a typo must never silently select the larger plan.
FIRST_ONLY_ENV = "NEXORO_LIVE_FIRST_SANDBOX_ONLY"
MIN_TIMEOUT, MAX_TIMEOUT = 90, 600  # a minimum so the wall limit (timeout - margin) stays positive
MARGIN = 60  # seconds the backend adds to the wall limit: provider timeout == wall + MARGIN
LEDGER_PATH = (
    Path.home() / ".nexoro-live-ledger.json"
)  # fixed on purpose: not an environment option
FINGERPRINT = '<meta name="nexoro-synthetic-site" content="v1">'
MARKER = "NEXORO-SYNTHETIC-INDEX-OK"
VARIABLES = (
    "NEXORO_E2B_API_KEY", "NEXORO_E2B_TEMPLATE", "NEXORO_LIVE_E2B_APPROVED", "NEXORO_LIVE_DEPS_APPROVED",
    "NEXORO_LIVE_CAP_SET_BY_OWNER", "NEXORO_LIVE_SPEND_CAP_USD", "NEXORO_LIVE_MAX_PROVISIONS",
    "NEXORO_LIVE_TARGET_URL", "NEXORO_LIVE_TARGET_OWNER_CONFIRMED", "NEXORO_LIVE_SANDBOX_TIMEOUT",
    "NEXORO_LIVE_BUILD_APPROVED", "NEXORO_LIVE_BUILD_ALLOWANCE_USD", FIRST_ONLY_ENV,
)  # fmt: skip


class LiveGateError(Exception):
    """A live precondition is missing. ``code`` is fixed; no value is echoed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class LiveConfig:
    api_key: SecretStr
    template: str
    target_url: str
    target_host: str
    max_provisions: int
    sandbox_timeout: int
    spend_cap_usd: float
    build_allowance_usd: float = 0.0

    @property
    def sandbox_bound_usd(self) -> float:
        """Most the allowed sandboxes can cost: every provision running to the provider's timeout."""
        return self.max_provisions * self.sandbox_timeout * RATE_PER_SECOND_USD

    @property
    def plan_bound_usd(self) -> float:
        """Most the planned two-sandbox validation can cost (excluding any build)."""
        return PLAN_SANDBOXES * self.sandbox_timeout * RATE_PER_SECOND_USD

    @property
    def worst_case_usd(self) -> float:
        return self.sandbox_bound_usd + self.build_allowance_usd


API_KEY_SHAPE = re.compile(r"[\x21-\x7e]{8,256}")  # printable ASCII, no space, no newline


def configured_api_key(environ: Mapping[str, str]) -> str:
    """The key as configured, for REDACTION only (the template module must not name the variable itself)."""
    return environ.get("NEXORO_E2B_API_KEY", "").strip()


def api_key_shape_ok(value: str) -> bool:
    """True if ``value`` could be an API key: 8-256 printable ASCII characters with no whitespace. Found live:
    the variable held a pasted PowerShell command, which the HTTP layer rejected AND printed in its error text;
    anything that is not key-shaped is refused before it can reach a header or a traceback."""
    return API_KEY_SHAPE.fullmatch(value.strip()) is not None


def require(environ: Mapping[str, str], *, build: bool = False, sandboxes: int = 0) -> LiveConfig:
    """The validated configuration, or ``LiveGateError``. ``sandboxes`` is how many the caller needs."""

    def yes(name: str) -> bool:
        return environ.get(name, "").strip().lower() == "yes"

    if not environ.get("NEXORO_E2B_API_KEY", "").strip():
        raise LiveGateError("live_api_key_missing")
    if not api_key_shape_ok(environ["NEXORO_E2B_API_KEY"]):
        raise LiveGateError(
            "live_api_key_malformed"
        )  # never echoed: a pasted command or blob is not a key
    if not yes("NEXORO_LIVE_E2B_APPROVED") or not yes("NEXORO_LIVE_DEPS_APPROVED"):
        raise LiveGateError("live_not_approved")
    if build and not yes("NEXORO_LIVE_BUILD_APPROVED"):
        raise LiveGateError("live_build_not_approved")
    if not yes("NEXORO_LIVE_CAP_SET_BY_OWNER"):
        raise LiveGateError("live_account_cap_unconfirmed")
    if not yes("NEXORO_LIVE_TARGET_OWNER_CONFIRMED"):
        raise LiveGateError("live_target_not_confirmed_synthetic")
    try:
        cap = float(environ.get("NEXORO_LIVE_SPEND_CAP_USD", ""))
        attempts = int(environ.get("NEXORO_LIVE_MAX_PROVISIONS", ""))
        timeout = int(environ.get("NEXORO_LIVE_SANDBOX_TIMEOUT", "300"))
        raw_allowance = environ.get("NEXORO_LIVE_BUILD_ALLOWANCE_USD", "")
        allowance = float(raw_allowance) if raw_allowance.strip() else 0.0
    except ValueError:
        raise LiveGateError("live_limits_invalid") from None
    if not (
        cap > 0
        and 1 <= attempts <= MAX_PROVISIONS
        and MIN_TIMEOUT <= timeout <= MAX_TIMEOUT
        and allowance >= 0
    ):
        raise LiveGateError("live_limits_invalid")
    if build and allowance <= 0:
        raise LiveGateError(
            "live_build_allowance_missing"
        )  # a build has no published price: the owner names one
    if attempts < sandboxes:
        raise LiveGateError("live_attempts_insufficient")
    try:
        host, url = parse_https_url(environ.get("NEXORO_LIVE_TARGET_URL", ""))
        parse_hosts(
            [host]
        )  # also refuses model providers, the database host and the sandbox control plane
    except (UrlRejected, EgressPolicyError):
        raise LiveGateError("live_target_invalid") from None
    if urlsplit(url).path not in ("", "/"):
        raise LiveGateError("live_target_invalid")  # the site root: one exact domain
    config = LiveConfig(
        SecretStr(environ["NEXORO_E2B_API_KEY"].strip()), environ.get("NEXORO_E2B_TEMPLATE", "").strip(),
        url, host, attempts, timeout, cap, allowance,
    )  # fmt: skip
    if config.worst_case_usd > cap:
        raise LiveGateError(
            "live_cap_below_worst_case"
        )  # the bound we can compute does not fit the cap
    if not build and not config.template:
        raise LiveGateError("live_template_missing")
    return config


def fetch_text(url: str) -> tuple[int, str]:
    """GET ``url`` (the owner's own site, not a provider): (status, first 64 KB of the body)."""
    request = urllib.request.Request(url, headers={"User-Agent": "nexoro-live-gate"})  # noqa: S310 - https only, checked by require()
    with urllib.request.urlopen(request, timeout=15) as reply:  # noqa: S310
        return int(reply.status), reply.read(65_536).decode("utf-8", errors="replace")


def verify_target(config: LiveConfig, fetch: Callable[[str], tuple[int, str]] = fetch_text) -> None:
    """Before any sandbox exists: the target must serve Nexoro's synthetic site, so a typo or a customer
    domain stops the run. Raises ``LiveGateError``; never echoes the body."""
    try:
        status, body = fetch(config.target_url)
    except Exception:
        raise LiveGateError("live_target_unreachable") from None
    if status != 200 or MARKER not in body or FINGERPRINT not in body:
        raise LiveGateError("live_target_not_synthetic")


def live_spec(config: LiveConfig, tools: tuple[str, ...]) -> SandboxSpec:
    """The spec of one live sandbox. The provider timeout the backend derives from it is EXACTLY
    ``config.sandbox_timeout`` (wall limit + the backend's 60 s margin)."""
    policy = EgressPolicy((config.target_host,))
    return SandboxSpec(
        tenant_id=uuid4(), task_id=uuid4(), attempt=1, agent_id=uuid4(), agent_version=1, tools=tools,
        limits=Limits(wall_seconds=config.sandbox_timeout - MARGIN), isolation_required="microvm",
        egress_allow=policy.hosts, egress_digest=policy.digest,
    )  # fmt: skip


class Ledger:
    """Counts provisioning attempts across runs and allows ONE live sandbox at a time (a lock file that
    names the process and time; a stale one is removed by hand, never automatically)."""

    def __init__(self, path: Path | None = None, limit: int = MAX_PROVISIONS) -> None:
        self._path = path or LEDGER_PATH
        self._lock = self._path.with_suffix(".lock")
        self._limit = limit
        self._token: str | None = None  # set only while THIS instance holds the lock

    def attempts(self) -> int:
        try:
            return int(json.loads(self._path.read_text()).get("attempts", 0))
        except (OSError, ValueError, AttributeError):
            return 0

    def remaining(self) -> int:
        return max(0, self._limit - self.attempts())

    def acquire(self) -> None:
        """Reserve one provisioning attempt and take the single-sandbox lock, or raise. The lock file names
        its owner by a random token, so only the instance that took it can ever remove it."""
        if self.attempts() >= self._limit:
            raise LiveGateError("live_attempts_exhausted")
        token = secrets.token_hex(16)
        try:
            fd = os.open(self._lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise LiveGateError("live_sandbox_already_running") from None
        try:
            try:
                os.write(
                    fd, json.dumps({"pid": os.getpid(), "at": time.time(), "token": token}).encode()
                )
            finally:
                os.close(fd)
        except BaseException:
            self._lock.unlink(missing_ok=True)  # the file we just created is ours to remove
            raise
        self._token = token
        try:
            self._path.write_text(json.dumps({"attempts": self.attempts() + 1, "at": time.time()}))
        except BaseException:
            self.release()  # no attempt was counted, so do not keep the lock either
            raise

    def reserve_another(self) -> None:
        """Count one more attempt for a second sandbox that runs BESIDE the first, within the same run. Only the
        instance whose token is on the lock may, so another run still cannot start; the limit still applies."""
        try:
            held = json.loads(self._lock.read_text()).get("token")
        except (OSError, ValueError, AttributeError):
            held = None
        if self._token is None or held != self._token:
            raise LiveGateError("live_lock_not_held")
        if self.attempts() >= self._limit:
            raise LiveGateError("live_attempts_exhausted")
        self._path.write_text(json.dumps({"attempts": self.attempts() + 1, "at": time.time()}))

    def release(self) -> None:
        """Remove the lock ONLY if this instance took it and the file still carries its token. A lock that
        another run holds (or that was replaced by hand) is never touched; calling twice is harmless."""
        token, self._token = self._token, None
        if token is None:
            return
        try:
            held = json.loads(self._lock.read_text()).get("token")
        except (OSError, ValueError, AttributeError):
            return  # missing or unreadable: not provably ours
        if held == token:
            self._lock.unlink(missing_ok=True)


def _variable_state(name: str, value: str) -> str:
    if not value.strip():
        return "MISSING"
    if name == "NEXORO_E2B_API_KEY" and not api_key_shape_ok(value):
        return "MALFORMED"  # present, but not shaped like a key (the value is never shown)
    return "set"


def planned_sandboxes(environ: Mapping[str, str]) -> int:
    """How many sandboxes THIS run provisions: 1 with ``NEXORO_LIVE_FIRST_SANDBOX_ONLY=yes``, else the full plan."""
    mode = environ.get(FIRST_ONLY_ENV, "").strip().lower()
    if mode not in ("", "yes"):
        raise LiveGateError("live_first_sandbox_only_invalid")
    return 1 if mode == "yes" else PLAN_SANDBOXES


def readiness(
    environ: Mapping[str, str], *, check_target: bool = False, ledger: Ledger | None = None
) -> list[tuple[str, str]]:
    """(check, state) rows for the owner: set / MISSING / READY / a fixed gate code. Never a value. The
    live-validation gate is checked for the sandboxes THIS run would provision (see ``planned_sandboxes``),
    and the ledger is read (never written) to say whether it can cover them."""
    import importlib.metadata
    import inspect

    rows: list[tuple[str, str]] = [
        (name, _variable_state(name, environ.get(name, ""))) for name in VARIABLES
    ]
    try:
        rows.append(
            (
                "e2b SDK pinned 2.64.0",
                "READY" if importlib.metadata.version("e2b") == "2.64.0" else "MISMATCH",
            )
        )
        from e2b import Template

        inspect.signature(Template.build).bind(
            object(),
            "name",
            cpu_count=2,
            memory_mb=4096,
            api_key="x",
            domain="d",
            api_url="u",
            debug=False,
        )
        rows.append(("Template.build accepts our call", "READY"))
    except Exception:
        rows.append(("e2b SDK / Template.build", "INCOMPATIBLE"))
    try:
        planned: int | None = planned_sandboxes(environ)
    except LiveGateError as refused:
        planned = None
        rows.append(("gate: live validation", refused.code))
    for mode, build, sandboxes in (
        ("gate: template build", True, 0),
        *((("gate: live validation", False, planned),) if planned is not None else ()),
    ):
        try:
            config = require(environ, build=build, sandboxes=sandboxes)
            rows.append(
                (
                    mode,
                    f"READY (cost bound ${config.worst_case_usd:.4f} of cap ${config.spend_cap_usd:.2f})",
                )
            )
        except LiveGateError as refused:
            rows.append((mode, refused.code))
    if planned is not None:
        remaining = (ledger or Ledger()).remaining()
        rows.append(("plan: sandboxes this run would provision", str(planned)))
        rows.append(
            (
                "ledger: provisions remaining for this plan",
                f"{'READY' if remaining >= planned else 'live_attempts_insufficient'} "
                f"({remaining} remaining, {planned} needed, limit {MAX_PROVISIONS})",
            )
        )
    if check_target:
        try:
            verify_target(
                require(
                    {
                        **environ,
                        "NEXORO_LIVE_BUILD_APPROVED": "yes",
                        "NEXORO_LIVE_BUILD_ALLOWANCE_USD": environ.get(
                            "NEXORO_LIVE_BUILD_ALLOWANCE_USD"
                        )
                        or "0.01",
                    },
                    build=True,
                )
            )
            rows.append(("synthetic target serves the fingerprint", "READY"))
        except LiveGateError as refused:
            rows.append(("synthetic target serves the fingerprint", refused.code))
    return rows


if __name__ == "__main__":  # python -m app.sandbox.live_gate [--check-target]
    import sys

    for check, state in readiness(os.environ, check_target="--check-target" in sys.argv):
        print(f"{check}: {state}")  # noqa: T201 - names and fixed states only, never a value
