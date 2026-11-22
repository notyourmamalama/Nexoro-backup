"""Stage 1.2b inspection runner and CLI (offline): target lock, read-only transactions, rollback,
TLS probes and value-free output. ``psycopg.connect`` is replaced by fakes; nothing connects.
"""

import ast
import contextlib
import io
import logging
import os
import traceback
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import psycopg
import pytest

import app.db.inspection as inspection
import app.db.tls_probe as tls_probe
from app.db import ddl_hook_policy
from app.db.ddl_hook_policy import (
    SECURITY_ATTRIBUTES,
    ApprovalRecord,
    ApprovedFunction,
    ApprovedRole,
    RoleAttributes,
)
from app.db.engine import FORBIDDEN_LIBPQ_ENV, REQUIRED_AUTH
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.inspection import SCRAM_STATUS_LINE, InspectionError, main, read_only_session, run
from app.db.inspection_checks import Unavailable
from app.db.inspection_sql import (
    INSPECTION_QUERIES,
    Q_DATABASE_OWNER,
    Q_EVENT_TRIGGERS,
    Q_EXISTING_ROLES,
    Q_EXISTING_SCHEMAS,
    Q_FUNCTION_DEPENDENCIES,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_MEMBERSHIP_EDGES,
    Q_MEMBERSHIPS,
    Q_ROLE_ATTRIBUTES,
    Q_ROLE_CAPABILITIES,
    Q_ROLE_SNAPSHOT,
    Q_SCHEMA_CREATE_PRIVILEGES,
    Q_SESSION,
    Q_SETTINGS,
    Q_SHDEPEND_BASELINE,
    RELEASE_SQL,
    ROLLBACK_TO_SQL,
    SAVEPOINT_SQL,
    SAVEPOINT_STATEMENTS,
)
from app.db.role_graph import build_graph, model_capabilities
from app.db.tls_probe import MISMATCH_HOSTNAME, PROBE_FORBIDDEN_ENV, WRONG_CA_FIXTURE
from tests.synthetic import (
    DEV_DB_PASSWORD_ENC,
    DEV_REF,
    POOLER_HOST,
    TEST_DB_PASSWORD,
    TEST_REF,
    admin_url,
    assert_no_secrets,
    count_sensitive_patterns,
    mapping,
    write_env,
    write_probe_cas,
)

IP = "198.51.100.7"
SESSION_ROW = {
    "user_name": "postgres",
    "session_name": "postgres",
    "database_name": "postgres",
    "read_only": "on",
    "isolation": "repeatable read",
    "server_version_num": "170011",
}


# ---------------------------------------------------------------- fakes


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.events.append(("execute", sql))
        self.conn.params.append(params)
        if self.conn.closed:
            raise psycopg.OperationalError("the connection is closed")
        answer = self.conn.answers.get(sql, [])
        if isinstance(answer, Exception):
            raise answer
        self._rows = list(answer)

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class FakeConn:
    def __init__(self, answers: dict[str, Any] | None = None, ssl: bool = True) -> None:
        self.answers: dict[str, Any] = {Q_SESSION: [SESSION_ROW], **(answers or {})}
        self.events: list[tuple[str, Any]] = []
        self.params: list[Any] = []
        self.closed = False
        self.pgconn = types.SimpleNamespace(ssl_in_use=ssl)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("autocommit", "read_only", "isolation_level"):
            self.events.append((name, value))
        object.__setattr__(self, name, value)

    def cursor(self, row_factory: Any = None) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.events.append(("rollback", None))

    def close(self) -> None:
        self.events.append(("close", None))
        self.closed = True


class Connector:
    """Records psycopg.connect calls; returns a FakeConn or raises per probe."""

    def __init__(
        self,
        answers: dict[str, Any] | None = None,
        *,
        wrong_host_connects: bool = False,
        wrong_ca_error: str = "SSL error: certificate verify failed",
        binding_error: str | None = None,
        scram_error: str | None = None,
    ) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []
        self.conns: list[FakeConn] = []
        self.wrong_host_connects = wrong_host_connects
        self.wrong_ca_error = wrong_ca_error
        self.passfile_existed: list[bool] = []
        self.binding_error = binding_error
        self.scram_error = scram_error

    def __call__(self, **kwargs: Any) -> FakeConn:
        self.calls.append(kwargs)
        if "passfile" in kwargs:
            self.passfile_existed.append(os.path.lexists(kwargs["passfile"]))
        if kwargs.get("host") == MISMATCH_HOSTNAME and not self.wrong_host_connects:
            raise psycopg.OperationalError(
                f'connection to server at "{IP}", port 5432 failed: server certificate for '
                f'"{POOLER_HOST}" does not match host name "{MISMATCH_HOSTNAME}"'
            )
        if kwargs.get("channel_binding") == "require" and self.binding_error:
            raise psycopg.OperationalError(f"{POOLER_HOST} ({IP}): {self.binding_error}")
        if kwargs.get("require_auth") == "scram-sha-256" and self.scram_error:
            raise psycopg.OperationalError(f"{POOLER_HOST} ({IP}): {self.scram_error}")
        if str(kwargs.get("sslrootcert", "")).endswith("unrelated-test-ca.pem"):
            raise psycopg.OperationalError(f"{POOLER_HOST} ({IP}): {self.wrong_ca_error}")
        conn = FakeConn(self.answers)
        self.conns.append(conn)
        return conn


def _resolve(host: str, port: int) -> list[str]:
    assert host == POOLER_HOST and port == 5432
    return [IP]


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (*FORBIDDEN_LIBPQ_ENV, *PROBE_FORBIDDEN_ENV):
        monkeypatch.delenv(name, raising=False)
    with (
        patch("psycopg.connect", side_effect=AssertionError("network connection attempted")),
        patch("socket.getaddrinfo", side_effect=AssertionError("DNS lookup attempted")),
    ):
        yield


@pytest.fixture
def backend_dir(tmp_path: Path) -> Path:
    write_probe_cas(tmp_path)
    write_env(tmp_path / ".env.test", mapping())
    write_env(
        tmp_path / ".env",
        mapping(
            ENVIRONMENT="development",
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
        ),
    )
    return tmp_path


def _executed(conn: FakeConn) -> list[str]:
    return [sql for kind, sql in conn.events if kind == "execute"]


def _assert_value_free(text: str) -> None:
    assert_no_secrets(text)
    for value in (POOLER_HOST, IP, TEST_REF, DEV_REF, TEST_DB_PASSWORD):
        assert value not in text


# ---------------------------------------------------------------- read-only session


def test_psycopg_starts_read_only_connections_with_begin_read_only() -> None:
    stub = types.SimpleNamespace(
        _begin_statement=b"", isolation_level=None, read_only=True, deferrable=None
    )
    assert psycopg.BaseConnection._get_tx_start_command(stub) == b"BEGIN READ ONLY"  # type: ignore[arg-type]


def test_psycopg_starts_inspection_sessions_with_repeatable_read_read_only() -> None:
    stub = types.SimpleNamespace(
        _begin_statement=b"",
        isolation_level=psycopg.IsolationLevel.REPEATABLE_READ,
        read_only=True,
        deferrable=None,
    )
    assert (
        psycopg.BaseConnection._get_tx_start_command(stub)  # type: ignore[arg-type]
        == b"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
    )


