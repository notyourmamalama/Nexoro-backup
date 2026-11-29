# ruff: noqa: E501, S101, F811
# mypy: disable-error-code="no-untyped-call,attr-defined"
"""LIVE: a REAL NVIDIA NIM model works on an uploaded business PDF through the whole document workflow on the
real API, the production worker, real file storage and a disposable LOCAL PostgreSQL.

Two separate scenarios (see doc_scenarios.py), each its own test and its own run:

* ``direct``      the Lead reads the document itself and attaches a report (no delegation expected);
* ``delegation``  Lead -> Research Agent (child task, page-specific quoted findings, persisted and verified)
                  -> Lead consolidation -> report.

Every run is classified: ``ok`` / ``model_deviated`` (platform fine, the model chose another route; the test
still FAILS because the scenario's goal was not exercised) / ``platform_failure``. The evidence JSON records
the classification and reasons, so a failed run is never ambiguous.

SKIPPED by default. It makes PAID provider calls, so it runs only when ALL of these are set in your own shell
(nothing here prints a credential):

    NVIDIA_API_KEY
    NEXORO_LIVE_MODEL          the NIM model id used for every tier alias
    NEXORO_LIVE_ALLOW_PAID=1   you accept the model calls below
    NEXORO_LIVE_MAX_CALLS      hard cap on model calls PER TEST (default 12)
    NEXORO_NVIDIA_OPTIONS      optional, e.g. {"chat_template_kwargs":{"enable_thinking":false}}
    NEXORO_IT_PG_BIN           a local PostgreSQL 17 (initdb, pg_ctl, postgres)

Expected calls: direct 2-3; delegation Lead 1-2 + Research Agent 1 + consolidation 2 = 4-6 (each carrying the
roster and the pages, roughly 2-4k input tokens). The Meter refuses every call after NEXORO_LIVE_MAX_CALLS.
Nothing else is real: no E2B, no remote database. Evidence: one NEW json file per run in the temp folder.
Run one scenario: pytest tests/live/test_nim_documents_pg_live.py -s -k delegation   (or -k direct)
NEXORO_LIVE_DRYRUN=1 runs the same tests with the scripted model: no key, no network, no cost."""

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.agents.models import AgentUpdate
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.openai_compat import OpenAICompatibleProvider, request_options
from tests.conftest import REAL_TEMP
from tests.live.doc_scenarios import DELEGATION, DIRECT, PAGES, classify
from tests.live.test_nim_delegation_pg_live import Meter
from tests.pdf_support import make_pdf, page_texts
from tests.pg_support import principal_of, rows
from tests.test_pg_documents import Product
from tests.test_pg_integration import Stack, pg_cluster, stack  # noqa: F401 - the shared fixtures

KEY_VARIABLE = "NVIDIA_API_KEY"
MODEL = os.environ.get("NEXORO_LIVE_MODEL", "").strip()
DRYRUN = os.environ.get("NEXORO_LIVE_DRYRUN") == "1"
CONFIGURED = DRYRUN or bool(
    os.environ.get(KEY_VARIABLE) and MODEL and os.environ.get("NEXORO_LIVE_ALLOW_PAID") == "1"
)

pytestmark = [
    pytest.mark.pgreal,
    pytest.mark.skipif(
        not CONFIGURED,
        reason="live NIM test: needs NVIDIA_API_KEY, NEXORO_LIVE_MODEL and NEXORO_LIVE_ALLOW_PAID=1",
    ),
]

QUOTES = {  # exact fragments of PAGES, used only by the scripted model
    1: "Revenue grew twelve percent to 4.2 million dollars",
    2: "accounts for 38 percent of revenue",
    3: "open two regional offices next year",
}


