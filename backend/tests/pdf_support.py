# ruff: noqa: E501, S107
# mypy: disable-error-code="no-untyped-call,attr-defined"
"""PDF fixtures for the tests: written with ReportLab, read back with pypdfium2.

Everything is generated here, so no binary fixture is committed. ``make_pdf`` puts the given text on each
page (an empty string is a blank page); the other helpers produce the awkward files the extractor must
handle honestly: a scan (no text layer), a password-protected file, a truncated file, and one whose
cross-reference index is damaged but whose pages are all still there (PDFium repairs it silently)."""

import io

import pypdfium2 as pdfium
from reportlab.lib.pagesizes import A4
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas


def make_pdf(pages: list[str], encrypt: StandardEncryption | None = None) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, pageCompression=0, encrypt=encrypt)
    for text in pages:
        pdf.setFont("Helvetica", 11)
        y = 800
        for line in simpleSplit(text, "Helvetica", 11, 495) if text else []:
            pdf.drawString(50, y, line)
            y -= 14
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def scanned_pdf() -> bytes:
    """A page that is only a grey rectangle: no text layer, as a scan would be."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setFillGray(0.5)
    pdf.rect(100, 400, 300, 300, fill=1)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def encrypted_pdf(pages: list[str], password: str = "secret") -> bytes:
    return make_pdf(pages, StandardEncryption(password, password, strength=128))


def truncated_pdf(pages: list[str]) -> bytes:
    data = make_pdf(pages)
    return data[: len(data) * 2 // 3]


def damaged_index_pdf(pages: list[str]) -> bytes:
    """Every page is intact, but the file's index (startxref) is broken: it opens only after repair."""
    return make_pdf(pages).replace(b"startxref", b"startxrfe")


def page_texts(data: bytes) -> list[str]:
    """The text of each page of a PDF (to inspect what the platform generated)."""
    document = pdfium.PdfDocument(data)
    try:
        out = []
        for index in range(len(document)):
            page = document[index]
            text_page = page.get_textpage()
            out.append(str(text_page.get_text_range()))
            text_page.close()
            page.close()
        return out
    finally:
        document.close()