def test_psycopg_exposes_ssl_in_use() -> None:
    assert hasattr(psycopg.pq.PGconn, "ssl_in_use")


def test_session_sets_read_only_before_any_sql_and_always_rolls_back() -> None:
    conn = FakeConn()
    with read_only_session(lambda **_: conn, {}) as session:
        assert session.info["user_name"] == "postgres"
        session.query(Q_ROLE_ATTRIBUTES)
    assert conn.events[:4] == [
        ("autocommit", False),
        ("read_only", True),
        ("isolation_level", psycopg.IsolationLevel.REPEATABLE_READ),
        ("execute", Q_SESSION),  # first SQL after BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY
    ]
    assert conn.events[-2:] == [("rollback", None), ("close", None)]
    assert _executed(conn)[1:] == [SAVEPOINT_SQL, Q_ROLE_ATTRIBUTES, RELEASE_SQL]


@pytest.mark.parametrize("isolation", ["read committed", "serializable", None])
def test_session_refuses_when_not_repeatable_read_and_still_cleans_up(isolation: Any) -> None:
    conn = FakeConn({Q_SESSION: [{**SESSION_ROW, "isolation": isolation}]})
    with (
        pytest.raises(InspectionError, match="not REPEATABLE READ"),
        read_only_session(lambda **_: conn, {}),
    ):
        pytest.fail("body must not run")  # pragma: no cover
    assert _executed(conn) == [Q_SESSION]
    assert conn.events[-2:] == [("rollback", None), ("close", None)]


def test_session_refuses_when_not_read_only_and_still_cleans_up() -> None:
    conn = FakeConn({Q_SESSION: [{**SESSION_ROW, "read_only": "off"}]})
    with (
        pytest.raises(InspectionError, match="not read-only"),
        read_only_session(lambda **_: conn, {}),
    ):
        pytest.fail("body must not run")  # pragma: no cover
    assert _executed(conn) == [Q_SESSION]
    assert conn.events[-2:] == [("rollback", None), ("close", None)]


def test_refused_query_rolls_back_to_savepoint_and_others_continue() -> None:
    conn = FakeConn({Q_MEMBERSHIPS: psycopg.errors.InsufficientPrivilege("permission denied")})
    with read_only_session(lambda **_: conn, {}) as session:
        refused = session.query(Q_MEMBERSHIPS)
        allowed = session.query(Q_ROLE_ATTRIBUTES)
    assert refused == Unavailable("42501")
    assert allowed == []
    assert _executed(conn)[1:] == [
        SAVEPOINT_SQL, Q_MEMBERSHIPS, ROLLBACK_TO_SQL, SAVEPOINT_SQL, Q_ROLE_ATTRIBUTES, RELEASE_SQL
    ]  # fmt: skip


def test_rollback_and_close_happen_when_the_body_fails() -> None:
    conn = FakeConn()
    with pytest.raises(ValueError, match="boom"), read_only_session(lambda **_: conn, {}):
        raise ValueError("boom")
    assert conn.events[-2:] == [("rollback", None), ("close", None)]


def test_connection_failure_is_value_free(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**_: Any) -> Any:
        raise psycopg.OperationalError(
            f'connection to server at "{POOLER_HOST}" ({IP}), port 5432 failed: FATAL: password '
            f'authentication failed for user "postgres.{TEST_REF}" {TEST_DB_PASSWORD}'
        )

    with pytest.raises(InspectionError) as info, read_only_session(fail, {}):
        pass  # pragma: no cover
    exc = info.value
    assert str(exc) == "Connection failed (authentication)"
    assert exc.__cause__ is None and exc.__context__ is None
    _assert_value_free(str(exc) + "".join(traceback.format_exception(exc)))


def test_libpq_environment_is_checked_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGSSLMODE", "disable")
    connector = Connector()
    with pytest.raises(Exception, match="PGSSLMODE"), read_only_session(connector, {}):
        pass  # pragma: no cover
    assert connector.calls == []


# ---------------------------------------------------------------- run(): all inspections


def _answers() -> dict[str, Any]:
    return {
        Q_SETTINGS: [
            {"name": "log_statement", "setting": "ddl", "source": "configuration file"},
            {"name": "supautils.hidden_thing", "setting": "HIDDEN-VALUE", "source": "default"},
        ],
        Q_EXISTING_ROLES: [{"rolname": r} for r in ("anon", "authenticated", "service_role")],
        Q_SHDEPEND_BASELINE: [
            {
                "role_name": "postgres",
                "scope": "this database",
                "catalog_name": "pg_class",
                "deptype": "o",
                "entries": 3,
            }
        ],  # fmt: skip
    }


