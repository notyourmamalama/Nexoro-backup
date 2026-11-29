# mypy: disable-error-code="no-untyped-call,attr-defined,no-any-return"
# ruff: noqa: E501, S101
"""The PDF extractor on its own (pypdfium2): what it reads, what it refuses, and what it admits is incomplete.

No database: the extractor is a pure function over bytes. ``ready`` must mean every page was read."""

import glob
import os
import threading
from typing import Any

import pypdfium2 as pdfium
import pytest

from app.files import extract
from tests.pdf_support import damaged_index_pdf, encrypted_pdf, make_pdf, scanned_pdf, truncated_pdf

PAGES = [
    "Page one marker P0001. Revenue grew twelve percent to 4.2 million dollars.",
    "Page two marker P0002. The largest customer is 38 percent of revenue.",
    "Page three marker P0003. Two regional offices are planned for next year.",
]


def test_a_normal_multi_page_pdf_is_ready_with_original_page_numbers() -> None:
    result = extract.extract_pdf(make_pdf(PAGES))
    assert (result.status, result.error_code) == ("ready", None)
    assert [p.page for p in result.pages] == [1, 2, 3]
    assert "P0002" in result.pages[1].text and "P0002" not in result.pages[0].text
    assert result.metadata["pages_total"] == 3 and result.metadata["truncated"] is False
    assert result.metadata["partial_reasons"] == [] and result.extractor == "pypdfium2-text-1"


def test_empty_pages_keep_their_numbers_and_are_listed() -> None:
    result = extract.extract_pdf(make_pdf([PAGES[0], "", "", PAGES[1]]))
    assert result.status == "ready"  # a blank page is not an extraction failure
    assert [p.page for p in result.pages] == [1, 2, 3, 4]
    assert result.metadata["empty_pages"] == [2, 3] and "P0002" in result.pages[3].text


def test_a_scan_has_no_text_layer_and_is_unsupported() -> None:
    result = extract.extract_pdf(scanned_pdf())
    assert (result.status, result.error_code) == ("unsupported", "no_text_layer")


def test_a_password_protected_pdf_is_refused_not_read() -> None:
    result = extract.extract_pdf(encrypted_pdf(PAGES))
    assert (result.status, result.error_code, result.pages) == ("unsupported", "encrypted_pdf", [])


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.7\n" + b"garbage" * 200,
        b"%PDF-1.4\n%%EOF",
        b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF",
        truncated_pdf(PAGES * 4),
    ],
)
def test_a_damaged_pdf_is_never_ready(data: bytes) -> None:
    result = extract.extract_pdf(data)
    assert result.status in (
        "failed",
        "partial",
    )  # refused, or admitted to be incomplete: never complete
    if result.status == "failed":
        assert result.error_code == "malformed_pdf" and result.pages == []


def test_a_repaired_pdf_is_partial_with_its_text_kept_and_the_reason_recorded() -> None:
    clean = make_pdf(PAGES)
    assert extract.structure_problem(clean) is None
    result = extract.extract_pdf(damaged_index_pdf(PAGES))
    assert (result.status, result.error_code) == ("partial", "repaired_structure")  # never "ready"
    assert [p.page for p in result.pages] == [1, 2, 3] and "P0003" in result.pages[
        2
    ].text  # what was read is kept
    assert result.metadata["partial_reasons"] == ["repaired_structure"]
    assert result.metadata["structure_problem"] == "no_startxref"


def test_the_structure_check_has_no_false_alarm_on_real_world_pdfs() -> None:
    found = [
        p
        for p in glob.glob(os.path.expanduser("~/Downloads/*.pdf"))
        if os.path.getsize(p) < 8_000_000
    ][:5]
    if not found:
        pytest.skip("no local PDFs to check")
    for path in found:
        with open(path, "rb") as handle:
            assert extract.structure_problem(handle.read()) is None, os.path.basename(path)


def test_more_pages_than_the_limit_is_partial_not_ready() -> None:
    result = extract.extract_pdf(
        make_pdf([f"Page {i} marker P{i:04d}. text text text." for i in range(1, 6)]), max_pages=3
    )
    assert (result.status, result.error_code) == ("partial", "page_limit")
    assert [p.page for p in result.pages] == [1, 2, 3]
    assert (
        result.metadata["pages_total"] == 5
        and result.metadata["pages_extracted"] == 3
        and result.metadata["truncated"] is True
    )


