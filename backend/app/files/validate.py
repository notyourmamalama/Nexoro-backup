# ruff: noqa: E501 - long lines are prose and SQL text
"""What an upload may be, checked before anything is stored.

Only PDF and plain text. The extension, the declared type and the first bytes must all agree: a
renamed executable, or a text file called ``.pdf``, is refused here, not later. Nothing in a file is
ever executed or fetched; this module only looks at names and the first bytes.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Final

PDF: Final = "application/pdf"
TEXT: Final = "text/plain"
ALLOWED: Final = {".pdf": {PDF}, ".txt": {TEXT}}
MAX_NAME: Final = 120


class UploadRefusedError(Exception):
    """A fixed ``code`` and the HTTP status it maps to; never any file content."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Accepted:
    filename: str
    mime_type: str


def safe_filename(raw: str) -> str:
    """The display name: no directories, no control characters, bounded; never used in a path."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = unicodedata.normalize("NFC", name)
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > MAX_NAME:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: MAX_NAME - len(ext) - 1] + dot + ext) if dot else name[:MAX_NAME]
    return name


def check_upload(raw_filename: str, declared_type: str, head: bytes) -> Accepted:
    name = safe_filename(raw_filename)
    extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if not name or extension not in ALLOWED:
        raise UploadRefusedError("unsupported_type", 415)
    mime = declared_type.split(";", 1)[0].strip().lower()
    if mime not in ALLOWED[extension]:
        raise UploadRefusedError("type_mismatch", 415)
    if extension == ".pdf" and b"%PDF-" not in head[:1024]:
        raise UploadRefusedError("not_a_pdf", 415)
    if extension == ".txt" and (b"\x00" in head or head.startswith((b"%PDF-", b"MZ", b"\x7fELF"))):
        raise UploadRefusedError("not_text", 415)
    return Accepted(name, next(iter(ALLOWED[extension])))
