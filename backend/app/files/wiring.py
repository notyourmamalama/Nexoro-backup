# ruff: noqa: E501 - long lines are prose and SQL text
"""File storage and limits from the environment, shared by the API and the worker (one place)."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from app.files.context import DocumentLimits
from app.files.service import FileSettings
from app.files.storage import LocalFileStorage

STORAGE_DIR_VARIABLE: Final = "NEXORO_FILE_STORAGE_DIR"
UPLOADS_VARIABLE: Final = "NEXORO_UPLOADS"
MAX_BYTES_VARIABLE: Final = "NEXORO_FILE_MAX_BYTES"
PER_MESSAGE_VARIABLE: Final = "NEXORO_FILE_MAX_PER_MESSAGE"
MAX_PAGES_VARIABLE: Final = "NEXORO_FILE_MAX_PDF_PAGES"
CONTEXT_TOTAL_VARIABLE: Final = "NEXORO_DOC_CONTEXT_CHARS"
CONTEXT_FILE_VARIABLE: Final = "NEXORO_DOC_CONTEXT_FILE_CHARS"
CONTEXT_SPECIALIST_VARIABLE: Final = "NEXORO_DOC_SPECIALIST_CHARS"


def _int(environ: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ValueError(f"{name} must be a whole number") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def storage_from_environ(environ: Mapping[str, str] | None = None) -> LocalFileStorage | None:
    """The local development storage, or None when no folder is configured (uploads answer 503)."""
    env = os.environ if environ is None else environ
    root = env.get(STORAGE_DIR_VARIABLE, "").strip()
    return LocalFileStorage(Path(root)) if root else None


def uploads_from_environ(environ: Mapping[str, str] | None = None) -> bool:
    """Whether clients may send files at all. Off unless ``on``: nothing scans them yet (M3)."""
    env = os.environ if environ is None else environ
    value = env.get(UPLOADS_VARIABLE, "").strip() or "off"
    if value not in ("on", "off"):
        raise ValueError(f"{UPLOADS_VARIABLE} must be on or off")
    return value == "on"


def settings_from_environ(environ: Mapping[str, str] | None = None) -> FileSettings:
    env = os.environ if environ is None else environ
    defaults = FileSettings()
    return FileSettings(
        max_bytes=_int(env, MAX_BYTES_VARIABLE, defaults.max_bytes, 1_024, 100 * 1024 * 1024),
        max_per_message=_int(env, PER_MESSAGE_VARIABLE, defaults.max_per_message, 1, 10),
        max_pdf_pages=_int(env, MAX_PAGES_VARIABLE, defaults.max_pdf_pages, 1, 500),
    )


def limits_from_environ(environ: Mapping[str, str] | None = None) -> DocumentLimits:
    env = os.environ if environ is None else environ
    d = DocumentLimits()
    return DocumentLimits(
        max_chars_per_file=_int(env, CONTEXT_FILE_VARIABLE, d.max_chars_per_file, 1_000, 400_000),
        max_total_chars=_int(env, CONTEXT_TOTAL_VARIABLE, d.max_total_chars, 1_000, 400_000),
        max_specialist_chars=_int(
            env, CONTEXT_SPECIALIST_VARIABLE, d.max_specialist_chars, 1_000, 400_000
        ),
        max_files_per_message=d.max_files_per_message,
    )
