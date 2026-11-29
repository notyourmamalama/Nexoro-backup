# ruff: noqa: E501 - long lines are prose and SQL text
"""Generated PDF reports: a constrained schema in, bytes out.

The model never writes document code or PDF bytes. It fills a small, validated structure (title,
sections, sources); this module renders it with ReportLab on fixed templates inside the worker. Sizes
and the page count are bounded, text is escaped (no markup from a model reaches the renderer), and
every source must be a real page of a document the task was given (checked by the caller).
"""

import io
import re
from collections.abc import Sequence
from typing import Annotated, Any, Final, Literal
from uuid import UUID
from xml.sax.saxutils import escape

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.llm.contracts import ToolSpec

REPORT_TOOL: Final = "create_report"
MAX_PAGES: Final = 3
MAX_TOTAL_CHARS: Final = 9_000
MAX_PDF_BYTES: Final = 2 * 1024 * 1024

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ReportError(Exception):
    """A fixed ``code``; nothing from the content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ReportSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    heading: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class ReportSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    page: Annotated[int, Field(ge=1, le=100_000)]


class ReportSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_type: Literal["report"] = "report"
    format: Literal["pdf"] = "pdf"
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    sections: Annotated[list[ReportSection], Field(min_length=1, max_length=8)]
    sources: Annotated[list[ReportSource], Field(max_length=20)] = []


REPORT_SPEC = ToolSpec(
    name=REPORT_TOOL,
    description=(
        "Create a PDF report that is attached to your reply. Use it when you answer from the documents "
        "yourself, or in the final step once specialists' results are back; never in the same turn as a "
        "delegation. Put only claims that the documents or those results support. Cite sources as the attachment id and "
        "PDF page the specialist's VERIFIED findings gave. Keep it to about one page."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "artifact_type": {"type": "string", "enum": ["report"]},
            "format": {"type": "string", "enum": ["pdf"]},
            "title": {"type": "string", "maxLength": 120},
            "sections": {
                "type": "array",
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {
                        "heading": {"type": "string", "maxLength": 120},
                        "content": {"type": "string", "maxLength": 3000},
                    },
                    "required": ["heading", "content"],
                    "additionalProperties": False,
                },
            },
            "sources": {
                "type": "array",
                "maxItems": 20,
                "items": {
                    "type": "object",
                    "properties": {
                        "attachment_id": {"type": "string"},
                        "page": {"type": "integer", "minimum": 1},
                    },
                    "required": ["attachment_id", "page"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["title", "sections"],
        "additionalProperties": False,
    },
)


def report_filename(title: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")[:60] or "report"
    return f"{stem}.pdf"


def render_pdf(spec: ReportSpec, labels: dict[str, str], limitations: Sequence[str] = ()) -> bytes:
    """The report as PDF bytes. ``labels`` maps attachment ids to the file names shown as sources."""
    total = len(spec.title) + sum(len(s.heading) + len(s.content) for s in spec.sections)
    if total > MAX_TOTAL_CHARS:
        raise ReportError("report_too_long")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=10, leading=13)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10, textColor="#444444")
    story: list[Any] = [Paragraph(escape(spec.title), styles["Title"]), Spacer(1, 4 * mm)]
    for section in spec.sections:
        story.append(Paragraph(escape(section.heading), styles["Heading2"]))
        for block in re.split(r"\n{2,}", section.content):
            story.append(Paragraph(escape(block).replace("\n", "<br/>"), body))
        story.append(Spacer(1, 2 * mm))
    if (
        limitations
    ):  # written by the platform, not the model: a report never claims more than was read
        story.append(Paragraph("Coverage and limitations", styles["Heading3"]))
        for note in limitations:
            story.append(Paragraph(escape(note), body))
    if spec.sources:
        story.append(Paragraph("Sources", styles["Heading3"]))
        seen: set[tuple[UUID, int]] = set()
        for source in spec.sources:
            if (source.attachment_id, source.page) in seen:
                continue
            seen.add((source.attachment_id, source.page))
            name = labels.get(str(source.attachment_id), "uploaded document")
            story.append(Paragraph(f"{escape(name)}, page {source.page}", small))
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, title=spec.title, author="Nexoro",
        leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
    )  # fmt: skip
    document.build(story)
    data = buffer.getvalue()
    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    if pages > MAX_PAGES:
        raise ReportError("report_too_long")
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
        raise ReportError("report_failed")
    return data
