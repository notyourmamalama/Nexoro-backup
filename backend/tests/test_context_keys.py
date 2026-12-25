# ruff: noqa: F811
# F811: shared fixtures are imported from the bootstrap test module, then used by name.
"""Signing-key loader (offline): roles, secrets, lifecycle rules, T9, rollback. No database."""

import base64
from pathlib import Path
from typing import Any

import pytest

import app.db.bootstrap as bootstrap
from app.core.env_files import env_file_path, read_env_file
from app.db import context_keys
from app.db.bootstrap import BootstrapError
from app.db.bootstrap_sql import PRECHECK_CURRENT_USER
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.migrate import HEAD, PRECHECK_VERSION_TABLE, PRECHECK_VERSIONS, REVISIONS
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE, load_context_key
from tests.synthetic import DEV_REF, TEST_REF
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _no_network,
    _sql_executed,
    backend_dir,
)

SECRET = bytes(range(32, 64))
SECRET_HEX = SECRET.hex()
SECRET_B64 = base64.urlsafe_b64encode(SECRET).decode().rstrip("=")
ENVIRON = {KEY_ID_VARIABLE: "k-2026-11", KEY_VARIABLE: SECRET_B64}


def _answers(**overrides: Any) -> dict[str, Any]:
    status = overrides.get("status", "active")
    return {
        PRECHECK_CURRENT_USER: overrides.get("current_user", "postgres"),
        PRECHECK_VERSION_TABLE: overrides.get("version_table", True),
        PRECHECK_VERSIONS: overrides.get("versions", ["ds1_0001"]),
        context_keys.KEYS_TABLE_EXISTS: overrides.get("table", True),
        context_keys.COUNT_KID: overrides.get("kid_count", 0),
        context_keys.COUNT_SECRET: overrides.get("secret_count", 0),
        context_keys.COUNT_LIVE: overrides.get("live", 1),
        context_keys.COUNT_OTHER_ACTIVE: overrides.get("other_active", 1),
        context_keys.LOCK_ROW: status,
    }


def _gate(monkeypatch: pytest.MonkeyPatch, seen: list[str] | None = None) -> None:
    def refusal(conn: Any, env: str = "test") -> None:
        if seen is not None:
            seen.append(conn.executed[-1][0])  # the last statement before the gate runs

    monkeypatch.setattr(bootstrap, "hook_gate_refusal", refusal)


def _engine(conn: FakeConn) -> Any:
    return _factory(FakeEngine(conn))


def _load(backend_dir: Path, conn: FakeConn, environ: dict[str, str] | None = None) -> str:
    return context_keys.load(
        environ or ENVIRON,
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_engine(conn),
    )


def _writes(conn: FakeConn) -> list[str]:
    return [s for s in _sql_executed(conn) if s.startswith(("INSERT", "UPDATE"))]


# ---------------------------------------------------------------- render


def test_render_is_redacted_needs_no_environment_and_shows_the_exact_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    monkeypatch.delenv(KEY_ID_VARIABLE, raising=False)
    lines = context_keys.render("load", "k-1")
    assert [ln.split("  -- ")[0].rstrip(";") for ln in lines] == [
        "SET LOCAL lock_timeout = '5s'",
        "SET LOCAL statement_timeout = '60s'",
        "SET LOCAL idle_in_transaction_session_timeout = '30s'",
        "SET LOCAL ROLE nexoro_sec_owner",
        context_keys.INSERT_KEY,
        "RESET ROLE",
    ]
    assert "2 bound parameter(s): [REDACTED]" in lines[4]
    assert "00" * 32 not in " ".join(lines)  # not even the placeholder secret is shown
    assert [ln.split("  -- ")[0].rstrip(";") for ln in context_keys.render("retire", "k-1")][
        -2
    ] == (context_keys.RETIRE_KEY)
    assert [ln.split("  -- ")[0].rstrip(";") for ln in context_keys.render("revoke", "k-1")][
        -2
    ] == (context_keys.REVOKE_KEY)