def _run(
    scenario: dict[str, Any],
    stack: Stack,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    script: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Runs one scenario end to end and returns (evidence, calls made). ``script`` (dry run only) picks what
    the scripted model does: the scenario's own route, or "direct" to play a model that deviates."""
    max_calls = int(os.environ.get("NEXORO_LIVE_MAX_CALLS", "12"))
    monkeypatch.setattr("tests.live.test_nim_delegation_pg_live.MAX_CALLS", max_calls)
    routes = {
        tier: [{"provider": "nvidia", "model": MODEL, "tier": tier}]
        for tier in ("nano", "worker", "boss")
    }
    real = (
        None
        if DRYRUN
        else OpenAICompatibleProvider(
            SecretStr(os.environ[KEY_VARIABLE]), options=request_options(os.environ)
        )
    )
    if DRYRUN:  # belt and braces: no code path may reach the real provider in a dry run

        def _forbidden(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("a dry run must never call the real provider")

        monkeypatch.setattr(OpenAICompatibleProvider, "complete", _forbidden)
    holder: dict[str, Any] = {}

    class _Late:
        """Resolves the provider after the Product exists, so the Meter is in place when the gateway is built."""

        name = "late"

        def complete(self, request: Any) -> Any:
            return holder["inner"].complete(request)

    meter = Meter(_Late())  # type: ignore[arg-type]
    monkeypatch.setitem(
        SUPPORTED_PROVIDERS, "nvidia", lambda key: meter
    )  # BEFORE the runtime is built
    p = Product(
        stack,
        monkeypatch,
        tmp_path,
        NEXORO_MODEL_ROUTES=json.dumps(routes),
        NEXORO_PROVIDER_KEY_VARIABLES=json.dumps({"nvidia": KEY_VARIABLE}),
        **{KEY_VARIABLE: os.environ.get(KEY_VARIABLE, "dry-run-not-a-key")},
    )
    holder["inner"] = p.brain if DRYRUN else real
    owner, tenant = p.team.a_owner, p.team.a_owner.tenant
    p.team.agents.update(
        principal_of(owner),
        p.team.lead_a,
        AgentUpdate(instructions="You are the Lead Agent." + scenario["lead_rule"]),
    )
    evidence: dict[str, Any] = {
        "scenario": scenario["name"],
        "model": MODEL,
        "provider": "nvidia",
        "request": scenario["request"],
    }
    try:
        conversation = p.conversation()
        pdf = make_pdf(PAGES)
        up = p.upload(conversation, "Northwind FY2025 Review.pdf", pdf, "application/pdf")
        assert up.status_code == 201, up.text
        file_id = up.json()["id"]
        p.process()
        info = p.get(owner, tenant, f"/files/{file_id}").json()
        evidence["upload"] = {"file_id": file_id, "bytes": len(pdf), "status": info["status"]}
        assert info["status"] == "ready", info
        if DRYRUN:  # script the model's route
            report = {
                "title": "Dry Run Report",
                "sections": [
                    {"heading": "Findings", "content": "Acme Retail is 38 percent of revenue."}
                ],
                "sources": [{"attachment_id": file_id, "page": n} for n in (1, 2, 3)],
            }
            if (script or scenario["name"]) == "direct":
                p.brain.direct_report = report
            else:
                p.brain.report, p.brain.pages = report, [1, 2, 3]
                p.brain.findings = {
                    "findings": [
                        {
                            "claim": f"Finding from page {n}",
                            "evidence": [{"attachment_id": file_id, "page": n, "quote": q}],
                        }
                        for n, q in QUOTES.items()
                    ]
                }
        extraction = rows(
            stack.cluster,
            "SELECT page_count, pages FROM nexoro.file_extractions WHERE file_id = %s",
            [UUID(file_id)],
        )[0]
        pages = {int(x["page"]): str(x["text"]) for x in extraction[1]}
        evidence["extraction"] = {"pages": extraction[0]}

        began = time.monotonic()
        sent = p.turn(conversation, scenario["request"], [file_id])
        assert sent.status_code == 201, sent.text
        root_task = sent.json()["task_id"]
        p.process()
        evidence["workflow_ms"] = int((time.monotonic() - began) * 1000)
        evidence["calls"] = meter.calls
        evidence["tokens"] = {
            "input": sum(c.get("input_tokens", 0) for c in meter.calls),
            "output": sum(c.get("output_tokens", 0) for c in meter.calls),
        }
        tasks = rows(
            stack.cluster,
            "SELECT id, parent_task_id, agent_id, status, depth, origin, error_code, idempotency_key FROM nexoro.tasks WHERE tenant_id = %s ORDER BY created_at, id",
            [tenant],
        )
        evidence["tasks"] = [
            {
                "id": str(t[0]),
                "parent": str(t[1]) if t[1] else None,
                "agent": str(t[2]),
                "status": t[3],
                "depth": t[4],
                "origin": t[5],
                "error": t[6],
                "key": t[7],
            }
            for t in tasks
        ]
        evidence["executions"] = [
            {"task": str(r[0]), "worker": r[1], "status": r[2]}
            for r in rows(
                stack.cluster,
                "SELECT task_id, worker, status FROM nexoro.sandbox_executions WHERE tenant_id = %s ORDER BY opened_at",
                [tenant],
            )
        ]
        kids = [t for t in tasks if t[1] is not None and str(t[1]) == root_task]
        evidence["delegated_to_research_agent"] = bool(kids) and kids[0][2] == p.team.research_a
        findings: dict[str, Any] = {}
        if kids:
            step = rows(
                stack.cluster,
                "SELECT output FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order LIMIT 1",
                [kids[0][0]],
            )[0][0]
            findings = (step or {}).get("findings", {})
            evidence["specialist"] = {
                "task": str(kids[0][0]),
                "structured": findings.get("structured"),
                "verified": findings.get("verified"),
                "unverified": findings.get("unverified"),
                "missing": findings.get("missing"),
            }
        evidence["citation_checks"] = [
            {
                "file": ref["attachment_id"] == file_id,
                "page": int(ref["page"]),
                "quote_on_page": re.sub(r"\s+", " ", str(ref["quote"])).strip().lower()
                in re.sub(r"\s+", " ", pages.get(int(ref["page"]), "")).lower(),
            }
            for item in findings.get("verified") or []
            for ref in item["evidence"]
        ]
        messages = p.messages(conversation)
        agent_messages = [m for m in messages if m["role"] == "agent"]
        evidence["final_answer"] = agent_messages[-1]["content"][:2000] if agent_messages else None
        generated = [a for m in messages for a in m["attachments"] if a["direction"] == "generated"]
        evidence["report"] = [
            {
                "file_id": g["id"],
                "filename": g["filename"],
                "status": g["status"],
                "bytes": g["size_bytes"],
            }
            for g in generated
        ]
        if generated:
            report_dl = p.get(owner, tenant, f"/files/{generated[0]['id']}/content")
            original = p.get(owner, tenant, f"/files/{file_id}/content")
            evidence["downloads"] = {
                "report_ok": report_dl.status_code == 200
                and report_dl.content.startswith(b"%PDF-"),
                "original_identical": original.content == pdf,
            }
            evidence["report_text"] = " ".join(page_texts(report_dl.content))[:1500]
        outcome, reasons = classify(scenario["name"], evidence)
        evidence["classification"] = {"outcome": outcome, "reasons": reasons}
        return evidence, len(meter.calls)
    finally:
        out = Path(REAL_TEMP) / f"nexoro-nim-documents-live-{uuid4().hex[:12]}.json"
        out.write_text(
            json.dumps(evidence, indent=1, default=str), encoding="utf-8"
        )  # a NEW file per run
        print("\nEVIDENCE:", out)
        print(
            json.dumps(
                {
                    k: evidence.get(k)
                    for k in (
                        "scenario",
                        "model",
                        "workflow_ms",
                        "tokens",
                        "classification",
                        "downloads",
                    )
                },
                default=str,
            )
        )
        p.close()


def _verdict(evidence: dict[str, Any], calls: int) -> None:
    outcome, reasons = evidence["classification"]["outcome"], evidence["classification"]["reasons"]
    assert outcome == "ok", f"{outcome.upper()}: {reasons} (see the evidence file)"
    assert calls <= int(os.environ.get("NEXORO_LIVE_MAX_CALLS", "12"))


def test_direct_report_scenario_the_lead_reads_the_pdf_and_attaches_a_grounded_report(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evidence, calls = _run(DIRECT, stack, monkeypatch, tmp_path)
    _verdict(evidence, calls)
    assert evidence["report"] and not evidence["delegated_to_research_agent"]


def test_delegation_scenario_lead_to_research_agent_to_consolidated_report(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evidence, calls = _run(DELEGATION, stack, monkeypatch, tmp_path)
    _verdict(evidence, calls)
    assert evidence["delegated_to_research_agent"] and evidence["specialist"]["verified"]
    assert evidence["citation_checks"] and evidence["report"]


@pytest.mark.skipif(not DRYRUN, reason="dry run only: plays a model that picks the wrong route")
def test_dry_run_a_model_that_skips_delegation_is_reported_as_deviation_not_as_a_pass_or_a_platform_bug(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evidence, _ = _run(DELEGATION, stack, monkeypatch, tmp_path, script="direct")
    assert evidence["classification"]["outcome"] == "model_deviated", evidence["classification"]
    assert any("did not delegate" in r for r in evidence["classification"]["reasons"])