def test_run_all_uses_only_read_only_sessions_and_allowed_statements(backend_dir: Path) -> None:
    connector = Connector(_answers())
    findings = run("all", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    sections = {f.section for f in findings}
    assert {"session", "settings", "scram-logging", "role", "dependencies", "tls"} <= sections
    assert {"event-triggers", "rls_auto_enable", "ddl-hooks"} <= sections
    # inspections + TLS control + channel-binding check + SCRAM-only check; negatives never connect
    assert len(connector.conns) == 4
    for conn in connector.conns:
        assert conn.events[:4] == [
            ("autocommit", False),
            ("read_only", True),
            ("isolation_level", psycopg.IsolationLevel.REPEATABLE_READ),
            ("execute", Q_SESSION),
        ]
        assert conn.events[-2:] == [("rollback", None), ("close", None)]
        for sql in _executed(conn):
            assert sql in INSPECTION_QUERIES or sql in SAVEPOINT_STATEMENTS, sql
    # Parameters are only role/schema/setting names.
    for params in connector.conns[0].params:
        assert TEST_DB_PASSWORD not in repr(params)
    assert all("HIDDEN-VALUE" not in f.detail for f in findings)


def test_run_settings_does_not_touch_tls_and_tls_does_not_inspect(backend_dir: Path) -> None:
    connector = Connector(_answers())
    run("settings", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.calls) == 1 and "hostaddr" not in connector.calls[0]
    connector = Connector(_answers())
    findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert {f.section for f in findings} == {"tls"}
    assert _executed(connector.conns[0]) == [Q_SESSION]


def test_main_connection_uses_production_tls(backend_dir: Path) -> None:
    connector = Connector(_answers())
    run("roles", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    kwargs = connector.calls[0]
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2"
    assert kwargs["gssencmode"] == "disable"
    assert kwargs["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")
    assert kwargs["user"] == f"postgres.{TEST_REF}"
    assert kwargs["host"] == POOLER_HOST
    assert kwargs.get("require_auth") == "scram-sha-256"  # L-3 Phase 2
    assert "channel_binding" not in kwargs


_GOOD_TLS = {"sslmode": "verify-full", "ssl_min_protocol_version": "TLSv1.2",
             "gssencmode": "disable", "sslrootcert": "ca.crt",
             "require_auth": "scram-sha-256"}  # fmt: skip


@pytest.mark.parametrize(
    ("key", "value"),
    [("sslmode", "require"), ("ssl_min_protocol_version", "TLSv1"), ("gssencmode", "prefer"),
     ("sslrootcert", ""), ("require_auth", None), ("require_auth", "none"),
     ("require_auth", "password"), ("require_auth", "scram-sha-256,md5")],
)  # fmt: skip
def test_weakened_tls_arguments_are_refused(key: str, value: str | None) -> None:
    inspection._checked_tls(dict(_GOOD_TLS))  # the unweakened arguments are accepted
    with pytest.raises(InspectionError, match="Refusing"):
        inspection._checked_tls({**_GOOD_TLS, key: value})


def test_only_negative_probes_may_carry_require_auth_none() -> None:
    negative = {**_GOOD_TLS, "require_auth": "none"}
    assert inspection._checked_tls(negative, require_auth="none") is negative
    with pytest.raises(InspectionError, match="authentication requirement"):
        inspection._checked_tls(dict(_GOOD_TLS), require_auth="none")  # SCRAM where none expected
    with pytest.raises(InspectionError, match="unexpected authentication requirement"):
        inspection._checked_tls({**_GOOD_TLS, "require_auth": "md5"}, require_auth="md5")
    assert REQUIRED_AUTH == "scram-sha-256"


# ---------------------------------------------------------------- TLS probes (DBT-T5 / B2)


def test_tls_probes_pass_when_both_negative_probes_are_refused(backend_dir: Path) -> None:
    connector = Connector()
    try:
        findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    except InspectionError as exc:  # e.g. a negative probe refused by the TLS/auth check
        pytest.fail(f"unexpected InspectionError: {exc}")
    statuses = {f.name: f.status for f in findings}
    assert statuses == {
        "pooler address resolution": "OK",
        "control connection with the Supabase root CA": "OK",
        "channel binding supported (channel_binding=require; V10 / DBT-T6)": "INFO",
        "SCRAM-only authentication supported (require_auth=scram-sha-256)": "INFO",
        "wrong hostname is refused": "OK",
        "wrong CA is refused": "OK",
    }
    control, binding, scram_only, wrong_host, wrong_ca = connector.calls
    assert binding["channel_binding"] == "require" and binding["password"] == TEST_DB_PASSWORD
    assert scram_only["require_auth"] == "scram-sha-256"
    assert control["hostaddr"] == wrong_host["hostaddr"] == wrong_ca["hostaddr"] == IP
    assert control["password"] == TEST_DB_PASSWORD
    assert control.get("require_auth") == binding.get("require_auth") == "scram-sha-256"
    assert "passfile" not in control and "channel_binding" not in control
    for probe in (wrong_host, wrong_ca):
        assert "password" not in probe
        assert probe["require_auth"] == "none"
        assert os.path.isabs(probe["passfile"])
    assert connector.passfile_existed == [False, False]  # nonexistent at connect time
    assert not os.path.lexists(os.path.dirname(wrong_host["passfile"]))  # scratch dir removed
    assert wrong_host["host"] == MISMATCH_HOSTNAME
    assert wrong_ca["sslrootcert"] == str(backend_dir / WRONG_CA_FIXTURE)
    assert wrong_ca["sslrootcert"] != control["sslrootcert"]
    _assert_value_free(" ".join(f.detail for f in findings))


def test_wrong_hostname_that_connects_is_flagged_and_closed_without_sql(backend_dir: Path) -> None:
    connector = Connector(wrong_host_connects=True)
    findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    finding = next(f for f in findings if f.name == "wrong hostname is refused")
    assert finding.status == "ATTENTION" and "SUCCEEDED" in finding.detail
    rogue = connector.conns[-1]
    assert rogue.events == [("close", None)]


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        ("could not translate host name", "inconclusive: failed with 'dns'"),
        ("timeout expired", "inconclusive: failed with 'timeout'"),
        ('could not read root certificate file "system"', "inconclusive: failed with 'other'"),
    ],
)
def test_wrong_ca_probe_with_another_failure_is_inconclusive(
    backend_dir: Path, error: str, detail: str
) -> None:
    connector = Connector(wrong_ca_error=error)
    findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    finding = next(f for f in findings if f.name == "wrong CA is refused")
    assert (finding.status, finding.detail) == ("ATTENTION", detail)


def test_dns_failure_and_empty_resolution(backend_dir: Path) -> None:
    def broken(host: str, port: int) -> list[str]:
        raise OSError("getaddrinfo failed for " + host)

    findings = run("tls", backend_dir=backend_dir, connect=Connector(), resolve=broken)
    assert [(f.status, f.detail) for f in findings] == [("ATTENTION", "DNS lookup failed")]
    findings = run("tls", backend_dir=backend_dir, connect=Connector(), resolve=lambda h, p: ["x"])
    assert [(f.status, f.detail) for f in findings] == [("ATTENTION", "no address found")]


def test_resolve_addresses_prefers_ipv4_and_deduplicates() -> None:
    import socket

    infos = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 5432, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (IP, 5432)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (IP, 5432)),
    ]
    with patch("socket.getaddrinfo", return_value=infos):
        assert inspection.resolve_addresses(POOLER_HOST, 5432) == [IP, "2001:db8::1"]


# ---------------------------------------------------------------- target lock: nexoro-test only


