"""M-3 condition M3: the exact-bytes fingerprint helper (``backend/tools/approval``). Offline.

Kept apart from the approval-record behaviour tests: the mutation runner copies only the backend
application, tests and configuration, not ``tools``.
"""

import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

HELPER = Path(__file__).resolve().parents[1] / "tools" / "approval" / "fingerprint.py"


def _helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nexoro_fingerprint_helper", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_helper_hashes_the_exact_bytes() -> None:
    data = b"CREATE OR REPLACE FUNCTION public.f()\n RETURNS event_trigger\n$function$\n"
    result = _helper().fingerprint(data)
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert result.size == len(data) and result.trailing_newline is True
    assert _helper().fingerprint(data[:-1]).trailing_newline is False


@pytest.mark.parametrize(
    "data",
    [b"", b"a\r\nb\n", b"a\rb", b"\xff\xfe", b"\xef\xbb\xbfSELECT 1\n", b"a\x00b", b"\xed\xa0\x80"],
)
def test_helper_refuses_altered_or_invalid_text(data: bytes) -> None:
    with pytest.raises(ValueError):
        _helper().fingerprint(data)


def test_one_canonical_form_newline_whitespace_and_unicode() -> None:
    """Nothing is normalised: each of these differences must change the hash."""
    helper = _helper()
    base = helper.fingerprint(b"SELECT 1\n").sha256
    assert helper.fingerprint(b"SELECT 1").sha256 != base  # trailing newline
    assert helper.fingerprint(b"SELECT 1 \n").sha256 != base  # trailing space
    assert helper.fingerprint(b"SELECT  1\n").sha256 != base  # inner whitespace
    assert helper.fingerprint(b"SELECT\t1\n").sha256 != base  # tab for space
    composed, decomposed = "café\n", "café\n"
    assert composed != decomposed
    assert (
        helper.fingerprint(composed.encode()).sha256
        != helper.fingerprint(decomposed.encode()).sha256
    )  # NFC and NFD stay different
    assert (
        helper.fingerprint(composed.encode()).sha256
        == hashlib.sha256(composed.encode("utf-8")).hexdigest()
    )
    digest = helper.fingerprint(b"x\n").sha256
    assert digest == digest.lower() and len(digest) == 64


def test_helper_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "definition.sql"
    path.write_bytes(b"x\n")
    assert _helper().main([str(path)]) == 0
    assert f"sha256={hashlib.sha256(b'x\n').hexdigest()}" in capsys.readouterr().out
    path.write_bytes(b"x\r\n")
    assert _helper().main([str(path)]) == 2
    assert _helper().main([]) == 2
