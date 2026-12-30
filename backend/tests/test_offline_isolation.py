# ruff: noqa: E501
"""Offline isolation and build-context safety: no offline test can reach E2B, a template build requests ZERO
sandboxes, the live-validation gate is checked for the sandboxes THIS run provisions, and the staged build
context holds exactly the intended runtime files and nothing secret."""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import e2b
import pytest
from e2b.template.types import BuildInfo

from app.sandbox import live_gate, template, template_diag
from app.sandbox.live_gate import FIRST_ONLY_ENV, Ledger, readiness
from tests.conftest import OfflineE2BCall
from tests.test_template_build import ENV

# ---------------------------------------------------------------------------- no real provider calls


@pytest.mark.parametrize(
    "call",
    [
        lambda: e2b.Sandbox.create(api_key="k"),
        lambda: e2b.Sandbox.kill("sbx", api_key="k"),
        lambda: e2b.Sandbox.get_info("sbx", api_key="k"),
        lambda: e2b.Sandbox.list(api_key="k").next_items(),
        lambda: e2b.Template.exists("nexoro-browser", api_key="k"),
        lambda: e2b.Template.get_build_status(
            BuildInfo(alias="n", name="n", template_id="t", build_id="b", tags=[]), api_key="k"
        ),
        lambda: template_diag.sdk_port("k"),
    ],
)
def test_every_real_provider_entry_point_is_blocked_in_offline_tests(call: Any) -> None:
    with pytest.raises(OfflineE2BCall):
        call()


def test_the_guard_is_not_an_exception_so_no_sdk_handler_can_hide_it() -> None:
    assert not issubclass(OfflineE2BCall, Exception)


# ---------------------------------------------------------------------------- zero vs one vs two sandboxes


def test_a_template_build_requests_zero_sandboxes_and_creates_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested: list[dict[str, Any]] = []
    created: list[object] = []
    real_require = live_gate.require

    def spy(environ: Any, **kw: Any) -> Any:
        requested.append(kw)
        return real_require(environ, **kw)

    monkeypatch.setattr(live_gate, "require", spy)
    monkeypatch.setattr(live_gate, "verify_target", lambda gate: None)
    monkeypatch.setattr(e2b.Sandbox, "create", staticmethod(lambda *a, **k: created.append(k)))
    monkeypatch.setattr(
        e2b.Template,
        "build",
        staticmethod(lambda *a, **k: SimpleNamespace(template_id="t", build_id="b")),
    )
    template.build("nexoro-browser", environ=ENV, workdir=tmp_path / "w")
    assert requested == [{"build": True}]  # build=True and NO sandboxes (the default is 0)
    assert created == []


def test_the_gate_is_checked_for_the_sandboxes_this_run_provisions(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.json", 5)
    (tmp_path / "ledger.json").write_text('{"attempts": 4, "at": 0}')  # the real state, as a copy
    env = {**ENV, "NEXORO_LIVE_MAX_PROVISIONS": "1"}  # the gate allows ONE provision

    full = dict(readiness(env, ledger=ledger))
    assert full["plan: sandboxes this run would provision"] == "2"
    assert full["gate: live validation"] == "live_attempts_insufficient"  # two do not fit one
    assert full["ledger: provisions remaining for this plan"].startswith(
        "live_attempts_insufficient (1 remaining, 2 needed"
    )

    single = dict(readiness({**env, FIRST_ONLY_ENV: "yes"}, ledger=ledger))
    assert single["plan: sandboxes this run would provision"] == "1"
    assert single["gate: live validation"].startswith("READY")
    assert (
        single["ledger: provisions remaining for this plan"]
        == f"READY (1 remaining, 1 needed, limit {live_gate.MAX_PROVISIONS})"
    )
    assert single[FIRST_ONLY_ENV] == "set"


def test_a_typo_in_the_mode_is_reported_and_plans_nothing(tmp_path: Path) -> None:
    rows = dict(readiness({**ENV, FIRST_ONLY_ENV: "true"}, ledger=Ledger(tmp_path / "l.json", 5)))
    assert rows["gate: live validation"] == "live_first_sandbox_only_invalid"
    assert "plan: sandboxes this run would provision" not in rows


def test_readiness_only_reads_the_ledger(tmp_path: Path) -> None:
    counter = tmp_path / "ledger.json"
    counter.write_text('{"attempts": 4, "at": 7}')
    readiness({**ENV, FIRST_ONLY_ENV: "yes"}, ledger=Ledger(counter, 5))
    assert (
        counter.read_text() == '{"attempts": 4, "at": 7}'
        and not (tmp_path / "ledger.lock").exists()
    )


# ---------------------------------------------------------------------------- the build context


def test_the_staged_build_context_is_exactly_the_intended_runtime_files(tmp_path: Path) -> None:
    staged = set(template.stage(tmp_path / "ctx"))
    expected = {f"lib/app/sandbox/{relative}" for relative in template.BUNDLE} | {
        "lib/app/__init__.py",
        "lib/app/sandbox/__init__.py",
        "bin/start",
        "bin/act",
    }
    assert (
        staged == expected
    )  # nothing extra can ride along: no env file, no worktree file, no test, no doc
    on_disk = {
        str(p.relative_to(tmp_path / "ctx")).replace("\\", "/")
        for p in (tmp_path / "ctx").rglob("*")
        if p.is_file()
    }
    assert on_disk == expected


SECRET_SHAPES = [
    re.compile(
        r"(?i)(api[_-]?key|secret|passw(or)?d|token)\s*[=:]\s*['\"][A-Za-z0-9_\-]{12,}['\"]"
    ),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"postgres(ql)?://\S+:\S+@"),
    re.compile(r"\b(sk|e2b)_[A-Za-z0-9]{16,}\b"),
]


def test_nothing_in_the_staged_context_looks_like_a_credential_or_names_one(tmp_path: Path) -> None:
    staged = template.stage(tmp_path / "ctx")
    for relative in staged:
        text = (tmp_path / "ctx" / relative).read_text(encoding="utf-8")
        assert not any(shape.search(text) for shape in SECRET_SHAPES), relative
        assert (
            "E2B_API_KEY" not in text and ".env" not in relative and "NEXORO_LIVE_" not in text
        ), relative


def test_the_dependency_pins_and_install_order_are_what_the_build_log_proved(
    tmp_path: Path,
) -> None:
    from e2b import Template

    template.stage(tmp_path / "ctx")
    steps = [
        line
        for line in Template.to_dockerfile(template.definition(tmp_path / "ctx")).splitlines()
        if line.strip()
    ]
    kinds = [re.split(r"\s", line, maxsplit=1)[0] for line in steps]
    assert kinds == ["FROM", "RUN", "RUN", "RUN", "RUN", "COPY", "COPY", "RUN", "RUN"]
    assert steps[0] == "FROM python:3.12"
    assert (
        "playwright==1.65.2" in steps[3]
        and "pydantic==2.14.3" in steps[3]
        and "pip install" in steps[3]
    )
    assert (
        "playwright install --with-deps chromium" in steps[4]
    )  # after pip, before the driver is copied
    assert steps[5] == "COPY lib /opt/nexoro/lib" and steps[6] == "COPY bin /opt/nexoro/bin"
    assert steps[-1].endswith("app.sandbox.driver_runtime.smoke")  # the smoke test is last
    assert (
        "apt-get install" in steps[1] and "--no-install-recommends" in steps[1]
    )  # nothing unpinned beyond the base
