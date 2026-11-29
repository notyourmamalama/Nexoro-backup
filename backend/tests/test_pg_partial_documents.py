# mypy: disable-error-code="no-untyped-call,attr-defined"
# ruff: noqa: E501, S101, F811
"""Partial extraction end to end on a REAL local PostgreSQL: a document known to be incomplete is never
labelled ``ready``, keeps the text that was read, tells the Lead and the customer, and cannot make a report
claim full coverage. Only the model is scripted."""

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.pdf_support import damaged_index_pdf, make_pdf, page_texts
from tests.pg_support import rows, scalar
from tests.test_pg_documents import PAGES, Product, product  # noqa: F401 - the shared fixture
from tests.test_pg_integration import Stack, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal
DAMAGED = "This PDF is damaged and had to be repaired to be read"


def _processed(p: Product, conversation: str, data: bytes, name: str = "doc.pdf") -> dict[str, Any]:
    made = p.upload(conversation, name, data, "application/pdf")
    assert made.status_code == 201, made.text
    p.process()
    return dict(p.get(p.team.a_owner, p.team.a_owner.tenant, f"/files/{made.json()['id']}").json())


def _report(file_id: str, page: int = 1) -> dict[str, Any]:
    return {
        "title": "Partial Report",
        "sections": [{"heading": "Findings", "content": "Revenue grew twelve percent."}],
        "sources": [{"attachment_id": file_id, "page": page}],
    }


def test_a_repaired_pdf_is_partial_persisted_with_its_text_visible_and_the_original_downloadable(
    product: Product,
) -> None:
    c, owner, tenant = product.conversation(), product.team.a_owner, product.team.a_owner.tenant
    data = damaged_index_pdf(PAGES)
    info = _processed(product, c, data)
    assert info["status"] == "partial" and info["error_code"] == "repaired_structure"
    assert DAMAGED in info["status_text"]  # the customer-facing reason, for the client to show
    ext = rows(
        product.stack.cluster,
        "SELECT status, page_count, error_code, metadata FROM nexoro.file_extractions WHERE file_id = %s",
        [UUID(info["id"])],
    )[0]
    assert (ext[0], ext[1], ext[2]) == ("partial", 3, "repaired_structure")
    assert ext[3]["partial_reasons"] == ["repaired_structure"] and ext[3]["structure_problem"]
    assert (
        product.get(owner, tenant, f"/files/{info['id']}/content").content == data
    )  # the original, untouched
    listed = product.get(owner, tenant, f"/conversations/{c}/files").json()
    assert [(f["status"], f["error_code"]) for f in listed] == [("partial", "repaired_structure")]
    sent = product.turn(
        c, "Analyse it", [info["id"]]
    )  # usable, with the warning: not blocked, not hidden
    assert (
        sent.status_code == 201 and sent.json()["message"]["attachments"][0]["status"] == "partial"
    )


def test_the_lead_the_specialist_and_the_consolidation_are_told_the_document_is_partial(
    product: Product,
) -> None:
    c = product.conversation()
    info = _processed(product, c, damaged_index_pdf(PAGES), "Board Pack.pdf")
    assert product.turn(c, "Analyse it", [info["id"]]).status_code == 201
    product.process()
    requests = product.brain.requests
    lead = next(
        r for r in requests if "delegate_task" in {t.name for t in r.tools} and len(r.turns) == 1
    )
    assert (
        "PARTIAL:" in lead.system
        and DAMAGED in lead.system
        and "never describe it as fully analysed" in lead.system
    )
    assert "Acme Retail" in lead.system  # the pages that WERE read are still given
    specialist = next(r for r in requests if "Answer ONLY with a JSON object" in r.system)
    assert "PARTIAL:" in specialist.system and "marked PARTIAL is incomplete" in specialist.system
    synth = next(r for r in requests if r.turns[0].text.startswith("Work you delegated"))
    assert '"Board Pack.pdf": read (PARTIAL: ' + DAMAGED in synth.system


