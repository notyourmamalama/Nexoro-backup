"""Document text extraction. Every document is untrusted: it is parsed, never executed, and a file
that is large, odd, mislabelled or malformed is refused with a fixed code and stores nothing.

Reuse decision. PDF would need a parser library; ``pypdf`` (BSD-3, pure Python, maintained) is the
candidate, but it is not installed, parsing hostile PDFs has a history of denial-of-service issues,
and adding it needs your approval, so PDF is ``unsupported_type`` for now and ``EXTRACTORS`` is the
single place to add it. Everything else uses the standard library, which is enough for text,
Markdown, CSV, JSON, HTML and DOCX and adds no dependency:

- DOCX is a ZIP of XML: entry count, declared size and compression ratio are capped before reading,
  and XML with a DOCTYPE or entity declaration is refused (no entity expansion attacks).
- HTML goes through ``html.parser``, which never fetches anything; script, style and embedded
  objects are dropped, so no instruction hidden there reaches the text at all.
- CSV and JSON are bounded in rows, lines and nesting.
"""

import csv
import io
import json
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from xml.etree import ElementTree

from app.knowledge.models import MAX_BYTES, MAX_SECTION_CHARS, MAX_SECTIONS, MEDIA_TYPES

MAX_TOTAL_CHARS = 1_000_000
MAX_ROWS = 5_000
MAX_DOCX_ENTRIES = 200
MAX_DOCX_UNCOMPRESSED = 20_000_000
MAX_DOCX_RATIO = 100
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class IngestError(Exception):
    """A document was refused. ``code`` is fixed text: never part of the document."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RawSection:
    heading: str | None
    text: str


def _clean(text: str) -> str:
    return _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def _decode(data: bytes) -> str:
    if b"\x00" in data:
        raise IngestError("mismatched_type")  # binary content labelled as text
    try:
        return _clean(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise IngestError("invalid_encoding") from None


# Letters and digits, with the vowel signs that ``\w`` leaves out (Hindi, Thai, Arabic).
WORD_CHARS = r"\w\u0300-\u036f\u064b-\u065f\u0900-\u0963\u0966-\u0dff\u0e31-\u0e4e"


def _chunk(heading: str | None, paragraphs: list[str]) -> list[RawSection]:
    """Group paragraphs into sections of at most MAX_SECTION_CHARS; split a longer one."""
    out: list[RawSection] = []
    current: list[str] = []
    size = 0
    for paragraph in paragraphs:
        for piece in (
            paragraph[i : i + MAX_SECTION_CHARS]
            for i in range(0, len(paragraph), MAX_SECTION_CHARS)
        ):
            if current and size + len(piece) + 1 > MAX_SECTION_CHARS:
                out.append(RawSection(heading, "\n".join(current)))
                current, size = [], 0
            current.append(piece)
            size += len(piece) + 1
    if current:
        out.append(RawSection(heading, "\n".join(current)))
    return out


def _by_headings(lines: list[tuple[str | None, str]]) -> list[RawSection]:
    """``(heading, line)`` pairs where a heading line starts a new section."""
    sections: list[RawSection] = []
    heading: str | None = None
    body: list[str] = []
    for new_heading, line in lines:
        if new_heading is not None:
            sections += _chunk(heading, [p for p in body if p.strip()])
            heading, body = new_heading, []
        elif line.strip():
            body.append(line.strip())
    sections += _chunk(heading, body)
    return sections


def _plain(data: bytes) -> list[RawSection]:
    return _by_headings([(None, line) for line in _decode(data).split("\n")])


def _markdown(data: bytes) -> list[RawSection]:
    lines: list[tuple[str | None, str]] = []
    for line in _decode(data).split("\n"):
        match = re.match(r"^#{1,6}\s+(.{1,200})$", line)
        lines.append((match.group(1).strip() if match else None, line))
    return _by_headings(lines)


def _csv(data: bytes) -> list[RawSection]:
    text = _decode(data)
    try:
        rows = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error:
        raise IngestError("malformed") from None
    if len(rows) > MAX_ROWS:
        raise IngestError("too_complex")
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    lines = [
        ", ".join(
            f"{h.strip()}: {v.strip()}" for h, v in zip(header, row, strict=False) if v.strip()
        )
        for row in body
    ]
    return _chunk("rows", [line for line in lines if line] or [", ".join(header)])


def _flatten(value: object, path: str, out: list[str], depth: int = 0) -> None:
    if len(out) > MAX_ROWS or depth > 20:
        raise IngestError("too_complex")
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(item, f"{path}.{key}" if path else str(key), out, depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _flatten(item, f"{path}[{index}]", out, depth + 1)
    elif value is not None:
        out.append(f"{path}: {value}")


def _json(data: bytes) -> list[RawSection]:
    try:
        parsed = json.loads(_decode(data))
    except (ValueError, RecursionError):
        raise IngestError("malformed") from None
    lines: list[str] = []
    _flatten(parsed, "", lines)
    return _chunk("data", lines)


class _Html(HTMLParser):
    SKIP = frozenset({"script", "style", "iframe", "object", "embed", "template", "noscript"})
    HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[tuple[str | None, str]] = []
        self._skip = 0
        self._heading: list[str] | None = None
        self._text: list[str] = []

    def _flush(self) -> None:
        if self._text:
            self.lines.append((None, " ".join("".join(self._text).split())))
            self._text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.HEADINGS:
            self._flush()
            self._heading = []
        elif tag in {"p", "div", "li", "br", "tr", "section"}:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.HEADINGS and self._heading is not None:
            self.lines.append((" ".join("".join(self._heading).split())[:200] or None, ""))
            self._heading = None
        elif tag in {"p", "div", "li", "tr", "section"}:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        (self._heading if self._heading is not None else self._text).append(data)


def _html(data: bytes) -> list[RawSection]:
    parser = _Html()
    try:
        parser.feed(_decode(data))
        parser.close()
    except (AssertionError, RecursionError):
        raise IngestError("malformed") from None
    parser._flush()
    return _by_headings(parser.lines)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(data: bytes) -> list[RawSection]:
    if not data.startswith(b"PK"):
        raise IngestError("mismatched_type")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise IngestError("malformed") from None
    entries = archive.infolist()
    if len(entries) > MAX_DOCX_ENTRIES:
        raise IngestError("too_complex")
    declared = sum(e.file_size for e in entries)
    if declared > MAX_DOCX_UNCOMPRESSED or (data and declared / max(len(data), 1) > MAX_DOCX_RATIO):
        raise IngestError("too_complex")  # a decompression bomb
    if "word/document.xml" not in archive.namelist():
        raise IngestError("malformed")
    xml = archive.read("word/document.xml")
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise IngestError("malformed")  # entity expansion is never allowed
    try:
        root = ElementTree.fromstring(xml)  # noqa: S314 - DOCTYPE and ENTITY were refused above
    except ElementTree.ParseError:
        raise IngestError("malformed") from None
    lines: list[tuple[str | None, str]] = []
    for paragraph in root.iter(f"{_W}p"):
        text = _clean("".join(t.text or "" for t in paragraph.iter(f"{_W}t"))).strip()
        style = paragraph.find(f"{_W}pPr/{_W}pStyle")
        if (
            text
            and style is not None
            and (style.get(f"{_W}val") or "").lower().startswith("heading")
        ):
            lines.append((text[:200], ""))
        elif text:
            lines.append((None, text))
    return _by_headings(lines)


EXTRACTORS: dict[str, Callable[[bytes], list[RawSection]]] = {
    "text/plain": _plain,
    "text/markdown": _markdown,
    "text/csv": _csv,
    "application/json": _json,
    "text/html": _html,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": _docx,
}


def extract_sections(filename: str, media_type: str, data: bytes) -> list[RawSection]:
    """Validate and extract; raises ``IngestError`` (a fixed code), never returns nothing."""
    if len(data) > MAX_BYTES:
        raise IngestError("too_large")
    if not data:
        raise IngestError("empty")
    extractor = EXTRACTORS.get(media_type)
    if extractor is None or media_type not in MEDIA_TYPES:
        raise IngestError("unsupported_type")
    if not filename.lower().endswith(MEDIA_TYPES[media_type]):
        raise IngestError("mismatched_type")  # the name and the declared type disagree
    sections = [s for s in extractor(data) if s.text.strip()]
    if not sections:
        raise IngestError("no_text")
    if len(sections) > MAX_SECTIONS or sum(len(s.text) for s in sections) > MAX_TOTAL_CHARS:
        raise IngestError("too_complex")
    return sections
