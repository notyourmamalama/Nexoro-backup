"""Bootstrap CLI safety (offline): authorization, pre-checks, one transaction, rollback, redaction.

A fake engine records every statement; ``psycopg.connect`` is patched to fail if ever reached.
"""

import contextlib
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

import app.db.bootstrap as bootstrap
from app.db.bootstrap import BootstrapError, apply, authorize, main, render, teardown, verify
from app.db.bootstrap_sql import (
    PRECHECK_CURRENT_USER,
    PRECHECK_EXISTING_ROLES,
    PRECHECK_EXISTING_SCHEMAS,
    PRECHECK_FUNCTIONS_IN_SCHEMAS,
    PRECHECK_OBJECTS_IN_SCHEMAS,
    PRECHECK_SCHEMA_DEPENDENTS,
    PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES,
)
from app.db.catalog import (
    Q_DEFAULT_ACL,
    Q_MEMBERSHIPS,
    Q_MIGRATION_PRIVILEGES,
    Q_ROLE_SETTINGS,
    Q_ROLES,
    Q_SCHEMA_ACL,
)
from app.db.engine import FORBIDDEN_LIBPQ_ENV
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS
from app.db.settings import database_settings_from_mapping
from tests.synthetic import (
    DEV_DB_PASSWORD_ENC,
    DEV_REF,
    TEST_APP_PASSWORD,
    TEST_REF,
    admin_url,
    assert_no_secrets,
    mapping,
    write_cert,
    write_env,
)
from tests.test_catalog import SETCONFIG, _defaults, _memberships, _roles, _schemas

SETTER_CALL = "SELECT pg_temp.nexoro_set_app_password(%s)"


# ---------------------------------------------------------------- fakes


class FakeResult:
    def __init__(self, value: Any) -> None:
        self.value = value

    def scalar(self) -> Any:
        return self.value

    def scalars(self) -> "FakeResult":
        return self

    def all(self) -> Any:
        return self.value

    def mappings(self) -> "FakeResult":
        return self

    def one(self) -> Any:
        return self.value


def _driver_error(cls: Any, sql: str, params: Any, sqlstate: str) -> Any:
    """A SQLAlchemy-wrapped driver error whose original message embeds the parameter values."""
    orig = Exception(f"server said no; params were {params!r}")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    return cls(sql, params, orig)


class FakeConn:
    def __init__(
        self, answers: dict[str, Any], fail_on: str | None = None, fail_commit: bool = False
    ) -> None:
        self.answers = answers
        self.fail_on = fail_on
        self.fail_commit = fail_commit
        self.executed: list[tuple[str, Any]] = []
        self.options: list[dict[str, Any] | None] = []
        self.events: list[str] = []

    def exec_driver_sql(
        self, sql: str, params: Any = None, execution_options: dict[str, Any] | None = None
    ) -> FakeResult:
        self.executed.append((sql, params))
        self.options.append(execution_options)
        if self.fail_on is not None and sql.startswith(self.fail_on):
            raise _driver_error(ProgrammingError, sql, params, "42501")
        answer = self.answers.get(sql)
        return FakeResult(answer(params) if callable(answer) else answer)

    def begin(self) -> "FakeTx":
        self.events.append("begin")
        return FakeTx(self.events, self.fail_commit)


class FakeTx:
    """Like SQLAlchemy's RootTransaction: usable directly or as a context manager."""

    def __init__(self, events: list[str], fail_commit: bool = False) -> None:
        self.events = events
        self.fail_commit = fail_commit

    def commit(self) -> None:
        if self.fail_commit:
            self.events.append("commit-failed")
            raise _driver_error(OperationalError, "COMMIT", None, "08006")
        self.events.append("commit")

    def rollback(self) -> None:
        self.events.append("rollback")

    def __enter__(self) -> "FakeTx":
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        self.rollback() if exc_type is not None else self.commit()


