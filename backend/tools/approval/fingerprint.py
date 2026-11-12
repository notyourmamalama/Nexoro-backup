"""Exact-bytes SHA-256 of a function definition saved by a reviewer (hook approval procedure, M3).

    python tools/approval/fingerprint.py <definition-file>

Offline: no database, no network. The file must hold exactly the text ``pg_get_functiondef``
returned, as UTF-8, with nothing added or removed (its output normally ends with one newline).
Nothing is normalised: carriage returns, invalid UTF-8 and empty files are refused, and the byte
length and final newline are printed so a copy/paste change is visible. The result is compared with
the SQL-editor hash and the inspection report; all three must match.
"""

import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Fingerprint:
    sha256: str
    size: int
    trailing_newline: bool


def fingerprint(data: bytes) -> Fingerprint:
    if not data:
        raise ValueError("empty definition")
    if b"\r" in data:
        raise ValueError("carriage return found: the text was altered (CRLF) after export")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("not valid UTF-8") from exc
    return Fingerprint(hashlib.sha256(data).hexdigest(), len(data), data.endswith(b"\n"))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: fingerprint.py <definition-file>")
        return 2
    try:
        result = fingerprint(Path(args[0]).read_bytes())
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 2
    print(f"sha256={result.sha256}")
    print(f"bytes={result.size}")
    print(f"trailing_newline={'yes' if result.trailing_newline else 'no'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
