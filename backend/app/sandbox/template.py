# ruff: noqa: E501 - prose docstrings
"""The E2B template for the browser environment (Stage 3 M2, S5): what is staged into it and how it is
defined and built. NOTHING HERE RUNS A BUILD ON IMPORT. Building is a provider call (an account, compute,
possibly cost) and happens only through ``build`` after ``live_gate.require`` has passed.

The template installs, pinned: Playwright and its Chromium (into ``/opt/nexoro/browsers``), and pydantic
(the bundled driver modules import it). It creates two unprivileged system users, ``nexoro-driver``
(owns the key file and the daemon) and ``nexoro-browser`` (runs Chromium; cannot read the key), installs the
driver bundle plus two shims: ``/opt/nexoro/bin/start`` and ``/opt/nexoro/bin/act``, the contract
``E2BBackend`` depends on, and finally smoke-tests Chromium, headless and then in a window on the virtual screen (S7-T01: ``xvfb`` is
the screen, ``maim`` takes its picture). The shims clear the environment (``env -i``)
so nothing ambient reaches the driver. The image's name resolution is NOT changed: no DNS server is
reachable at runtime (firewall ``dns_servers=[]``), Chromium maps every name but the pinned hosts to
NOTFOUND, and the pinned hosts come from ``/etc/hosts``. (An earlier ``hosts: files`` edit ran before the
downloads and broke the first live build's pip step; it added no enforcement, so it was removed.)

Dependency pins (template only; NOT backend runtime dependencies): ``playwright==1.65.2`` (Apache-2.0,
depends on ``greenlet``) and ``pydantic==2.14.3`` (the version already locked for the backend)."""

import ast
import json
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

PLAYWRIGHT = "playwright==1.65.2"
PYDANTIC = "pydantic==2.14.3"
OPT = "/opt/nexoro"
CPU_COUNT, MEMORY_MB = 2, 4096

SANDBOX = Path(__file__).resolve().parent
BUNDLE = (
    "backend.py", "models.py", "isolation.py", "egress.py", "environment.py", "browser_driver.py",
    "driver_runtime/__init__.py", "driver_runtime/config.py", "driver_runtime/launcher.py",
    "driver_runtime/engine.py", "driver_runtime/server.py", "driver_runtime/client.py",
    "driver_runtime/start.py", "driver_runtime/smoke.py", "driver_runtime/screen.py",
)  # fmt: skip
START_SHIM = f"#!/bin/sh\nexec env -i PATH=/usr/bin:/bin PYTHONPATH={OPT}/lib {OPT}/venv/bin/python -m app.sandbox.driver_runtime.start\n"
ACT_SHIM = f"#!/bin/sh\nexec env -i PATH=/usr/bin:/bin PYTHONPATH={OPT}/lib {OPT}/venv/bin/python -m app.sandbox.driver_runtime.client\n"


# Build-time check of the shipped browser (see ``driver_runtime/smoke.py``): the browser is started exactly as
# ``start`` starts it (same arguments, unprivileged user, its own sandbox ON), Playwright attaches over CDP,
# and a page loads, a link is clicked and history goes back. Local pages only: no network, no key.
SMOKE = f"set -eu; env -i HOME=/root PATH=/usr/bin:/bin PYTHONPATH={OPT}/lib {OPT}/venv/bin/python -m app.sandbox.driver_runtime.smoke"


def stage(dest: Path) -> list[str]:
    """Copy the bundle and the shims into ``dest`` (a fresh directory); returns the staged relative paths."""
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError("stage into an empty directory")
    lib = dest / "lib"
    for relative in BUNDLE:
        target = lib / "app" / "sandbox" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SANDBOX / relative, target)
    for package in (lib / "app", lib / "app" / "sandbox"):
        (package / "__init__.py").write_text(
            ""
        )  # empty on purpose: the real ones import more than the bundle has
    bin_dir = dest / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "start").write_text(START_SHIM, newline="\n")
    (bin_dir / "act").write_text(ACT_SHIM, newline="\n")
    return sorted(
        str(p.relative_to(dest)).replace("\\", "/") for p in dest.rglob("*") if p.is_file()
    )


