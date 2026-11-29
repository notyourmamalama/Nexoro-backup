# ruff: noqa: E501, S101
"""The live document test's outcome classifier, offline: it must tell a pass, a model that chose another
route, and a real platform failure apart. Synthetic evidence only; no database, no network."""

import copy
from typing import Any

from tests.live.doc_scenarios import classify

FILE = "f1"


def Q(n: int) -> dict[str, Any]:  # noqa: N802
    return {"attachment_id": FILE, "page": n, "quote": "q"}


def _delegated() -> dict[str, Any]:
    return {
        "upload": {"status": "ready"},
        "calls": [
            {"tools": ["delegate_task"]},
            {"tools": []},
            {"tools": ["create_report"]},
            {"tools": []},
        ],
        "tasks": [
            {"id": "root", "parent": None, "status": "completed", "error": None},
            {"id": "kid", "parent": "root", "status": "completed", "error": None},
        ],
        "executions": [{"task": "kid", "worker": "w", "status": "completed"}],
        "delegated_to_research_agent": True,
        "specialist": {
            "task": "kid",
            "structured": True,
            "verified": [{"evidence": [Q(1)]}, {"evidence": [Q(2)]}, {"evidence": [Q(3)]}],
        },
        "citation_checks": [{"file": True, "page": n, "quote_on_page": True} for n in (1, 2, 3)],
        "report": [{"status": "ready"}],
        "downloads": {"report_ok": True, "original_identical": True},
        "report_text": "Report Sources a.pdf, page 1 a.pdf, page 3",
    }


def _direct() -> dict[str, Any]:
    ev = _delegated()
    ev.update(
        calls=[{"tools": ["create_report"]}, {"tools": []}],
        tasks=[{"id": "root", "parent": None, "status": "completed", "error": None}],
        executions=[],
        delegated_to_research_agent=False,
        citation_checks=[],
    )
    ev.pop("specialist")
    return ev


def test_a_complete_delegation_and_a_complete_direct_report_are_both_ok() -> None:
    assert classify("delegation", _delegated()) == ("ok", [])
    assert classify("direct", _direct()) == ("ok", [])


def test_a_direct_report_in_the_delegation_scenario_is_model_deviation_not_ok() -> None:
    outcome, reasons = classify("delegation", _direct())
    assert outcome == "model_deviated" and any("did not delegate" in r for r in reasons)


def test_delegating_in_the_direct_scenario_is_model_deviation() -> None:
    assert classify("direct", _delegated())[0] == "model_deviated"


def test_thin_specialist_evidence_is_deviation() -> None:
    ev = _delegated()
    ev["specialist"]["verified"] = [{"evidence": [Q(2)]}]
    ev["citation_checks"] = ev["citation_checks"][:1]
    outcome, reasons = classify("delegation", ev)
    assert outcome == "model_deviated" and len(reasons) >= 2  # too few findings and too few pages


def test_a_report_citing_an_unverified_page_is_deviation() -> None:
    ev = _delegated()
    ev["report_text"] = "Sources a.pdf, page 9"
    assert classify("delegation", ev)[0] == "model_deviated"


def test_a_missing_report_is_deviation() -> None:
    ev = _delegated()
    ev["report"], ev["downloads"] = [], None
    ev["calls"] = [{"tools": ["delegate_task"]}]
    assert classify("delegation", ev)[0] == "model_deviated"


def _failure(mutate: Any) -> tuple[str, list[str]]:
    ev = copy.deepcopy(_delegated())
    mutate(ev)
    return classify("delegation", ev)


def test_platform_faults_are_never_blamed_on_the_model() -> None:
    cases = [
        lambda e: e["tasks"][1].update(status="failed", error="boom"),
        lambda e: e["executions"].clear(),
        lambda e: e["specialist"].update(structured=False),
        lambda e: e["citation_checks"][0].update(
            quote_on_page=False
        ),  # "verified" but not on the page
        lambda e: e["report"][0].update(status="failed"),
        lambda e: e.update(downloads={"report_ok": False, "original_identical": True}),
        lambda e: e["upload"].update(status="failed"),
        lambda e: e.update(calls=[]),
    ]
    for mutate in cases:
        assert _failure(mutate)[0] == "platform_failure"


def test_a_platform_fault_wins_over_a_deviation() -> None:
    ev = _direct()
    ev["tasks"][0]["status"] = "failed"
    assert classify("delegation", ev)[0] == "platform_failure"