@pytest.mark.parametrize("kid", ["", "a b", "a;DROP", "x" * 65, "é", "a'b"])
def test_an_invalid_key_id_is_refused_before_anything(kid: str) -> None:
    for action in ("load", "retire", "revoke"):
        with pytest.raises(DatabaseConfigError):
            context_keys.render(action, kid)


# ---------------------------------------------------------------- secrets


def test_the_secret_is_only_ever_a_bound_parameter_and_never_returned(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch)
    conn = FakeConn(_answers())
    returned = _load(backend_dir, conn)
    assert returned == "k-2026-11"
    with_secret = [(sql, p) for sql, p in conn.executed if p and SECRET_HEX in map(str, p)]
    assert {sql for sql, _ in with_secret} == {context_keys.COUNT_SECRET, context_keys.INSERT_KEY}
    insert = next(p for sql, p in conn.executed if sql == context_keys.INSERT_KEY)
    assert insert == ("k-2026-11", SECRET_HEX)
    for sql, _ in conn.executed:
        assert SECRET_HEX not in sql and SECRET_B64 not in sql
    assert SECRET_B64 not in returned and SECRET_HEX not in returned
    assert not any(SECRET_HEX in repr(s) for s in context_keys.render_statements("retire", "k"))


def test_a_failing_insert_rolls_back_with_a_value_free_error(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch)
    conn = FakeConn(_answers(), fail_on="INSERT")
    with pytest.raises(BootstrapError) as info:
        _load(backend_dir, conn)
    text = str(info.value) + repr(info.value.__cause__) + repr(info.value.__context__)
    assert SECRET_HEX not in text and SECRET_B64 not in text and "k-2026-11" not in str(info.value)
    assert "rollback" in conn.events and "commit" not in conn.events


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {KEY_ID_VARIABLE: "k"},
        {KEY_VARIABLE: SECRET_B64},
        {KEY_ID_VARIABLE: "k", KEY_VARIABLE: "not base64 !!"},
        {KEY_ID_VARIABLE: "k", KEY_VARIABLE: base64.urlsafe_b64encode(b"short").decode()},
        {KEY_ID_VARIABLE: "bad id", KEY_VARIABLE: SECRET_B64},
    ],
)
def test_a_missing_or_weak_key_is_refused_before_any_engine(
    backend_dir: Path, environ: dict[str, str]
) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("an engine was built")

    with pytest.raises(DatabaseConfigError) as info:
        context_keys.load(
            environ, confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=no_engine
        )
    assert SECRET_B64 not in str(info.value)


# ---------------------------------------------------------------- roles and transaction