def missing_from_bundle() -> list[str]:
    """Application modules the bundled files import that the bundle does not contain (must be empty)."""
    have = {"app", "app.sandbox"} | {
        "app.sandbox." + r[:-3].replace("/", ".").removesuffix(".__init__") for r in BUNDLE
    }
    needed: set[str] = set()
    for relative in BUNDLE:
        for node in ast.walk(ast.parse((SANDBOX / relative).read_text(encoding="utf-8"))):
            names = [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
            names += [a.name for a in node.names] if isinstance(node, ast.Import) else []
            needed |= {n for n in names if n == "app" or n.startswith("app.")}
    return sorted(n for n in needed if n not in have)


def definition(context: Path) -> Any:
    """The template (an unbuilt SDK builder). Pure: no network, no provider call."""
    from e2b import Template

    run = "set -eu; "
    return (
        Template(file_context_path=str(context))
        .from_python_image("3.12")
        .apt_install(["util-linux", "ca-certificates", "xvfb", "maim"], no_install_recommends=True)
        .run_cmd(
            run + "for u in nexoro-driver nexoro-browser; do "
            "useradd --system --create-home --home-dir /home/$u --shell /usr/sbin/nologin $u; done; "
            f"mkdir -p {OPT}/bin {OPT}/lib {OPT}/browsers /etc/nexoro /etc/chromium/policies/managed; "
            "chmod 755 /etc/nexoro /etc/chromium/policies/managed",
            user="root",
        )
        .run_cmd(
            run
            + f"python -m venv {OPT}/venv && {OPT}/venv/bin/pip install --no-cache-dir {PLAYWRIGHT} {PYDANTIC}",
            user="root",
        )
        .run_cmd(
            run
            + f"PLAYWRIGHT_BROWSERS_PATH={OPT}/browsers {OPT}/venv/bin/playwright install --with-deps chromium "
            f"&& chmod -R a+rX {OPT}/browsers && rm -rf /var/lib/apt/lists/*",
            user="root",
        )
        .copy("lib", f"{OPT}/lib", user="root")
        .copy("bin", f"{OPT}/bin", user="root")
        .run_cmd(f"chmod 755 {OPT}/bin/start {OPT}/bin/act && chmod -R a+rX {OPT}/lib", user="root")
        .run_cmd(SMOKE, user="root")
    )


BUILD_DEADLINE_SECONDS = (
    1800  # a build that reports nothing final by then is abandoned LOCALLY (it cannot be cancelled)
)


class BuildEvidence:
    """Everything a build reports, as it arrives: one append-only JSON-lines file per build. The file is NEW
    every time (opened with ``x``: an existing file is never overwritten) and a write failure never fails the
    build. The API key is redacted from every row."""

    def __init__(self, directory: Path, secrets: tuple[str, ...] = ()) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        self.path = (
            directory / f"build-{stamp}-{uuid4().hex[:6]}.jsonl"
        )  # two in one instant never collide
        self._file = open(self.path, "x", encoding="utf-8")  # noqa: SIM115 - closed by ``close``
        self._secrets = tuple(s for s in secrets if s)

    def _redact(self, value: Any) -> Any:
        """Redact BEFORE encoding: a secret with a quote or a newline no longer matches once JSON has escaped it."""
        if isinstance(value, str):
            for secret in self._secrets:
                value = value.replace(secret, "[redacted]")
            return value
        if isinstance(value, dict):
            return {k: self._redact(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self._redact(v) for v in value]
        return value

    def write(self, **row: Any) -> None:
        line = json.dumps({"at": datetime.now(UTC).isoformat(), **self._redact(row)}, default=str)
        for secret in self._secrets:
            line = line.replace(secret, "[redacted]")
        try:
            self._file.write(line + "\n")
            self._file.flush()
        except (OSError, ValueError):
            pass  # bookkeeping must never decide the build

    def log(self, entry: Any) -> None:
        self.write(
            event="log", time=entry.timestamp.isoformat(), level=entry.level, message=entry.message
        )

    def close(self) -> None:
        try:
            self._file.close()
        except OSError:
            pass


def failure_summary(error: BaseException, secret: str) -> str:
    """One bounded line for the console: the error type and its text with the key removed. The default
    traceback is never printed, because an HTTP library may quote a header value (the key) in its message."""
    text = str(error).replace(secret, "[redacted]") if secret else str(error)
    return f"{type(error).__name__}: {text[:300]}"


def build(name: str, *, environ: Any, workdir: Path, evidence_dir: Path | None = None) -> Any:
    """Build the template ONCE. A PROVIDER CALL: refuses unless the live gate passed (see ``live_gate``).
    There is no retry here or in the SDK call: a failed or abandoned build is diagnosed (``template_diag``,
    read-only) and rebuilt only on a new, explicit authorization."""
    from e2b import Template

    from app.sandbox import live_gate

    gate = live_gate.require(environ, build=True)
    live_gate.verify_target(
        gate
    )  # the plan's target must already be ready: no build for a run that cannot happen
    context = workdir / "template-context"
    stage(context)
    evidence = (
        BuildEvidence(evidence_dir, (gate.api_key.get_secret_value(),)) if evidence_dir else None
    )
    started = time.monotonic()
    if evidence:
        evidence.write(event="submitted", name=name, cpu_count=CPU_COUNT, memory_mb=MEMORY_MB)
    try:
        info = Template.build(
            definition(context), name, cpu_count=CPU_COUNT, memory_mb=MEMORY_MB,
            on_build_logs=evidence.log if evidence else None,
            api_key=gate.api_key.get_secret_value(), domain="e2b.app", api_url="https://api.e2b.app", debug=False,
        )  # fmt: skip
    except BaseException as failed:
        if evidence:
            evidence.write(
                event="failed", error_type=type(failed).__name__, message=str(failed)[:500],
                seconds=round(time.monotonic() - started, 1),
            )  # fmt: skip
            evidence.close()
        raise
    if evidence:
        evidence.write(
            event="finished", status="ready", template_id=info.template_id, build_id=info.build_id,
            seconds=round(time.monotonic() - started, 1),
        )  # fmt: skip
        evidence.close()
    return info


def stall_handler(
    evidence_dir: Path, exit_now: Callable[[int], None], printer: Callable[[str], None]
) -> Callable[[], None]:
    """What the watchdog does at the deadline: say so (to the console and, if there is one, the newest
    evidence file), then leave. The E2B build itself keeps running; ``template_diag`` shows its state."""

    def stalled() -> None:
        newest = max(
            evidence_dir.glob("build-*.jsonl"), default=None, key=lambda p: p.stat().st_mtime
        )
        if newest is not None:
            try:
                with open(newest, "a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            {
                                "at": datetime.now(UTC).isoformat(),
                                "event": "stalled",
                                "deadline_seconds": BUILD_DEADLINE_SECONDS,
                            }
                        )
                        + "\n"
                    )
            except OSError:
                pass
        printer(
            f"build abandoned locally after {BUILD_DEADLINE_SECONDS}s with no final status: run template_diag (read-only)"
        )
        exit_now(3)

    return stalled