class FakeEngine:
    def __init__(self, conn: FakeConn, fail_connect: bool = False) -> None:
        self.conn = conn
        self.fail_connect = fail_connect
        self.disposed = False
        self.factory_args: tuple[Any, ...] = ()
        self.factory_kwargs: dict[str, Any] = {}

    @contextlib.contextmanager
    def connect(self) -> Iterator[FakeConn]:
        if self.fail_connect:
            raise _driver_error(OperationalError, "connect", None, "08001")
        yield self.conn

    def dispose(self) -> None:
        self.disposed = True


def _factory(engine: FakeEngine) -> Any:
    def make(*args: Any, **kwargs: Any) -> FakeEngine:
        engine.factory_args, engine.factory_kwargs = args, kwargs
        return engine

    return make


def _apply_answers(**overrides: Any) -> dict[str, Any]:
    def roles(params: Any) -> list[str]:
        wanted = params[0]
        if set(wanted) == set(ALL_NEXORO_ROLES):
            return list(overrides.get("existing_nexoro_roles", []))
        return [r for r in wanted if r not in overrides.get("missing_required", [])]

    return {
        PRECHECK_CURRENT_USER: overrides.get("current_user", "postgres"),
        PRECHECK_EXISTING_ROLES: roles,
        PRECHECK_EXISTING_SCHEMAS: overrides.get("existing_schemas", []),
    }


def _teardown_answers(**overrides: Any) -> dict[str, Any]:
    return {
        PRECHECK_CURRENT_USER: "postgres",
        PRECHECK_EXISTING_ROLES: overrides.get("roles", list(ALL_NEXORO_ROLES)),
        PRECHECK_OBJECTS_IN_SCHEMAS: overrides.get("objects", 0),
        PRECHECK_FUNCTIONS_IN_SCHEMAS: overrides.get("functions", 0),
        PRECHECK_SCHEMA_DEPENDENTS: overrides.get("dependents", 0),
        PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES: overrides.get("foreign", 0),
        Q_MEMBERSHIPS: overrides.get("memberships", _memberships()),
    }


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in FORBIDDEN_LIBPQ_ENV:
        monkeypatch.delenv(name, raising=False)
    with patch("psycopg.connect", side_effect=AssertionError("network connection attempted")):
        yield