def test_a_report_from_a_partial_document_states_the_limitation_and_a_complete_one_does_not(
    product: Product,
) -> None:
    c, owner, tenant = product.conversation(), product.team.a_owner, product.team.a_owner.tenant
    partial = _processed(product, c, damaged_index_pdf(PAGES), "Damaged.pdf")["id"]
    whole = _processed(product, c, make_pdf(PAGES), "Whole.pdf")["id"]
    product.brain.direct_report = _report(partial)
    assert product.turn(c, "Report on the damaged file", [partial]).status_code == 201
    product.process()
    product.brain.direct_report = _report(whole, 2) | {"title": "Complete Report"}
    assert product.turn(c, "Report on the whole file", [whole]).status_code == 201
    product.process()
    reports = {
        f["filename"]: product.get(owner, tenant, f"/files/{f['id']}/content").content
        for f in product.get(owner, tenant, f"/conversations/{c}/files").json()
        if f["direction"] == "generated"
    }
    partial_text = " ".join(page_texts(reports["Partial-Report.pdf"]))
    assert (
        "Coverage and limitations" in partial_text
        and '"Damaged.pdf" was only partly read' in partial_text
    )
    assert "does not cover the whole document" in partial_text
    assert "Coverage and limitations" not in " ".join(page_texts(reports["Complete-Report.pdf"]))


def test_a_document_cut_at_the_page_limit_is_partial_and_citations_stay_inside_what_was_read(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    p = Product(stack, monkeypatch, tmp_path, NEXORO_FILE_MAX_PDF_PAGES="2")
    try:
        c = p.conversation()
        pages = [
            f"Page {i} marker P{i:04d}. {'Acme Retail ' * 3}content for page {i}."
            for i in range(1, 5)
        ]
        info = _processed(p, c, make_pdf(pages))
        assert info["status"] == "partial" and info["error_code"] == "page_limit"
        meta = scalar(
            p.stack.cluster,
            "SELECT metadata FROM nexoro.file_extractions WHERE file_id = %s",
            [UUID(info["id"])],
        )
        assert (meta["pages_total"], meta["pages_extracted"], meta["truncated"]) == (4, 2, True)
        # the Lead may hand over only pages that were really extracted: page 3 exists in the file but was never read
        p.brain.pages = [3]
        assert p.turn(c, "Analyse it", [info["id"]]).status_code == 201
        p.process()
        assert not any("Answer ONLY" in r.system for r in p.brain.requests)  # no specialist ran
        refusal = [
            t.text
            for r in p.brain.requests
            for t in r.turns
            if t.role == "tool" and "refused" in t.text
        ]
        assert refusal and "unknown_page" in refusal[0]
    finally:
        p.close()


def test_a_specialist_cannot_verify_a_page_that_was_not_extracted(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    p = Product(stack, monkeypatch, tmp_path, NEXORO_FILE_MAX_PDF_PAGES="2")
    try:
        c = p.conversation()
        pages = [
            f"Page {i} marker P{i:04d}. {'Acme Retail ' * 3}content for page {i}."
            for i in range(1, 5)
        ]
        info = _processed(p, c, make_pdf(pages))
        p.brain.pages = [1, 2]
        p.brain.findings = {
            "findings": [
                {
                    "claim": "From page 3",
                    "evidence": [
                        {"attachment_id": info["id"], "page": 3, "quote": "content for page 3"}
                    ],
                },
                {
                    "claim": "From page 1",
                    "evidence": [
                        {"attachment_id": info["id"], "page": 1, "quote": "content for page 1"}
                    ],
                },
            ]
        }
        assert p.turn(c, "Analyse it", [info["id"]]).status_code == 201
        p.process()
        text = (
            next(r for r in p.brain.requests if r.turns[0].text.startswith("Work you delegated"))
            .turns[0]
            .text
        )
        assert "UNVERIFIED (no reference that exists in the document): From page 3" in text
        assert "VERIFIED: From page 1" in text
        specialist = next(r for r in p.brain.requests if "Answer ONLY" in r.system)
        assert "PARTIAL: This document is longer than the supported limit" in specialist.system
        assert (
            "content for page 3" not in specialist.system
        )  # a page that was never read is never shown
    finally:
        p.close()
