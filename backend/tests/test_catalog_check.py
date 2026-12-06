"""Offline tests of the read-only catalog check (no database)."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.db import catalog_check as cc
from app.db.bootstrap import BootstrapError

GOLDEN = json.loads(cc.GOLDEN.read_text(encoding="utf-8"))


def test_every_query_is_one_read_only_select() -> None:
    assert set(cc.SNAPSHOT_SQL) == set(GOLDEN)  # exactly the golden file's parts
    for sql in [*cc.SNAPSHOT_SQL.values(), cc._VERSION_TABLE_SQL, cc._VERSION_ROWS_SQL]:
        assert sql.lstrip().upper().startswith("SELECT") and ";" not in sql


def test_a_snapshot_equal_to_the_golden_file_has_no_differences() -> None:
    assert cc.compare(GOLDEN, json.loads(json.dumps(GOLDEN))) == []


def test_build_snapshot_gives_the_golden_shape_from_raw_rows() -> None:
    raw = {
        sql: [
            tuple(r[:4]) + (tuple(r[4]),) if name == "column_grants" else tuple(r)
            for r in GOLDEN[name]
        ]
        for name, sql in cc.SNAPSHOT_SQL.items()
    }
    assert cc.compare(cc.build_snapshot(lambda sql: raw[sql]), GOLDEN) == []


@pytest.mark.parametrize("part", sorted(GOLDEN))
def test_a_missing_or_extra_row_in_any_part_is_reported(part: str) -> None:
    short: dict[str, Any] = json.loads(json.dumps(GOLDEN))
    removed = short[part].pop()
    out = cc.compare(short, GOLDEN)
    assert out[0].startswith(f"{part}:") and "1 missing" in out[0]
    extra: dict[str, Any] = json.loads(json.dumps(GOLDEN))
    extra[part].append([*removed, "tampered"])
    assert "1 extra" in cc.compare(extra, GOLDEN)[0]


def test_a_widened_grant_is_reported() -> None:
    tampered: dict[str, Any] = json.loads(json.dumps(GOLDEN))
    tampered["table_grants"].append(["nexoro.tenants", "PUBLIC", "SELECT", False])
    assert any("PUBLIC" in line for line in cc.compare(tampered, GOLDEN))


def test_the_version_row_must_be_exactly_the_head() -> None:
    head = cc.HEAD
    assert cc.check_version("nexoro_migrations.alembic_version", [head], head) == []
    assert cc.check_version(None, [], head)
    assert cc.check_version("t", [], head)
    assert cc.check_version("t", ["ds1_0001"], head)
    assert cc.check_version("t", [head, "x"], head)


def test_the_parser_accepts_test_and_staging_only() -> None:
    assert cc._parser().parse_args(["--env", "staging"]).env == "staging"
    for env in ("dev", "production"):
        with pytest.raises(SystemExit):
            cc._parser().parse_args(["--env", env])


def test_the_cli_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    counts = {"relations": 1}
    monkeypatch.setattr(cc, "check", lambda *_a, **_k: (counts, []))
    assert cc.main(["--env", "staging"]) == 0 and "[PASS]" in capsys.readouterr().out
    monkeypatch.setattr(cc, "check", lambda *_a, **_k: (counts, ["policies: 1 extra"]))
    assert cc.main(["--env", "staging"]) == 1 and "[FAIL] policies" in capsys.readouterr().out

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise BootstrapError("Refusing: stop")

    monkeypatch.setattr(cc, "check", refuse)
    assert cc.main(["--env", "staging"]) == 2 and capsys.readouterr().out.startswith("ERROR:")


def test_check_refuses_before_any_engine_when_authorization_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_engine(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an engine was built")

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise BootstrapError("Refusing: not authorized")

    monkeypatch.setattr(cc, "load_context", lambda *_a, **_k: (object(), None, None))
    monkeypatch.setattr(cc, "authorize", refuse)
    monkeypatch.setattr(cc, "create_admin_engine", no_engine)
    with pytest.raises(BootstrapError, match="not authorized"):
        cc.check("staging", backend_dir=tmp_path)
