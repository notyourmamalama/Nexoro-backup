# ruff: noqa: E501 - long lines are prose and SQL text
"""Text extraction from a stored original: PDF (pypdfium2 / PDFium, text layer only) and plain text.

Pure functions over bytes: no database, no storage, no network. A PDF is only ever parsed for its text;
PDFium is not asked to run scripts, forms or actions, and nothing in a document is executed or fetched.
Page numbers are the ORIGINAL numbers. An empty result is never a success: a PDF with no text layer is
``unsupported`` (OCR is not available), an empty text file is ``failed``.

Complete or partial, never in between. ``ready`` means every page of the document was read. When the
extraction is known to be incomplete the outcome is ``partial``, with a reason code, and the text that
WAS read is kept:

- ``repaired_structure``: the file's cross-reference table or trailer is missing or wrong (a truncated
  or damaged file). PDFium rebuilds it silently, so the check is made here on the bytes;
- ``pages_unreadable``: some pages could not be loaded or read (their text is empty and listed);
- ``page_limit`` / ``text_limit`` / ``time_limit``: the configured limits stopped the reading early.

PDFium is not thread-safe, so every call goes through one lock; the document, each page and each text
page are closed in ``finally`` blocks, whatever happens.
"""

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Final

import pypdfium2 as pdfium

from app.files.models import Page

EXTRACTOR: Final = "pypdfium2-text-1"
TEXT_EXTRACTOR: Final = "text-1"
MAX_PDF_PAGES: Final = 50  # pages read from one PDF; more is recorded as partial, never hidden
MAX_PAGE_CHARS: Final = 20_000
MAX_TOTAL_CHARS: Final = 400_000
MAX_SECONDS: Final = (
    60.0  # checked between pages: a single page that hangs inside PDFium cannot be interrupted
)
SECTION_CHARS: Final = 3_000  # a text file is split into numbered sections of about this size

_PDFIUM_LOCK = threading.Lock()
_XREF_OBJECT = re.compile(rb"\s*\d+\s+\d+\s+obj")


@dataclass
class Result:
    status: str  # ready | partial | failed | unsupported
    pages: list[Page] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None  # why it failed, or why it is only partial
    extractor: str = EXTRACTOR


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def structure_problem(data: bytes) -> str | None:
    """Whether the file's own index is intact: ``%%EOF``, a ``startxref`` offset, and a cross-reference
    table or stream where it points. A file that fails this may still open (PDFium rebuilds the index by
    scanning), but what it shows is a reconstruction, so the result can never be called complete."""
    base = max(data.find(b"%PDF-"), 0)
    tail = data[-2048:]
    eof = tail.rfind(b"%%EOF")
    if eof == -1:
        return "no_eof_marker"
    marker = tail.rfind(b"startxref", 0, eof)
    if marker == -1:
        return "no_startxref"
    found = re.match(rb"startxref\s+(\d+)", tail[marker:eof])
    if found is None:
        return "bad_startxref"
    offset = int(found.group(1))
    if offset == 0:
        return None  # linearized files may point at the first-page section instead
    if base + offset >= len(data):
        return "startxref_out_of_range"
    probe = data[base + offset : base + offset + 40]
    if probe.lstrip().startswith(b"xref") or _XREF_OBJECT.match(probe):
        return None
    return "startxref_wrong"


def extract_pdf(
    data: bytes, *, max_pages: int = MAX_PDF_PAGES, max_seconds: float = MAX_SECONDS
) -> Result:
    damage = structure_problem(data)
    with _PDFIUM_LOCK:
        try:
            document = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as error:
            if "password" in str(error).lower():
                return Result("unsupported", error_code="encrypted_pdf")
            return Result("failed", error_code="malformed_pdf")
        except Exception:  # noqa: BLE001 - any parser failure is a malformed file
            return Result("failed", error_code="malformed_pdf")
        try:
            return _read(document, damage, max_pages, max_seconds)
        except Exception:  # noqa: BLE001
            return Result("failed", error_code="extraction_failed")
        finally:
            document.close()


def _page_text(document: pdfium.PdfDocument, index: int) -> str:
    page = document[index]
    try:
        text_page = page.get_textpage()
        try:
            return str(text_page.get_text_range())
        finally:
            text_page.close()
    finally:
        page.close()


def _read(
    document: pdfium.PdfDocument, damage: str | None, max_pages: int, max_seconds: float
) -> Result:
    total = len(document)
    if total < 1:
        return Result("failed", error_code="malformed_pdf")
    deadline = time.monotonic() + max_seconds
    pages: list[Page] = []
    unreadable: list[int] = []
    chars = 0
    stopped: str | None = None
    for index in range(min(total, max_pages)):
        if time.monotonic() > deadline:
            stopped = "time_limit"
            break
        try:
            text = _clean(_page_text(document, index))[:MAX_PAGE_CHARS]
        except Exception:  # noqa: BLE001 - one page that cannot be read does not lose the others
            unreadable.append(index + 1)
            text = ""
        if chars + len(text) > MAX_TOTAL_CHARS:
            stopped = "text_limit"
            break
        chars += len(text)
        pages.append(Page(page=index + 1, text=text))
    cut = stopped  # a limit that ended the reading early (not merely a long document)
    reasons: list[str] = []
    if damage is not None:
        reasons.append("repaired_structure")
    if unreadable:
        reasons.append("pages_unreadable")
    if stopped is None and len(pages) < total:
        stopped = "page_limit"
    if stopped is not None:
        reasons.append(stopped)
    meta: dict[str, Any] = {
        "pages_total": total,
        "pages_extracted": len(pages),
        "truncated": len(pages) < total,
        "empty_pages": [p.page for p in pages if not p.text],
        "unreadable_pages": unreadable,
        "partial_reasons": reasons,
        **({"structure_problem": damage} if damage else {}),
    }
    if chars == 0:
        if (
            cut is not None or unreadable
        ):  # nothing was read because reading failed, not because it is a scan
            return Result("failed", [], meta, "extraction_failed")
        return Result("unsupported", [], meta, "no_text_layer")
    return Result("partial" if reasons else "ready", pages, meta, reasons[0] if reasons else None)


def extract_text(data: bytes) -> Result:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return Result("failed", error_code="invalid_encoding", extractor=TEXT_EXTRACTOR)
    text = _clean(text)
    if not text:
        return Result("failed", error_code="empty_document", extractor=TEXT_EXTRACTOR)
    if len(text) > MAX_TOTAL_CHARS:
        return Result("failed", error_code="too_large_text", extractor=TEXT_EXTRACTOR)
    sections: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > SECTION_CHARS:  # an unbroken run is cut, never dropped
            if current:
                sections.append(current)
                current = ""
            sections.append(line[:SECTION_CHARS])
            line = line[SECTION_CHARS:]
        if current and len(current) + len(line) + 1 > SECTION_CHARS:
            sections.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        sections.append(current)
    pages = [Page(page=i, text=s) for i, s in enumerate(sections, start=1)]
    meta = {
        "pages_total": len(pages),
        "pages_extracted": len(pages),
        "truncated": False,
        "unit": "section",
    }
    return Result("ready", pages, meta, extractor=TEXT_EXTRACTOR)
