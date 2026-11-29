# ruff: noqa: E501
"""Scenario definitions and the outcome classifier for the live document test.

Pure data and functions (no database, no network), so the classification is itself regression-tested
offline (tests/test_live_doc_classifier.py). A live run is exactly one of:

* ``ok``                  the scenario's workflow completed and every check held;
* ``model_deviated``      the platform worked but the model chose another valid route (for example reported
                          directly when the scenario required specialist research). Reported, never hidden:
                          the scenario still FAILS, because its goal was not exercised;
* ``platform_failure``    something in the platform is wrong (a task failed, a citation that was marked
                          verified is not on the page, a download is broken, ...).
"""

import re
from typing import Any

PAGES = [
    "Northwind Traders - FY2025 Business Review. Revenue grew twelve percent to 4.2 million dollars, "
    "driven by wholesale demand in the northern region. Gross margin held at 41 percent. Headcount rose "
    "from 31 to 38 employees during the year.",
    "Risks and Concentration. The largest customer, Acme Retail, accounts for 38 percent of revenue and its "
    "supply contract expires in March. Two suppliers provide 70 percent of inventory, and a single "
    "warehouse handles all fulfilment.",
    "Outlook and Plans. Management plans to open two regional offices next year and to renegotiate the Acme "
    "Retail agreement before it expires. Capital expenditure is budgeted at 600 thousand dollars, funded "
    "from operating cash flow.",
]

# Scenario "direct": the Lead may read the document itself and attach a report; no delegation is expected.
DIRECT = {
    "name": "direct",
    "request": "Analyse this document, identify the important business findings, and prepare a one-page report for me.",
    "lead_rule": (
        " When the customer attaches a document and asks for a report, read the document yourself, do NOT "
        "delegate, and attach the report with create_report, listing only pages you actually used as sources."
    ),
    "expects_children": False,
}

# Scenario "delegation": the request itself demands specialist research with page-specific quoted evidence.
DELEGATION = {
    "name": "delegation",
    "request": (
        "Have the Research Agent research the attached document. It must return at least three findings, "
        "each backed by a page-specific evidence quote (the page number and an exact quote copied from that "
        "page), covering at least two different pages. Then consolidate ONLY its verified findings into a "
        "one-page report that cites those pages."
    ),
    "lead_rule": (
        " When the customer attaches documents you never analyse them yourself: you delegate the analysis to "
        "the Research Agent with delegate_task, passing the attachment (attachments argument) and asking for "
        "findings with page evidence and exact quotes. After its results arrive, write the final answer and "
        "attach the requested report with create_report, citing only pages the verified findings gave."
    ),
    "expects_children": True,
}
SCENARIOS = {s["name"]: s for s in (DIRECT, DELEGATION)}

MIN_FINDINGS, MIN_PAGES = 3, 2


def cited_pages(report_text: str) -> set[int]:
    """Pages named in the report's "Sources" section ("..., page 2")."""
    tail = report_text.split("Sources", 1)[-1]
    return {int(n) for n in re.findall(r"page\s+(\d+)", tail, flags=re.IGNORECASE)}


def classify(scenario: str, ev: dict[str, Any]) -> tuple[str, list[str]]:
    """(outcome, reasons). Platform failures take precedence over model deviation."""
    platform: list[str] = []
    model: list[str] = []
    expects = bool(SCENARIOS[scenario]["expects_children"])
    tasks = ev.get("tasks", [])
    if (ev.get("upload") or {}).get("status") != "ready":
        platform.append("the upload was not extracted to ready")
    bad = [t for t in tasks if t["status"] != "completed" or t.get("error")]
    if bad:
        platform.append(
            f"tasks not completed cleanly: {[(t['id'], t['status'], t.get('error')) for t in bad]}"
        )
    if not ev.get("calls"):
        platform.append("the metered provider saw no call")
    children = [t for t in tasks if t.get("parent")]
    delegated = bool(ev.get("delegated_to_research_agent"))
    if children and not delegated:
        platform.append("a child task exists but not for the Research Agent")
    if delegated:
        spec = ev.get("specialist") or {}
        if spec.get("structured") is not True:
            platform.append("the specialist's reply was not structured findings")
        if not any(
            e.get("task") == spec.get("task") and e.get("status") == "completed"
            for e in ev.get("executions", [])
        ):
            platform.append("no completed execution is recorded for the specialist task")
        for check in ev.get("citation_checks", []):
            if not (check["file"] and check["quote_on_page"]):
                platform.append(f"a citation marked verified is not on the page: {check}")
        if spec.get("verified") and not ev.get("citation_checks"):
            platform.append("verified findings carried no evidence")
    for item in ev.get("report", []):
        if item["status"] != "ready":
            platform.append(f"the generated report is {item['status']}")
    if ev.get("report") and ev.get("downloads") != {"report_ok": True, "original_identical": True}:
        platform.append(f"downloads are broken: {ev.get('downloads')}")
    if platform:
        return "platform_failure", platform

    # the platform behaved; did the scenario's goal get exercised?
    if expects and not delegated:
        model.append(
            "the model did not delegate to the Research Agent (it chose the direct-report route)"
        )
    if not expects and children:
        model.append("the model delegated although the scenario expects a direct report")
    if not ev.get("report"):
        model.append("the model attached no report")
    if expects and delegated:
        spec = ev.get("specialist") or {}
        verified = spec.get("verified") or []
        pages = {int(r["page"]) for item in verified for r in item["evidence"]}
        if len(verified) < MIN_FINDINGS:
            model.append(f"fewer than {MIN_FINDINGS} verified findings ({len(verified)})")
        if len(pages) < MIN_PAGES:
            model.append(f"verified evidence covers fewer than {MIN_PAGES} pages ({sorted(pages)})")
        extra = cited_pages(ev.get("report_text", "")) - pages
        if ev.get("report") and extra:
            model.append(f"the report cites pages no verified finding gave: {sorted(extra)}")
        if not any("create_report" in c.get("tools", []) for c in ev.get("calls", [])):
            model.append("the Lead never called create_report during consolidation")
    return ("model_deviated", model) if model else ("ok", [])