def test_a_time_limit_keeps_what_was_read_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(
        [0.0, 0.0, 0.0, 100.0, 100.0, 100.0, 100.0]
    )  # deadline = 0 + 5; the third page starts "late"
    monkeypatch.setattr(extract.time, "monotonic", lambda: next(clock))
    result = extract.extract_pdf(make_pdf(PAGES), max_seconds=5.0)
    assert (result.status, result.error_code) == ("partial", "time_limit") and [
        p.page for p in result.pages
    ] == [1, 2]


def test_a_time_limit_that_reads_nothing_is_a_failure_not_a_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([0.0, 100.0, 100.0, 100.0])
    monkeypatch.setattr(extract.time, "monotonic", lambda: next(clock))
    result = extract.extract_pdf(make_pdf(PAGES), max_seconds=5.0)
    assert (result.status, result.error_code) == ("failed", "extraction_failed")


def test_an_unreadable_page_is_partial_and_the_other_pages_survive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = extract._page_text

    def flaky(document: Any, index: int) -> str:
        if index == 1:
            raise RuntimeError("page tree damaged")
        return real(document, index)

    monkeypatch.setattr(extract, "_page_text", flaky)
    result = extract.extract_pdf(make_pdf(PAGES))
    assert (result.status, result.error_code) == ("partial", "pages_unreadable")
    assert [p.page for p in result.pages] == [1, 2, 3] and result.pages[
        1
    ].text == ""  # numbering is not shifted
    assert result.metadata["unreadable_pages"] == [2] and "P0003" in result.pages[2].text


class _Spy:
    """Counts what PDFium objects are opened and closed, to show native handles are always released."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.opened: dict[str, int] = {"document": 0, "page": 0, "text": 0}
        self.closed: dict[str, int] = {"document": 0, "page": 0, "text": 0}
        for name, cls in (
            ("document", pdfium.PdfDocument),
            ("page", pdfium.PdfPage),
            ("text", pdfium.PdfTextPage),
        ):
            self._wrap(monkeypatch, name, cls)

    def _wrap(self, monkeypatch: pytest.MonkeyPatch, name: str, cls: Any) -> None:
        original_init, original_close = cls.__init__, cls.close

        def init(obj: Any, *a: Any, **k: Any) -> None:
            original_init(obj, *a, **k)
            self.opened[name] += 1

        def close(obj: Any) -> None:
            if not getattr(obj, "_spy_closed", False):
                obj._spy_closed = True
                self.closed[name] += 1
            original_close(obj)

        monkeypatch.setattr(cls, "__init__", init)
        monkeypatch.setattr(cls, "close", close)


def test_native_handles_are_released_after_a_successful_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _Spy(monkeypatch)
    assert extract.extract_pdf(make_pdf(PAGES)).status == "ready"
    assert spy.opened == {"document": 1, "page": 3, "text": 3} and spy.closed == spy.opened


def test_native_handles_are_released_when_a_page_fails_midway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _Spy(monkeypatch)
    real = pdfium.PdfPage.get_textpage
    calls = {"n": 0}

    def failing(page: Any, *a: Any, **k: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("text page failed")
        return real(page, *a, **k)

    monkeypatch.setattr(pdfium.PdfPage, "get_textpage", failing)
    result = extract.extract_pdf(make_pdf(PAGES))
    assert result.status == "partial" and result.error_code == "pages_unreadable"
    assert spy.opened["document"] == 1 and spy.closed["document"] == 1
    assert (
        spy.closed["page"] == spy.opened["page"] == 3
    )  # the page whose text page failed is closed too
    assert spy.closed["text"] == spy.opened["text"] == 2


def test_the_document_is_closed_even_when_reading_raises_unexpectedly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _Spy(monkeypatch)
    monkeypatch.setattr(
        extract, "_read", lambda *a, **k: (_ for _ in ()).throw(MemoryError("boom"))
    )
    result = extract.extract_pdf(make_pdf(PAGES))
    assert (result.status, result.error_code) == ("failed", "extraction_failed")
    assert spy.opened["document"] == 1 and spy.closed["document"] == 1


def test_concurrent_extractions_are_serialised_because_pdfium_is_not_thread_safe() -> None:
    data = make_pdf(PAGES * 10)
    results: list[str] = []

    def run() -> None:
        results.append(extract.extract_pdf(data).status)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["ready"] * 6


def test_a_text_file_is_unchanged_by_the_swap() -> None:
    result = extract.extract_text("Résumé of the year: sales rose.".encode())
    assert result.status == "ready" and result.pages[0].page == 1
    assert extract.extract_text(b"caf\xe9").error_code == "invalid_encoding"