def test_run_uses_the_test_isolation_guard(backend_dir: Path) -> None:
    write_env(
        backend_dir / ".env.test",
        mapping(
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
        ),
    )
    connector = Connector()
    with pytest.raises(TestIsolationError):
        run("all", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    write_env(backend_dir / ".env.test", mapping(ENVIRONMENT="development"))
    with pytest.raises(TestIsolationError):
        run("all", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    (backend_dir / ".env.test").unlink()
    with pytest.raises(TestIsolationError):
        run("all", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert connector.calls == []


@pytest.mark.parametrize(
    "argv",
    [
        ["all", "--env", "dev"],
        ["all", "--env=dev"],
        ["settings", "--env", "DEV"],
        ["roles", "--env", "nexoro-dev"],
        ["tls", "--env", "production"],
        ["all", "--env", "TEST"],
        ["all", "--env", ""],
        ["all"],
        ["all", "--en", "test"],  # abbreviations are disabled
        ["all", "--env", "test", "--env", "dev"],  # the last value wins in argparse: still refused
        ["all", "--env", "test", "--allow-dev"],
        ["bootstrap", "--env", "test"],
        ["--env", "test"],
    ],
)
def test_cli_refuses_any_other_target_before_reading_configuration(argv: list[str]) -> None:
    with (
        patch.object(inspection, "require_test_database", side_effect=AssertionError("read")),
        patch.object(inspection, "run", side_effect=AssertionError("ran")),
        contextlib.redirect_stderr(io.StringIO()),
        pytest.raises(SystemExit) as info,
    ):
        main(argv)
    assert info.value.code == 2


def test_cli_accepts_only_the_test_choice() -> None:
    env_action = next(a for a in inspection._parser()._actions if a.dest == "env")
    assert env_action.choices == ("test",)
    assert env_action.required is True


def test_library_api_has_no_target_parameter() -> None:
    import inspect as pyinspect

    for function in (run, inspection.inspect_tls, inspection.connection_kwargs):
        params = pyinspect.signature(function).parameters
        assert not {"env", "kind", "target", "allow_dev"} & set(params), function


@pytest.mark.parametrize(
    "module", ["app/db/inspection.py", "app/db/inspection_sql.py", "app/db/inspection_checks.py"]
)
def test_inspection_code_has_no_route_to_the_dev_project(module: str) -> None:
    tree = ast.parse((Path(__file__).resolve().parents[1] / module).read_text(encoding="utf-8"))
    forbidden_names = {
        "read_env_file",
        "read_env_value",
        "env_file_path",
        "load_database_settings",
        "database_settings_from_mapping",
        "create_admin_engine",
        "create_app_engine",
        "create_engine",
        "load_context",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.alias):
            name = node.id if isinstance(node, ast.Name) else node.name
            assert name not in forbidden_names, f"{module}: {name}"
        if isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_names, f"{module}: {node.attr}"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert node.value.strip().lower() not in {"dev", ".env", "development"}, module
        if isinstance(node, ast.ImportFrom):
            assert node.module not in {"app.db.bootstrap", "app.db.bootstrap_sql"}, module


# ---------------------------------------------------------------- CLI output and exit codes


def _cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path,
         argv: list[str], connector: Connector) -> tuple[int, str]:  # fmt: skip
    monkeypatch.setattr(inspection, "BACKEND_DIR", backend_dir)
    monkeypatch.setattr(inspection, "resolve_addresses", _resolve)
    with patch("psycopg.connect", connector):
        code = main(argv)
    out = capsys.readouterr()
    return code, out.out + out.err


def test_cli_all_output_is_value_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _cli(monkeypatch, capsys, backend_dir, ["all", "--env", "test"],
                        Connector(_answers()))  # fmt: skip
    assert code == 1  # UNKNOWN items remain (settings not provided by the fake)
    assert "[OK] tls: wrong hostname is refused" in output
    assert "BLOCKED" in output
    assert "Inspection of nexoro-test finished" in output
    _assert_value_free(output)
    assert "HIDDEN-VALUE" not in output


def test_cli_errors_are_value_free_and_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    class Failing(Connector):
        def __call__(self, **kwargs: Any) -> FakeConn:
            raise psycopg.OperationalError(f'"{POOLER_HOST}" ({IP}) postgres.{TEST_REF} refused')

    code, output = _cli(monkeypatch, capsys, backend_dir, ["roles", "--env", "test"], Failing())
    assert code == 2
    assert output.startswith("ERROR: Connection failed")
    _assert_value_free(output)


def test_cli_mid_session_driver_failure_is_value_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    class Breaking(Connector):
        def __call__(self, **kwargs: Any) -> FakeConn:
            conn = FakeConn({Q_EXISTING_SCHEMAS: []})
            original = conn.cursor

            def cursor(row_factory: Any = None) -> FakeCursor:
                if len(conn.events) > 6:
                    conn.closed = True  # connection drops part-way through
                return original(row_factory)

            object.__setattr__(conn, "cursor", cursor)
            self.conns.append(conn)
            return conn

    connector = Breaking()
    code, output = _cli(monkeypatch, capsys, backend_dir, ["roles", "--env", "test"], connector)
    assert code == 2
    assert output.startswith("ERROR: Inspection failed")
    assert connector.conns[0].events[-2:] == [("rollback", None), ("close", None)]
    _assert_value_free(output)


def test_driver_log_levels_are_restored(backend_dir: Path) -> None:
    logger = logging.getLogger("psycopg")
    logger.setLevel(logging.DEBUG)
    try:
        seen: list[int] = []

        class Watching(Connector):
            def __call__(self, **kwargs: Any) -> FakeConn:
                seen.append(logging.getLogger("psycopg").level)
                return super().__call__(**kwargs)

        run("roles", backend_dir=backend_dir, connect=Watching(_answers()), resolve=_resolve)
        assert seen == [logging.WARNING]
        assert logger.level == logging.DEBUG
    finally:
        logger.setLevel(logging.NOTSET)


def test_negative_probe_with_a_password_is_refused_before_connecting(backend_dir: Path) -> None:
    """Second line of defence behind tls_probe: a negative probe never carries a password."""
    real = tls_probe.probe_connect_kwargs

    def leaky(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = real(*args, **kwargs)
        result["password"] = TEST_DB_PASSWORD
        return result

    connector = Connector()
    with (
        patch("app.db.inspection.probe_connect_kwargs", leaky),
        pytest.raises(InspectionError, match="must be password-free") as info,
    ):
        run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    # Only the authenticated connections (control, channel binding, SCRAM-only) were opened.
    assert len(connector.calls) == 3
    assert all(c["host"] != MISMATCH_HOSTNAME for c in connector.calls)
    assert all(not str(c["sslrootcert"]).endswith("unrelated-test-ca.pem") for c in connector.calls)
    _assert_value_free(str(info.value))


# ---------------------------------------------------------------- M1: password-free negative probes


@pytest.mark.parametrize("name", PROBE_FORBIDDEN_ENV)
def test_password_and_auth_environment_is_refused_before_anything(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "Synth-env-value-12345")
    connector = Connector()
    with (
        patch.object(inspection, "require_test_database", side_effect=AssertionError("read")),
        pytest.raises(DatabaseConfigError, match=name) as info,
    ):
        run("all", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert connector.calls == []
    assert "Synth-env-value-12345" not in str(info.value)


@pytest.mark.parametrize("name", PROBE_FORBIDDEN_ENV)
def test_environment_is_rechecked_immediately_before_a_negative_probe(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    kwargs = {"require_auth": "none", "passfile": str(backend_dir / "absent" / "pgpass")}
    monkeypatch.setenv(name, "x")
    connector = Connector()
    with pytest.raises(DatabaseConfigError, match=name):
        inspection._negative_probe(connector, kwargs, "wrong_host")
    assert connector.calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"password": TEST_DB_PASSWORD},
        {"require_auth": None},
        {"require_auth": "scram-sha-256"},
        {"require_auth": "!none"},
        {"passfile": None},
        {"passfile": "relative/pgpass.conf"},
        {"passfile": "EXISTING"},
    ],
)
def test_negative_probe_refuses_anything_not_password_free(
    backend_dir: Path, change: dict[str, Any]
) -> None:
    existing = backend_dir / "pgpass.conf"
    existing.write_text("*:*:*:*:Synth-pgpass-12345\n", encoding="utf-8")
    kwargs: dict[str, Any] = {
        "host": MISMATCH_HOSTNAME,
        "require_auth": "none",
        "passfile": str(backend_dir / "absent" / "pgpass.conf"),
    }
    for key, value in change.items():
        if value is None:
            kwargs.pop(key)
        else:
            kwargs[key] = str(existing) if value == "EXISTING" else value
    connector = Connector()
    with pytest.raises(InspectionError, match="password-free") as info:
        inspection._negative_probe(connector, kwargs, "wrong_host")
    assert connector.calls == []
    _assert_value_free(str(info.value))


def test_negative_probes_are_skipped_when_libpq_lacks_require_auth(backend_dir: Path) -> None:
    connector = Connector()
    with patch.object(inspection, "libpq_supports_require_auth", return_value=False):
        findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.calls) == 2  # control and channel-binding check only
    assert connector.calls[1]["channel_binding"] == "require"
    negative = next(f for f in findings if f.name == "negative probes")
    assert negative.status == "ATTENTION" and "require_auth" in negative.detail


def test_installed_libpq_supports_require_auth() -> None:
    assert tls_probe.libpq_supports_require_auth() is True


# ---------------------------------------------------------------- M2: identity-checked queries


@pytest.mark.parametrize(
    "sql",
    [
        "".join(list(Q_ROLE_ATTRIBUTES)),  # equal text, different object
        "SELECT 1",
        "CREATE TEMP TABLE t (x integer)",
        SAVEPOINT_SQL,
    ],
)
def test_session_query_accepts_only_the_fixed_query_objects(sql: str) -> None:
    conn = FakeConn()
    with read_only_session(lambda **_: conn, {}) as session:
        with pytest.raises(InspectionError, match="fixed inspection queries"):
            session.query(sql)
    assert _executed(conn) == [Q_SESSION]  # nothing but the session check ran


# ---------------------------------------------------------------- L2: BLOCKED final status


def test_cli_final_line_states_scram_logging_is_blocked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _cli(monkeypatch, capsys, backend_dir, ["settings", "--env", "test"],
                        Connector(_answers()))  # fmt: skip
    assert output.rstrip().splitlines()[-1] == SCRAM_STATUS_LINE
    assert "BLOCKED" in SCRAM_STATUS_LINE and "canary" in SCRAM_STATUS_LINE


def test_cli_error_and_environment_refusal_also_end_blocked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    monkeypatch.setenv("PGPASSWORD", "Synth-env-value-12345")
    code, output = _cli(monkeypatch, capsys, backend_dir, ["all", "--env", "test"], Connector())
    assert code == 2
    assert "PGPASSWORD" in output and "Synth-env-value-12345" not in output
    assert output.rstrip().splitlines()[-1] == SCRAM_STATUS_LINE


# ---------------------------------------------------------------- live suite: static guarantees

LIVE_MODULE = Path(__file__).with_name("test_inspection_live.py")
ENGINE_LIVE_MODULE = Path(__file__).with_name("test_engine_live.py")


@pytest.mark.parametrize("module", [LIVE_MODULE, ENGINE_LIVE_MODULE], ids=lambda p: p.name)
def test_live_suite_attempts_no_write_and_uses_no_private_connection(module: Path) -> None:
    tree = ast.parse(module.read_text(encoding="utf-8"))
    import re as _re

    write = _re.compile(
        r"\b(CREATE|INSERT|UPDATE|DELETE|DROP|ALTER|GRANT|REVOKE|TRUNCATE|COPY|EXECUTE)\s", _re.I
    )
    first = tree.body[0]
    docstring_node = first.value if isinstance(first, ast.Expr) else None  # documents the removal
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node is not docstring_node:
                assert not write.search(node.value), node.value[:40]
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("_conn", "cursor", "execute"), node.attr
        if isinstance(node, ast.Name):
            assert node.id not in ("psycopg", "read_only_session"), node.id


def test_live_secret_test_holds_no_secret_in_its_own_frame() -> None:
    """H1: the failing frame pytest introspects must only ever hold integers."""
    tree = ast.parse(LIVE_MODULE.read_text(encoding="utf-8"))
    test = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "test_live_cli_output_contains_no_secrets"
    )
    names = {n.id for n in ast.walk(test) if isinstance(n, ast.Name)}
    assert names <= {"code", "sensitive_count", "_run_cli_and_count_sensitive_values",
                     "DatabaseSettings"}, names  # fmt: skip
    helper = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_run_cli_and_count_sensitive_values"
    )
    assert ast.unparse(helper.returns) == "tuple[int, int]"  # type: ignore[arg-type]
    assert not [n for n in ast.walk(helper) if isinstance(n, ast.Assert)]