if __name__ == "__main__":  # python -m app.sandbox.template <name>   (a PROVIDER CALL: gated)
    import os
    import sys
    import tempfile
    import threading

    from app.sandbox.live_gate import LiveGateError, configured_api_key

    evidence_dir = Path(tempfile.gettempdir()) / "nexoro-template-build"
    print(f"evidence directory: {evidence_dir}")  # noqa: T201
    watchdog = threading.Timer(BUILD_DEADLINE_SECONDS, stall_handler(evidence_dir, os._exit, print))
    watchdog.daemon = True
    watchdog.start()
    try:
        with tempfile.TemporaryDirectory() as work:
            info = build(
                sys.argv[1] if len(sys.argv) > 1 else "nexoro-browser",
                environ=os.environ,
                workdir=Path(work),
                evidence_dir=evidence_dir,
            )
        print(f"built template {info.template_id} build {info.build_id}")  # noqa: T201 - ids only
    except LiveGateError as refused:
        print(f"refused: {refused.code}")  # noqa: T201
        raise SystemExit(2) from None
    except (
        Exception
    ) as failed:  # no traceback: an HTTP library can quote a header value, which is the key
        print(f"build failed: {failure_summary(failed, configured_api_key(os.environ))}")  # noqa: T201
        raise SystemExit(1) from None