def test_role_switches_are_paired_and_the_gate_runs_as_the_bootstrap_role(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    before_gate: list[str] = []
    _gate(monkeypatch, before_gate)
    conn = FakeConn(_answers())
    _load(backend_dir, conn)
    sql = _sql_executed(conn)
    switches = [i for i, s in enumerate(sql) if s.startswith("SET LOCAL ROLE")]
    assert [sql[i] for i in switches] == [
        "SET LOCAL ROLE nexoro_owner",  # the migration record
        "SET LOCAL ROLE nexoro_sec_owner",  # the pre-check on the keys
        "SET LOCAL ROLE nexoro_sec_owner",  # the write
    ]
    for start, end in zip(switches, [*switches[1:], len(sql)], strict=True):
        assert "RESET ROLE" in sql[start:end]  # every switch is undone before the next
    assert before_gate == ["RESET ROLE"]  # the T9 gate never runs as an owner role
    write = sql.index(context_keys.INSERT_KEY)
    assert sql[write - 1] == "SET LOCAL ROLE nexoro_sec_owner" and sql[write + 1] == "RESET ROLE"
    assert sql[-1] == "RESET ROLE"
    assert conn.events[-1] == "commit" and "rollback" not in conn.events


def test_the_table_is_locked_and_a_checked_row_is_locked(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch)
    conn = FakeConn(_answers())
    context_keys.retire(
        "k-1", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_engine(conn)
    )
    sql = _sql_executed(conn)
    assert context_keys.LOCK_KEYS in sql and "FOR UPDATE" in context_keys.LOCK_ROW
    assert context_keys.LOCK_ROW in sql
    assert sql.index(context_keys.LOCK_KEYS) < sql.index(context_keys.LOCK_ROW)
    assert "SHARE ROW EXCLUSIVE" in context_keys.LOCK_KEYS  # readers (the verifier) keep working


# ---------------------------------------------------------------- T9


def test_the_hook_gate_is_enforced_and_nothing_is_written_when_it_refuses(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = FakeConn(_answers())
    with pytest.raises(BootstrapError, match="T9"):  # real gate: the fake has no driver connection
        _load(backend_dir, conn)
    assert _writes(conn) == []
    monkeypatch.setattr(
        bootstrap, "hook_gate_refusal", lambda c, env="test": "Refusing (T9 DDL-hook gate): X"
    )
    conn = FakeConn(_answers())
    with pytest.raises(BootstrapError, match="T9"):
        context_keys.revoke(
            "k-1",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_engine(FakeConn(_answers(status="retiring"))),
        )
    assert _writes(conn) == []


# ---------------------------------------------------------------- lifecycle rules


def _refused(backend_dir: Path, monkeypatch: pytest.MonkeyPatch, action: str, **kw: Any) -> None:
    _gate(monkeypatch)
    conn = FakeConn(_answers(**kw))
    engine = _engine(conn)
    with pytest.raises(BootstrapError, match="Refusing"):
        if action == "load":
            context_keys.load(
                ENVIRON, confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=engine
            )
        else:
            getattr(context_keys, action)(
                "k-1", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=engine
            )
    assert _writes(conn) == []  # refused in the pre-check, before the first statement


@pytest.mark.parametrize(
    ("action", "overrides"),
    [
        ("load", {"kid_count": 1}),
        ("load", {"secret_count": 1}),
        ("load", {"live": 2}),
        ("load", {"live": 3}),
        ("retire", {"status": "retiring"}),
        ("retire", {"status": "revoked"}),
        ("retire", {"status": None}),
        ("retire", {"other_active": 0}),
        ("revoke", {"status": "active"}),
        ("revoke", {"status": "revoked"}),
        ("revoke", {"status": None}),
        ("load", {"current_user": "someone"}),
        ("load", {"version_table": False}),
        ("load", {"versions": ["ds1_0002"]}),
        ("load", {"versions": []}),
        ("load", {"versions": ["ds1_0001", HEAD]}),  # two rows
        ("retire", {"versions": ["not_a_revision"]}),
        ("load", {"table": False}),
        ("retire", {"table": False}),
    ],
)
def test_every_unsafe_state_is_refused_before_any_write(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, action: str, overrides: dict[str, Any]
) -> None:
    _refused(backend_dir, monkeypatch, action, **overrides)


def test_the_allowed_rotation_steps_write_exactly_one_statement_each(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch)
    for action, status, statement in (
        ("load", "active", context_keys.INSERT_KEY),
        ("retire", "active", context_keys.RETIRE_KEY),
        ("revoke", "retiring", context_keys.REVOKE_KEY),
    ):
        conn = FakeConn(_answers(status=status))
        engine = _engine(conn)
        if action == "load":
            context_keys.load(
                ENVIRON, confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=engine
            )
        else:
            getattr(context_keys, action)(
                "k-1", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=engine
            )
        assert _writes(conn) == [statement]


def test_a_later_revision_of_the_chain_is_accepted_but_nothing_earlier_or_unknown(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch)
    ids = [r.id for r in REVISIONS]
    for recorded in (ids[ids.index("ds1_0001")], ids[-1]):
        conn = FakeConn(_answers(versions=[recorded]))
        context_keys.load(
            ENVIRON, confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_engine(conn)
        )
        assert _writes(conn) == [context_keys.INSERT_KEY]
    assert not context_keys._revision_allowed([])
    assert not context_keys._revision_allowed(["nope"])
    assert not context_keys._revision_allowed([ids[-1], ids[-1]])


# ---------------------------------------------------------------- authorization and CLI


def test_authorization_is_test_only_and_precedes_any_engine(backend_dir: Path) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("an engine was built")

    for ref in (None, DEV_REF, "wrong"):
        with pytest.raises((BootstrapError, TestIsolationError)):
            context_keys.retire(
                "k-1", confirm_ref=ref, backend_dir=backend_dir, engine_factory=no_engine
            )
    for argv in (
        ["load", "--env", "dev", "--confirm-ref", DEV_REF],
        ["retire", "--env", "dev", "--confirm-ref", DEV_REF, "--kid", "k"],
        ["render", "load", "--env", "dev", "--kid", "k"],
    ):
        with pytest.raises(SystemExit):
            context_keys._parser().parse_args(argv)


def test_the_cli_reads_the_key_from_the_test_env_file_and_prints_the_key_id_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    seen: dict[str, Any] = {}

    def fake_load(environ: Any, **kwargs: Any) -> str:
        seen["environ"] = dict(environ)
        return "k-2026-11"

    path = env_file_path("test", backend_dir)
    path.write_text(
        path.read_text(encoding="utf-8")
        + f"\n{KEY_ID_VARIABLE}=k-2026-11\n{KEY_VARIABLE}={SECRET_B64}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(context_keys, "BACKEND_DIR", backend_dir)
    monkeypatch.setattr(context_keys, "load", fake_load)
    monkeypatch.delenv(KEY_VARIABLE, raising=False)  # the process environment is not the source
    assert context_keys.main(["load", "--env", "test", "--confirm-ref", TEST_REF]) == 0
    out = capsys.readouterr().out
    assert "k-2026-11" in out and SECRET_B64 not in out and SECRET_HEX not in out
    assert seen["environ"] == {
        KEY_ID_VARIABLE: "k-2026-11",
        KEY_VARIABLE: SECRET_B64,
    }  # only these two

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise BootstrapError("Refusing (T9 DDL-hook gate): BLOCKED")

    monkeypatch.setattr(context_keys, "retire", refuse)
    assert (
        context_keys.main(["retire", "--env", "test", "--confirm-ref", TEST_REF, "--kid", "k"]) == 2
    )
    assert capsys.readouterr().out.startswith("ERROR: Refusing (T9")


def test_generate_writes_a_valid_key_pair_once_and_never_shows_the_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    path = env_file_path("test", backend_dir)
    before = path.read_text(encoding="utf-8")
    kid = context_keys.generate(backend_dir=backend_dir)
    after = path.read_text(encoding="utf-8")
    assert after.startswith(before) and after.count(KEY_VARIABLE + "=") == 1
    stored = read_env_file("test", backend_dir, (KEY_ID_VARIABLE, KEY_VARIABLE))
    key = load_context_key(stored)  # the loader accepts exactly what was written
    assert key is not None and key.kid == kid and len(key.secret) == 32
    with pytest.raises(DatabaseConfigError, match="already"):
        context_keys.generate(backend_dir=backend_dir)  # never overwritten, never duplicated
    assert path.read_text(encoding="utf-8") == after
    monkeypatch.setattr(context_keys, "BACKEND_DIR", backend_dir)
    other = backend_dir / "other"
    other.mkdir()
    (other / ".env.test").write_text("X=1\n", encoding="utf-8")
    assert context_keys.generate(backend_dir=other, kid="k.fixed-1") == "k.fixed-1"
    assert capsys.readouterr().out == ""  # the function itself prints nothing
    text = (other / ".env.test").read_text(encoding="utf-8")
    assert text.startswith("X=1\n") and text.endswith("\n")


def test_generate_through_the_cli_prints_the_key_id_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    monkeypatch.setattr(context_keys, "BACKEND_DIR", backend_dir)
    assert context_keys.main(["generate", "--env", "test"]) == 0
    out = capsys.readouterr().out
    secret = read_env_file("test", backend_dir, (KEY_VARIABLE,))[KEY_VARIABLE]
    assert secret not in out and "not shown" in out


def test_render_through_the_cli_reads_no_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, SECRET_B64)  # present in the environment, and still unused
    assert context_keys.main(["render", "load", "--env", "test", "--kid", "k-1"]) == 0
    out = capsys.readouterr().out
    assert SECRET_B64 not in out and SECRET_HEX not in out and "[REDACTED]" in out