@pytest.fixture(autouse=True)
def _hook_gate_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover the runners' own pre-checks. The T9 hook gate needs a real driver
    connection, so it is stubbed to pass HERE ONLY; ``tests/test_hook_gate.py`` tests the real gate
    and that every runner is wired to it."""
    monkeypatch.setattr(bootstrap, "hook_gate_refusal", lambda conn, env="test": None)


@pytest.fixture
def backend_dir(tmp_path: Path) -> Path:
    write_cert(tmp_path)
    write_env(tmp_path / ".env.test", mapping(NEXORO_APP_CONNECTION_LIMIT="7"))
    write_env(
        tmp_path / ".env",
        mapping(
            ENVIRONMENT="development",
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
            NEXORO_APP_CONNECTION_LIMIT="7",
        ),
    )
    return tmp_path


def _sql_executed(conn: FakeConn) -> list[str]:
    return [sql for sql, _ in conn.executed]


# ---------------------------------------------------------------- render


def test_render_does_not_connect_or_read_the_password(backend_dir: Path) -> None:
    with patch.object(bootstrap, "scram_sha256_verifier", side_effect=AssertionError("pw read")):
        lines = render("test", backend_dir)
    text = "\n".join(lines)
    assert "CREATE ROLE nexoro_app LOGIN" in text
    assert "[REDACTED]" in text
    assert_no_secrets(text)


def test_render_refuses_without_a_connection_limit(backend_dir: Path) -> None:
    write_env(backend_dir / ".env.test", mapping())
    with pytest.raises(DatabaseConfigError, match="CONNECTION_LIMIT"):
        render("test", backend_dir)


# ---------------------------------------------------------------- authorization


def _test_settings() -> Any:
    return database_settings_from_mapping(mapping())


def test_mutation_requires_matching_confirm_ref(backend_dir: Path) -> None:
    for ref in (None, "", DEV_REF, TEST_REF.upper(), TEST_REF + " "):
        with pytest.raises(BootstrapError, match="confirm-ref"):
            authorize(
                "test",
                _test_settings(),
                mutating=True,
                confirm_ref=ref,
                allow_dev=False,
                backend_dir=backend_dir,
            )
    authorize(
        "test",
        _test_settings(),
        mutating=True,
        confirm_ref=TEST_REF,
        allow_dev=False,
        backend_dir=backend_dir,
    )


def test_test_target_must_pass_the_isolation_guard(backend_dir: Path) -> None:
    write_env(backend_dir / ".env", mapping(ENVIRONMENT="development"))  # same ref as test
    with pytest.raises(TestIsolationError):
        authorize(
            "test",
            _test_settings(),
            mutating=False,
            confirm_ref=None,
            allow_dev=False,
            backend_dir=backend_dir,
        )


def test_test_target_must_match_the_guarded_settings(backend_dir: Path) -> None:
    other = database_settings_from_mapping(
        mapping(
            SUPABASE_PROJECT_REF="otherrefcccccccccccc",
            SUPABASE_URL="https://otherrefcccccccccccc.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref="otherrefcccccccccccc"),
        )
    )
    with pytest.raises(BootstrapError, match="differ"):
        authorize(
            "test",
            other,
            mutating=False,
            confirm_ref=None,
            allow_dev=False,
            backend_dir=backend_dir,
        )


def test_dev_needs_development_environment_and_allow_dev() -> None:
    dev = database_settings_from_mapping(
        mapping(
            ENVIRONMENT="development",
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
        )
    )
    with pytest.raises(BootstrapError, match="allow-dev"):
        authorize("dev", dev, mutating=True, confirm_ref=DEV_REF, allow_dev=False)
    authorize("dev", dev, mutating=True, confirm_ref=DEV_REF, allow_dev=True)
    authorize("dev", dev, mutating=False, confirm_ref=None, allow_dev=False)
    wrong_env = database_settings_from_mapping(mapping(ENVIRONMENT="production"))
    with pytest.raises(BootstrapError, match="ENVIRONMENT=development"):
        authorize("dev", wrong_env, mutating=False, confirm_ref=None, allow_dev=True)


# ---------------------------------------------------------------- apply


def test_apply_runs_prechecks_then_all_statements_in_one_committed_transaction(
    backend_dir: Path,
) -> None:
    conn = FakeConn(_apply_answers())
    engine = FakeEngine(conn)
    count = apply(
        "test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(engine)
    )
    assert conn.events == ["begin", "commit"]
    assert engine.disposed
    assert engine.factory_kwargs == {"for_migrations": True}
    sqls = _sql_executed(conn)
    assert sqls[:5] == [
        PRECHECK_CURRENT_USER,
        PRECHECK_EXISTING_ROLES,
        PRECHECK_EXISTING_SCHEMAS,
        PRECHECK_EXISTING_ROLES,
        "SET LOCAL lock_timeout = '5s'",
    ]
    assert len(sqls) - 4 == count
    setter = [(s, p) for s, p in conn.executed if s == SETTER_CALL]
    assert len(setter) == 1
    (verifier,) = setter[0][1]
    assert verifier.startswith("SCRAM-SHA-256$4096:")
    assert TEST_APP_PASSWORD not in verifier
    for sql, params in conn.executed:
        assert TEST_APP_PASSWORD not in sql
        assert verifier not in sql
        if sql != SETTER_CALL and params is not None:
            assert verifier not in repr(params)
    # Bootstrap statements: parameterless ones go with no_parameters (never placeholder-parsed).
    for (sql, params), options in list(zip(conn.executed, conn.options, strict=True))[4:]:
        if sql == SETTER_CALL:
            assert options is None and params == (verifier,)
        else:
            assert params is None and options == {"no_parameters": True}, sql


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ({"current_user": "supabase_admin"}, "must run as postgres"),
        ({"existing_nexoro_roles": ["nexoro_app"]}, "roles already exist"),
        ({"existing_schemas": ["nexoro"]}, "schemas already exist"),
        ({"missing_required": ["anon"]}, "required roles are missing"),
    ],
)
def test_apply_prechecks_refuse_and_roll_back_before_any_change(
    backend_dir: Path, answers: dict[str, Any], message: str
) -> None:
    conn = FakeConn(_apply_answers(**answers))
    engine = FakeEngine(conn)
    with pytest.raises(BootstrapError, match=message):
        apply(
            "test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(engine)
        )
    assert conn.events == ["begin", "rollback"]
    assert engine.disposed
    assert not [s for s in _sql_executed(conn) if not s.startswith("SELECT")]


def test_apply_refuses_before_building_an_engine(backend_dir: Path) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("engine built")

    with pytest.raises(BootstrapError, match="confirm-ref"):
        apply("test", confirm_ref=DEV_REF, backend_dir=backend_dir, engine_factory=no_engine)
    with pytest.raises(BootstrapError, match="allow-dev"):
        apply("dev", confirm_ref=DEV_REF, backend_dir=backend_dir, engine_factory=no_engine)
    write_env(backend_dir / ".env.test", mapping())
    with pytest.raises(DatabaseConfigError, match="CONNECTION_LIMIT"):
        apply("test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=no_engine)


def test_apply_to_dev_with_allow_dev(backend_dir: Path) -> None:
    conn = FakeConn(_apply_answers())
    apply(
        "dev",
        confirm_ref=DEV_REF,
        allow_dev=True,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(conn)),
    )
    assert conn.events == ["begin", "commit"]


@pytest.mark.parametrize("fail_on", ["CREATE SCHEMA nexoro_sec", SETTER_CALL])
def test_failure_mid_way_rolls_back_with_a_value_free_error(
    backend_dir: Path, fail_on: str
) -> None:
    conn = FakeConn(_apply_answers(), fail_on=fail_on)
    engine = FakeEngine(conn)
    with pytest.raises(BootstrapError) as info:
        apply(
            "test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(engine)
        )
    exc = info.value
    assert conn.events == ["begin", "rollback"]
    assert engine.disposed
    assert "sqlstate=42501" in str(exc)
    assert "rolled back" in str(exc)
    # No chain at all: the driver error (which holds the parameter values) is unreachable.
    assert exc.__cause__ is None and exc.__context__ is None
    text = str(exc) + repr(exc) + "".join(traceback.format_exception(exc))
    assert_no_secrets(text)
    assert "SCRAM-SHA-256$" not in text and "params were" not in text
    assert _sql_executed(conn)[-1].startswith(fail_on)


def _assert_value_free(exc: BaseException) -> None:
    assert exc.__cause__ is None and exc.__context__ is None
    text = str(exc) + repr(exc) + "".join(traceback.format_exception(exc))
    assert_no_secrets(text)
    assert "SCRAM-SHA-256$" not in text and "params were" not in text


def test_commit_failure_is_value_free_and_reports_unknown_outcome(backend_dir: Path) -> None:
    conn = FakeConn(_apply_answers(), fail_commit=True)
    engine = FakeEngine(conn)
    try:
        apply(
            "test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(engine)
        )
    except Exception as exc:  # broad on purpose: the exact type is asserted below
        caught: BaseException = exc
    else:
        pytest.fail("expected BootstrapError; nothing was raised")
    assert type(caught) is BootstrapError
    assert "failed (08006)" in str(caught) and "unless 'verify'" in str(caught)
    assert conn.events == ["begin", "commit-failed"]
    assert engine.disposed
    _assert_value_free(caught)


def test_connection_failure_is_value_free(backend_dir: Path) -> None:
    for run in (
        lambda f: apply("test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=f),
        lambda f: teardown("test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=f),
        lambda f: verify("test", backend_dir=backend_dir, engine_factory=f),
    ):
        engine = FakeEngine(FakeConn({}), fail_connect=True)
        with pytest.raises(BootstrapError, match="08001") as info:
            run(_factory(engine))
        assert engine.disposed
        _assert_value_free(info.value)


def test_verify_query_failure_is_value_free(backend_dir: Path) -> None:
    conn = FakeConn(_verify_answers(), fail_on="SELECT rolname")
    engine = FakeEngine(conn)
    with pytest.raises(BootstrapError, match="Read-only verification failed") as info:
        verify("test", backend_dir=backend_dir, engine_factory=_factory(engine))
    assert conn.events == ["begin", "rollback"]
    assert engine.disposed
    _assert_value_free(info.value)


# ---------------------------------------------------------------- teardown


def test_teardown_is_test_only(backend_dir: Path) -> None:
    with pytest.raises(BootstrapError, match="test-only"):
        teardown("dev", confirm_ref=DEV_REF, backend_dir=backend_dir)


def test_teardown_happy_path(backend_dir: Path) -> None:
    conn = FakeConn(_teardown_answers())
    engine = FakeEngine(conn)
    teardown("test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(engine))
    assert conn.events == ["begin", "commit"]
    sqls = _sql_executed(conn)
    # the login role first, then every owner role (``ALL_NEXORO_ROLES`` ends with the login role)
    assert sqls[-5:] == [f"DROP ROLE {r}" for r in ("nexoro_app", *ALL_NEXORO_ROLES[:-1])]
    assert not [s for s in sqls if "CASCADE" in s.upper()]


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ({"roles": ["nexoro_app"]}, "not all present"),
        ({"objects": 1}, "not empty"),
        ({"functions": 2}, "not empty"),
        ({"dependents": 1}, "not empty"),  # e.g. a type, domain or extension in a Nexoro schema
        ({"foreign": 1}, "outside the Nexoro schemas"),  # e.g. public.t owned by nexoro_owner
        (
            {
                "memberships": [
                    *_memberships(),
                    {
                        "role": "nexoro_owner",
                        "member": "authenticator",
                        "admin_option": False,
                        "inherit_option": False,
                        "set_option": True,
                    },
                ]
            },
            "unexpected role memberships",
        ),
        (
            {"memberships": [{**m, "inherit_option": True} for m in _memberships()]},
            "unexpected role memberships",
        ),
    ],
)
def test_teardown_refuses_unexpected_state(
    backend_dir: Path, answers: dict[str, Any], message: str
) -> None:
    conn = FakeConn(_teardown_answers(**answers))
    with pytest.raises(BootstrapError, match=message):
        teardown(
            "test",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    assert conn.events == ["begin", "rollback"]
    assert not [s for s in _sql_executed(conn) if s.startswith("DROP")]


def test_teardown_requires_confirm_ref(backend_dir: Path) -> None:
    with pytest.raises(BootstrapError, match="confirm-ref"):
        teardown("test", confirm_ref=DEV_REF, backend_dir=backend_dir)


def test_teardown_prechecks_cover_every_dependency_query(backend_dir: Path) -> None:
    conn = FakeConn(_teardown_answers())
    teardown(
        "test",
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(conn)),
    )
    executed = dict(conn.executed)
    assert executed[PRECHECK_SCHEMA_DEPENDENTS] == (list(ALL_NEXORO_SCHEMAS),)
    assert executed[PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES] == (
        list(ALL_NEXORO_ROLES),
        list(ALL_NEXORO_SCHEMAS),
        list(ALL_NEXORO_ROLES[:-1]),  # the owner roles
    )
    first_drop = next(i for i, (s, _) in enumerate(conn.executed) if s.startswith("DROP"))
    assert all(s.startswith(("SELECT", "SET LOCAL")) for s, _ in conn.executed[:first_drop])


def test_teardown_refuses_dev_and_invalid_test_isolation(backend_dir: Path) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("engine built")

    with pytest.raises(BootstrapError, match="test-only"):
        teardown("dev", confirm_ref=DEV_REF, backend_dir=backend_dir, engine_factory=no_engine)
    # .env.test pointing at the dev project (same ref as backend/.env) is refused by the guard.
    write_env(
        backend_dir / ".env.test",
        mapping(
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
        ),
    )
    with pytest.raises(TestIsolationError):
        teardown("test", confirm_ref=DEV_REF, backend_dir=backend_dir, engine_factory=no_engine)
    write_env(backend_dir / ".env.test", mapping(ENVIRONMENT="development"))
    with pytest.raises(TestIsolationError):
        teardown("test", confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=no_engine)


# ---------------------------------------------------------------- verify


def _verify_answers() -> dict[str, Any]:
    return {
        Q_ROLES: _roles(),
        Q_MEMBERSHIPS: _memberships(),
        Q_SCHEMA_ACL: _schemas(),
        Q_DEFAULT_ACL: _defaults(),
        Q_ROLE_SETTINGS: SETCONFIG,
        Q_MIGRATION_PRIVILEGES: {"usage": False, "create": False},
    }


def test_verify_is_read_only_and_passes_on_the_designed_state(backend_dir: Path) -> None:
    conn = FakeConn(_verify_answers())
    engine = FakeEngine(conn)
    results = verify("test", backend_dir=backend_dir, engine_factory=_factory(engine))
    assert all(r.passed for r in results)
    sqls = _sql_executed(conn)
    assert sqls[0] == "SET TRANSACTION READ ONLY"
    assert all(s.startswith(("SET TRANSACTION READ ONLY", "SELECT")) for s in sqls)
    assert conn.events == ["begin", "rollback"]
    assert engine.disposed


def test_verify_reports_failures(backend_dir: Path) -> None:
    answers = _verify_answers()
    answers[Q_MIGRATION_PRIVILEGES] = {"usage": True, "create": False}
    results = verify(
        "test", backend_dir=backend_dir, engine_factory=_factory(FakeEngine(FakeConn(answers)))
    )
    assert [r.name for r in results if not r.passed] == [
        "MIG-T1: nexoro_app has no USAGE on nexoro_migrations"
    ]


# ---------------------------------------------------------------- main()


def _run_main(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    backend_dir: Path,
    argv: list[str],
    conn: FakeConn | None = None,
) -> tuple[int, str]:
    monkeypatch.setattr(bootstrap, "BACKEND_DIR", backend_dir)
    monkeypatch.setattr(bootstrap, "resolve_addresses", lambda host, port: ["203.0.113.10"])
    if conn is not None:
        monkeypatch.setattr(bootstrap, "create_admin_engine", _factory(FakeEngine(conn)))
    else:
        monkeypatch.setattr(bootstrap, "create_admin_engine", lambda *a, **k: pytest.fail("db"))
    code = main(argv)
    out = capsys.readouterr()
    return code, out.out + out.err


def test_main_render_prints_redacted_sql(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _run_main(monkeypatch, capsys, backend_dir, ["render", "--env", "test"])
    assert code == 0
    assert "[REDACTED]" in output
    assert_no_secrets(output)


def test_main_apply_success_and_refusal_output_is_value_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _run_main(
        monkeypatch,
        capsys,
        backend_dir,
        ["apply", "--env", "test", "--confirm-ref", TEST_REF],
        FakeConn(_apply_answers()),
    )
    assert code == 0
    assert "one transaction" in output
    assert_no_secrets(output)
    assert "SCRAM-SHA-256$" not in output

    code, output = _run_main(
        monkeypatch, capsys, backend_dir, ["apply", "--env", "test", "--confirm-ref", "wrong"]
    )
    assert code == 2
    assert output.startswith("ERROR: Refusing")
    assert_no_secrets(output)

    conn = FakeConn(_apply_answers(), fail_on=SETTER_CALL)
    code, output = _run_main(
        monkeypatch,
        capsys,
        backend_dir,
        ["apply", "--env", "test", "--confirm-ref", TEST_REF],
        conn,
    )
    assert code == 2
    assert "sqlstate=42501" in output
    assert_no_secrets(output)
    assert "SCRAM-SHA-256$" not in output


def test_main_apply_requires_confirm_ref_argument(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    with pytest.raises(SystemExit) as info:
        _run_main(monkeypatch, capsys, backend_dir, ["apply", "--env", "test"])
    assert info.value.code == 2
    with pytest.raises(SystemExit):
        _run_main(
            monkeypatch,
            capsys,
            backend_dir,
            ["teardown", "--env", "test", "--allow-dev", "--confirm-ref", TEST_REF],
        )


def test_main_verify_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _run_main(
        monkeypatch, capsys, backend_dir, ["verify", "--env", "test"], FakeConn(_verify_answers())
    )
    assert code == 0
    assert "[FAIL]" not in output and "[PASS]" in output
    answers = _verify_answers()
    answers[Q_ROLES] = [r for r in _roles() if r["rolname"] != "nexoro_app"]
    code, output = _run_main(
        monkeypatch, capsys, backend_dir, ["verify", "--env", "test"], FakeConn(answers)
    )
    assert code == 1
    assert "[FAIL] role nexoro_app exists (missing)" in output
    assert_no_secrets(output)


def test_main_missing_env_file_is_a_clean_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    (backend_dir / ".env.test").unlink()
    code, output = _run_main(monkeypatch, capsys, backend_dir, ["render", "--env", "test"])
    assert code == 2
    assert output.startswith("ERROR:")


def test_all_nexoro_schemas_are_checked_by_prechecks(backend_dir: Path) -> None:
    conn = FakeConn(_apply_answers())
    apply(
        "test",
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(conn)),
    )
    schema_check = next(p for s, p in conn.executed if s == PRECHECK_EXISTING_SCHEMAS)
    assert schema_check == (list(ALL_NEXORO_SCHEMAS),)


# ---------------------------------------------------------------- one address, one login


def _capturing_factory(seen: list[dict[str, Any]]) -> Any:
    def make(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise RuntimeError("stop: the engine was requested")

    return make


@pytest.mark.parametrize(
    "call",
    [
        lambda d, r: apply("test", confirm_ref=TEST_REF, backend_dir=d, resolve=r),
        lambda d, r: teardown("test", confirm_ref=TEST_REF, backend_dir=d, resolve=r),
        lambda d, r: verify("test", backend_dir=d, resolve=r),
    ],
)
def test_the_real_engine_is_pinned_to_one_resolved_address(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path, call: Any
) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(bootstrap, "create_admin_engine", _capturing_factory(seen))
    with pytest.raises(RuntimeError, match="stop"):
        call(backend_dir, lambda host, port: ["203.0.113.10", "203.0.113.11"])
    assert seen == [{"for_migrations": True, "hostaddr": "203.0.113.10"}]


@pytest.mark.parametrize("answers", [[], ["not-an-ip"]])
def test_an_unresolvable_pooler_refuses_before_any_engine(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path, answers: list[str]
) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(bootstrap, "create_admin_engine", _capturing_factory(seen))
    with pytest.raises(DatabaseConfigError, match="resolved"):
        apply("test", confirm_ref=TEST_REF, backend_dir=backend_dir, resolve=lambda h, p: answers)
    assert seen == []