# ---------------------------------------------------------------- M-1 / L-3 capability checks

SCRAM_REFUSAL = (
    'authentication method requirement "scram-sha-256" failed: server requested '
    "a cleartext password"
)
BINDING = "channel binding supported (channel_binding=require; V10 / DBT-T6)"
SCRAM_ONLY = "SCRAM-only authentication supported (require_auth=scram-sha-256)"


def _tls_findings(backend_dir: Path, connector: Connector) -> dict[str, Any]:
    findings = run("tls", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    return {f.name: f for f in findings}


def test_capabilities_supported_are_recorded_and_sessions_are_read_only(backend_dir: Path) -> None:
    connector = Connector()
    found = _tls_findings(backend_dir, connector)
    assert (found[BINDING].status, found[BINDING].detail) == (
        "INFO", "yes: connected; read-only transaction confirmed")  # fmt: skip
    assert found[SCRAM_ONLY].status == "INFO" and found[SCRAM_ONLY].detail.startswith("yes")
    for conn in connector.conns[1:3]:  # the two capability connections
        assert _executed(conn) == [Q_SESSION]
        assert conn.events[:3] == [
            ("autocommit", False),
            ("read_only", True),
            ("isolation_level", psycopg.IsolationLevel.REPEATABLE_READ),
        ]
        assert conn.events[-2:] == [("rollback", None), ("close", None)]


def test_channel_binding_not_supported_is_recorded_without_failing(backend_dir: Path) -> None:
    connector = Connector(
        binding_error="channel binding is required, but server did not offer an authentication "
        "method that supports channel binding",
    )
    found = _tls_findings(backend_dir, connector)
    assert found[BINDING].status == "INFO" and found[BINDING].detail.startswith("no:")
    assert found[SCRAM_ONLY].status == "INFO" and found[SCRAM_ONLY].detail.startswith("yes")
    assert found["wrong hostname is refused"].status == "OK"  # the run continues
    _assert_value_free(" ".join(f.detail for f in found.values()))


@pytest.mark.parametrize("command", ["tls", "roles", "all"])
def test_pooler_without_scram_fails_closed_on_the_first_connection(
    backend_dir: Path, command: inspection.Command
) -> None:
    """L-3 Phase 2: SCRAM is enforced, so no authenticated connection survives its absence."""
    connector = Connector(_answers(), scram_error=SCRAM_REFUSAL)
    with pytest.raises(InspectionError, match="Connection failed") as info:
        run(command, backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.calls) == 1  # nothing after the refused first connection
    assert connector.calls[0].get("require_auth") == "scram-sha-256"
    assert connector.conns == []
    _assert_value_free(str(info.value))


@pytest.mark.parametrize(
    ("error", "status", "prefix"),
    [(SCRAM_REFUSAL, "INFO", "no:"),
     ("FATAL: password authentication failed", "ATTENTION", "inconclusive")],
)  # fmt: skip
def test_scram_capability_probe_records_refusal_or_inconclusive(
    error: str, status: str, prefix: str
) -> None:
    def refuse(**kwargs: Any) -> FakeConn:
        raise psycopg.OperationalError(f"{POOLER_HOST} ({IP}): {error}")

    finding = inspection._capability_probe(refuse, {"require_auth": REQUIRED_AUTH}, "require_scram")
    assert (finding.name, finding.status) == (SCRAM_ONLY, status)
    assert finding.detail.startswith(prefix)
    _assert_value_free(finding.detail)


def test_channel_binding_failure_for_other_reasons_is_inconclusive(backend_dir: Path) -> None:
    found = _tls_findings(backend_dir, Connector(binding_error="timeout expired"))
    assert found[BINDING].status == "ATTENTION"
    assert found[BINDING].detail.startswith("inconclusive")


def test_cli_output_is_value_free_when_scram_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    connector = Connector(_answers(), scram_error=SCRAM_REFUSAL)
    code, output = _cli(monkeypatch, capsys, backend_dir, ["all", "--env", "test"], connector)
    assert code == 2
    assert output.startswith("ERROR: Connection failed (authentication)")
    _assert_value_free(output)


@pytest.mark.parametrize("name", PROBE_FORBIDDEN_ENV)
def test_capability_probe_rechecks_the_environment(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "x")
    connector = Connector()
    with pytest.raises(DatabaseConfigError, match=name):
        inspection._capability_probe(connector, {"channel_binding": "require"}, "channel_binding")
    assert connector.calls == []


# ---------------------------------------------------------------- L-6: sensitive output shapes


def test_cli_output_contains_no_sensitive_shapes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _cli(monkeypatch, capsys, backend_dir, ["all", "--env", "test"],
                        Connector(_answers()))  # fmt: skip
    assert count_sensitive_patterns(output) == 0


@pytest.mark.parametrize(
    "leak",
    [
        f"address {IP} reached",
        "address 2001:db8::1 reached",
        "address 2001:db8:0:0:0:0:0:1 reached",
        f"user postgres.{TEST_REF} connected",
        f"user nexoro_app.{TEST_REF} connected",
        f"host {POOLER_HOST}",
        f"url https://{TEST_REF}.supabase.co/x",
    ],
)
def test_sensitive_patterns_detect_each_leak_shape(leak: str) -> None:
    """Positive control: every shape the live leak check relies on is actually detected."""
    assert count_sensitive_patterns(leak) >= 1


def test_sensitive_patterns_ignore_normal_inspection_text() -> None:
    normal = "server_version_num=170011 TLSv1.2+ version 1.6.4 time 12:30:45 nexoro_app USAGE"
    assert count_sensitive_patterns(normal) == 0


# ---------------------------------------------------------------- event triggers (finding M-3)

_SHA = "c" * 64
_DEFINER_PATH = ["search_path=extensions, public, pg_catalog, pg_temp"]
_NO_ATTRS = dict.fromkeys(SECURITY_ATTRIBUTES, False)
_ROLE_ROWS: list[dict[str, Any]] = [
    {"role_name": "postgres", **_NO_ATTRS, "createrole": True, "canlogin": True, "inherit": True},
    {"role_name": "pg_database_owner", **_NO_ATTRS, "inherit": True},
    {"role_name": "supabase_admin", **_NO_ATTRS, "superuser": True, "canlogin": True,
     "inherit": True},
    *({"role_name": r, **_NO_ATTRS, "inherit": True} for r in ("anon", "authenticated",
                                                              "service_role")),
]  # fmt: skip
_OWNER_ROWS = [{"owner_name": "postgres"}]
_TARGETS = ["postgres", "supabase_admin"]


def _capability_rows(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    g = build_graph(_ROLE_ROWS, edges, _OWNER_ROWS)
    return [
        {"from_role": a, "to_role": b, **vars(model_capabilities(g, a, b))}
        for a in sorted(g.attributes)
        for b in sorted(g.attributes)
        if a != b
    ]


def _executor_rows() -> list[dict[str, Any]]:
    return [
        {
            "identity_arguments": "",
            "role_name": r["role_name"],
            "inherited_execute": r["role_name"] in ("postgres", "supabase_admin"),
            "set_to_grantee": r["role_name"] in ("postgres", "supabase_admin"),
        }
        for r in _ROLE_ROWS
    ]


def _hook_answers(**extra: Any) -> dict[str, Any]:
    trigger = {
        "trigger_name": "ensure_rls",
        "event": "ddl_command_end",
        "enabled": "O",
        "trigger_owner": "supabase_admin",
        "tags": None,
        "function_schema": "public",
        "function_name": "rls_auto_enable",
        "function_owner": "postgres",
        "security_definer": True,
        "function_language": "plpgsql",
        "function_config": _DEFINER_PATH,
        "definition_sha256": _SHA,
    }
    function = {
        "schema_name": "public",
        "function_name": "rls_auto_enable",
        "kind": "f",
        "owner": "postgres",
        "security_definer": True,
        "language": "plpgsql",
        "return_type": "event_trigger",
        "identity_arguments": "",
        "function_config": _DEFINER_PATH,
        "definition_bytes": 900,
        "definition_sha256": _SHA,
        "mentions_rls": True,
        "reads_ddl_commands": True,
        "mentions_grant": False,
        "execute_grantees": ["postgres"],
        "execute_grantable": [],
        "acl_is_default": False,
    }
    return {
        Q_EVENT_TRIGGERS: [trigger],
        Q_FUNCTION_DETAILS: [function],
        Q_FUNCTION_DEPENDENCIES: [{"referenced_object": "schema public", "deptype": "n"}],
        Q_FUNCTION_EFFECTIVE_EXECUTE: _executor_rows(),
        Q_ROLE_SNAPSHOT: _ROLE_ROWS,
        Q_MEMBERSHIP_EDGES: [],
        Q_DATABASE_OWNER: _OWNER_ROWS,
        Q_ROLE_CAPABILITIES: _capability_rows([]),
        Q_SCHEMA_CREATE_PRIVILEGES: [
            {"schema_name": "extensions", "owner": "postgres", "create_grantees": ["postgres"]},
            {
                "schema_name": "public",
                "owner": "pg_database_owner",
                "create_grantees": ["pg_database_owner"],
            },
        ],  # fmt: skip
        **extra,
    }


_HOOK_QUERY_ORDER = [
    Q_SESSION,
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_DEPENDENCIES,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_ROLE_SNAPSHOT,
    Q_MEMBERSHIP_EDGES,
    Q_DATABASE_OWNER,
    Q_ROLE_CAPABILITIES,
    Q_SCHEMA_CREATE_PRIVILEGES,
]


def test_event_triggers_command_is_read_only_and_blocked_by_default(backend_dir: Path) -> None:
    connector = Connector(_hook_answers())
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.conns) == 1 and "hostaddr" not in connector.calls[0]
    conn = connector.conns[0]
    assert conn.events[:4] == [
        ("autocommit", False),
        ("read_only", True),
        ("isolation_level", psycopg.IsolationLevel.REPEATABLE_READ),
        ("execute", Q_SESSION),
    ]
    assert conn.events[-2:] == [("rollback", None), ("close", None)]
    executed = [sql for sql in _executed(conn) if sql not in SAVEPOINT_STATEMENTS]
    assert executed == _HOOK_QUERY_ORDER
    sections = {f.section for f in findings}
    assert sections == {
        "session",
        "event-triggers",
        "rls_auto_enable",
        "hook-roles",
        "approval-records",
        "ddl-hooks",
    }
    snapshot = next(f for f in findings if f.section == "hook-roles" and f.name == "role snapshot")
    assert snapshot.status == "OK"
    summary = [f for f in findings if f.section == "ddl-hooks"]
    assert len(summary) == 1 and summary[0].detail.startswith("BLOCKED")
    assert summary[0].status == "ATTENTION"  # public is not owned by postgres
    assert not any(f.status == "OK" and f.name.endswith("approval") for f in findings)


def test_hook_queries_use_bound_parameters(backend_dir: Path) -> None:
    connector = Connector(_hook_answers())
    run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    conn = connector.conns[0]
    params = dict(zip(_executed(conn), conn.params, strict=True))
    assert params[Q_EVENT_TRIGGERS] is None
    assert params[Q_FUNCTION_DETAILS] == ("public", "rls_auto_enable")
    assert params[Q_FUNCTION_DEPENDENCIES] == ("public", "rls_auto_enable")
    assert params[Q_FUNCTION_EFFECTIVE_EXECUTE] == ("public", "rls_auto_enable")
    for sql in (Q_ROLE_SNAPSHOT, Q_MEMBERSHIP_EDGES, Q_DATABASE_OWNER):
        assert params[sql] is None
    # Targets: the trigger owner and the function owner, sorted, both arrays bound.
    assert params[Q_ROLE_CAPABILITIES] is None  # the full matrix: no parameters
    # Only schemas named in SECURITY DEFINER search paths, sorted, without pg_catalog / pg_temp.
    assert params[Q_SCHEMA_CREATE_PRIVILEGES] == (["extensions", "public"],)


def test_schema_privileges_are_not_read_when_no_definer_search_path_names_one(
    backend_dir: Path,
) -> None:
    answers = _hook_answers()
    answers[Q_FUNCTION_DETAILS] = [
        {**answers[Q_FUNCTION_DETAILS][0], "function_config": ["search_path=pg_catalog, pg_temp"]}
    ]
    connector = Connector(answers)
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert Q_SCHEMA_CREATE_PRIVILEGES not in _executed(connector.conns[0])
    search_path = [f for f in findings if f.name.endswith("SECURITY DEFINER search_path")]
    assert search_path and all(f.status == "OK" for f in search_path)


def test_refused_hook_queries_are_unknown_never_ok(backend_dir: Path) -> None:
    refused = psycopg.errors.InsufficientPrivilege("permission denied")
    answers = {
        Q_EVENT_TRIGGERS: refused,
        Q_FUNCTION_DETAILS: refused,
        Q_FUNCTION_DEPENDENCIES: refused,
        Q_FUNCTION_EFFECTIVE_EXECUTE: refused,
        Q_ROLE_SNAPSHOT: refused,
        Q_MEMBERSHIP_EDGES: refused,
        Q_DATABASE_OWNER: refused,
        Q_ROLE_CAPABILITIES: refused,
    }
    connector = Connector(answers)
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    hooks = [
        f for f in findings if f.section in ("event-triggers", "rls_auto_enable", "hook-roles")
    ]
    assert [f.name for f in hooks if f.status == "OK"] == ["server version"]
    assert "UNKNOWN" in {f.status for f in hooks}
    summary = next(f for f in findings if f.section == "ddl-hooks")
    assert summary.status == "UNKNOWN"
    assert Q_SCHEMA_CREATE_PRIVILEGES not in _executed(connector.conns[0])


def test_server_model_disagreement_reaches_the_report_as_unknown(backend_dir: Path) -> None:
    drifted = _capability_rows([{"role_name": "postgres", "member_name": "anon",
                                 "grantor_name": "supabase_admin", "inherit_option": False,
                                 "set_option": True, "admin_option": False}])  # fmt: skip
    connector = Connector(_hook_answers(**{Q_ROLE_CAPABILITIES: drifted}))
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    roles = [f for f in findings if f.section == "hook-roles"]
    assert [(f.name, f.status) for f in roles] == [("role snapshot", "UNKNOWN")]
    owner = [f for f in findings if f.name.endswith("owner authority")]
    assert owner and all(f.status == "UNKNOWN" for f in owner)
    assert next(f for f in findings if f.section == "ddl-hooks").status != "OK"


@pytest.mark.parametrize("version", ["", "garbage", "160004"])
def test_role_queries_are_skipped_for_unreviewed_versions(backend_dir: Path, version: str) -> None:
    connector = Connector(
        {**_hook_answers(), Q_SESSION: [{**SESSION_ROW, "server_version_num": version}]}
    )
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    executed = _executed(connector.conns[0])
    for sql in (Q_FUNCTION_EFFECTIVE_EXECUTE, Q_ROLE_SNAPSHOT, Q_MEMBERSHIP_EDGES,
                Q_DATABASE_OWNER, Q_ROLE_CAPABILITIES):  # fmt: skip
        assert sql not in executed
    for section in ("event-triggers", "rls_auto_enable", "hook-roles"):
        first = next(f for f in findings if f.section == section)
        assert first.status == "UNKNOWN"
    assert next(f for f in findings if f.section == "ddl-hooks").status != "OK"


def test_runner_ignores_policy_approvals_without_a_valid_record(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3: the decision path validates records itself; an unbacked approval never counts."""
    approved = ApprovedFunction(
        schema="public", name="rls_auto_enable", identity_arguments="", kind="f",
        return_type="event_trigger", language="plpgsql", security_definer=True,
        owner=ApprovedRole("postgres", RoleAttributes(**_NO_ATTRS), True, (), (), (), (), (), ()),
        acl_is_default=False, execute_acl=(("postgres", False),), effective_executors=(),
        definition_sha256=_SHA, record=ApprovalRecord("a", "b", "2026-11-11", "x"),
    )  # fmt: skip
    monkeypatch.setattr(ddl_hook_policy, "APPROVED_RLS_AUTO_ENABLE", approved)
    connector = Connector(_hook_answers())
    findings = run("event-triggers", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    records = [f for f in findings if f.section == "approval-records"]
    assert records and {f.status for f in records} == {"UNKNOWN"}
    approval = next(f for f in findings if f.name == "public.rls_auto_enable: approval")
    assert approval.status == "UNKNOWN" and "not yet reviewed" in approval.detail


def test_cli_event_triggers_output_is_value_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    code, output = _cli(monkeypatch, capsys, backend_dir, ["event-triggers", "--env", "test"],
                        Connector(_hook_answers()))  # fmt: skip
    assert code == 1
    assert "[ATTENTION] ddl-hooks: bootstrap DDL hooks - BLOCKED" in output
    assert (
        "[UNKNOWN] event-triggers: Supabase event-trigger semantics" not in output
    )  # the R7 facts record now exists
    assert "assurance limits" in output
    _assert_value_free(output)


# ---------------------------------------------------------------- DBT-T5 negative half alone


def test_tls_negative_runs_only_the_two_password_free_probes(backend_dir: Path) -> None:
    connector = Connector()
    findings = run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert {f.name: f.status for f in findings} == {
        "pooler address resolution": "OK",
        "wrong hostname is refused": "OK",
        "wrong CA is refused": "OK",
    }
    wrong_host, wrong_ca = connector.calls  # exactly two attempts, no authenticated control
    assert connector.conns == []  # both refused: no session ever existed
    for probe in (wrong_host, wrong_ca):
        assert "password" not in probe and probe["require_auth"] == "none"
        assert probe["hostaddr"] == IP and os.path.isabs(probe["passfile"])
        assert probe["sslmode"] == "verify-full" and probe["gssencmode"] == "disable"
        assert probe["ssl_min_protocol_version"] == "TLSv1.2"
    assert connector.passfile_existed == [False, False]
    assert not os.path.lexists(os.path.dirname(wrong_host["passfile"]))  # scratch dir removed
    assert wrong_host["host"] == MISMATCH_HOSTNAME
    assert wrong_host["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")
    assert wrong_ca["sslrootcert"] == str(backend_dir / WRONG_CA_FIXTURE)
    assert wrong_ca["host"] != MISMATCH_HOSTNAME
    _assert_value_free(" ".join(f.detail for f in findings))


def test_tls_negative_never_sends_a_password_or_opens_a_session(backend_dir: Path) -> None:
    connector = Connector(_answers())
    run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert all("password" not in call for call in connector.calls)
    assert all(TEST_DB_PASSWORD not in repr(call) for call in connector.calls)
    assert not any(conn.events for conn in connector.conns)


def test_tls_negative_flags_a_probe_that_connects_and_closes_it_without_sql(
    backend_dir: Path,
) -> None:
    connector = Connector(wrong_host_connects=True)
    findings = run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    finding = next(f for f in findings if f.name == "wrong hostname is refused")
    assert finding.status == "ATTENTION" and "SUCCEEDED" in finding.detail
    assert connector.conns[-1].events == [("close", None)]


def test_tls_negative_inconclusive_failure_is_not_a_pass(backend_dir: Path) -> None:
    connector = Connector(wrong_ca_error="timeout expired")
    findings = run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    finding = next(f for f in findings if f.name == "wrong CA is refused")
    assert (finding.status, finding.detail) == ("ATTENTION", "inconclusive: failed with 'timeout'")


def test_tls_negative_dns_failure_and_empty_resolution_connect_to_nothing(
    backend_dir: Path,
) -> None:
    def broken(host: str, port: int) -> list[str]:
        raise OSError("getaddrinfo failed for " + host)

    for resolver, detail in (
        (broken, "DNS lookup failed"),
        (lambda h, p: ["x"], "no address found"),
    ):
        connector = Connector()
        findings = run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=resolver)
        assert [(f.status, f.detail) for f in findings] == [("ATTENTION", detail)]
        assert connector.calls == []


def test_tls_negative_without_require_auth_support_runs_no_probe(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspection, "libpq_supports_require_auth", lambda: False)
    connector = Connector()
    findings = run("tls-negative", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert connector.calls == []
    assert [f.status for f in findings] == ["OK", "ATTENTION"]


def test_tls_negative_is_a_known_command_for_the_test_target_only() -> None:
    assert "tls-negative" in inspection.COMMANDS
    assert (
        inspection._parser().parse_args(["tls-negative", "--env", "test"]).command == "tls-negative"
    )
    with pytest.raises(SystemExit):
        inspection._parser().parse_args(["tls-negative", "--env", "dev"])


# ---------------------------------------------------------------- DBT-T6 with one login


UNSUPPORTED_BINDING = (
    "channel binding is required, but server did not offer an authentication method that "
    "supports channel binding"
)


def test_tls_capability_needs_one_login_when_channel_binding_is_unsupported(
    backend_dir: Path,
) -> None:
    connector = Connector(binding_error=UNSUPPORTED_BINDING)
    findings = run("tls-capability", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    by_name = {f.name: f for f in findings}
    assert by_name[BINDING].detail.startswith("no:") and by_name[SCRAM_ONLY].detail.startswith(
        "yes"
    )
    assert by_name["pooler address resolution"].status == "OK"
    binding, scram_only = connector.calls  # no control, no negative probes
    assert len(connector.conns) == 1  # the refused binding probe never produced a session
    assert binding["channel_binding"] == "require" and "channel_binding" not in scram_only
    for call in (binding, scram_only):
        assert call["require_auth"] == "scram-sha-256" and call["sslmode"] == "verify-full"
        assert call["password"] == TEST_DB_PASSWORD and call["hostaddr"] == IP
    assert connector.conns[0].events[-2:] == [("rollback", None), ("close", None)]  # no commit
    assert {f.name for f in findings} == {"pooler address resolution", BINDING, SCRAM_ONLY}
    _assert_value_free(" ".join(f.detail for f in findings))


def test_tls_capability_is_still_one_login_when_channel_binding_is_supported(
    backend_dir: Path,
) -> None:
    connector = Connector()  # the pooler would support channel binding
    findings = run("tls-capability", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.calls) == 1 and len(connector.conns) == 1
    assert connector.calls[0]["channel_binding"] == "require"
    assert connector.calls[0]["require_auth"] == "scram-sha-256"
    by_name = {f.name: f for f in findings}
    assert by_name[BINDING].detail.startswith("yes")
    assert by_name[SCRAM_ONLY].status == "INFO" and "same login" in by_name[SCRAM_ONLY].detail


def test_a_capability_connection_without_tls_is_flagged(backend_dir: Path) -> None:
    class NoTls(Connector):
        def __call__(self, **kwargs: Any) -> Any:
            conn = super().__call__(**kwargs)
            conn.pgconn = types.SimpleNamespace(ssl_in_use=False)
            return conn

    findings = run(
        "tls-capability",
        backend_dir=backend_dir,
        connect=NoTls(binding_error=UNSUPPORTED_BINDING),
        resolve=_resolve,
    )
    scram = next(f for f in findings if f.name == SCRAM_ONLY)
    assert (scram.status, scram.detail) == ("ATTENTION", "connected, but not over TLS")


def test_tls_capability_without_require_auth_support_makes_no_scram_attempt(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspection, "libpq_supports_require_auth", lambda: False)
    connector = Connector(binding_error=UNSUPPORTED_BINDING)
    findings = run("tls-capability", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    assert len(connector.calls) == 1 and connector.conns == []
    assert findings[-1].status == "ATTENTION" and "not run" in findings[-1].detail


def test_tls_capability_dns_failure_connects_to_nothing(backend_dir: Path) -> None:
    def broken(host: str, port: int) -> list[str]:
        raise OSError("getaddrinfo failed for " + host)

    connector = Connector()
    findings = run("tls-capability", backend_dir=backend_dir, connect=connector, resolve=broken)
    assert [(f.status, f.detail) for f in findings] == [("ATTENTION", "DNS lookup failed")]
    assert connector.calls == []


def test_tls_capability_is_a_test_only_command(backend_dir: Path) -> None:
    assert "tls-capability" in inspection.COMMANDS
    with pytest.raises(SystemExit):
        inspection._parser().parse_args(["tls-capability", "--env", "dev"])
    connector = Connector(_answers(), binding_error=UNSUPPORTED_BINDING)
    run("tls-capability", backend_dir=backend_dir, connect=connector, resolve=_resolve)
    # no database session of its own: the only SQL is each probe's read-only confirmation
    for conn in connector.conns:
        assert _executed(conn) == [Q_SESSION]
