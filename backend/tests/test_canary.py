# ruff: noqa: F811
# F811: shared fixtures are imported from the bootstrap test module, then used by name.
"""SEC-T8b canary (offline): throwaway role, rolled back, no event-trigger DDL, T9 still enforced.

The hook gate is deliberately NOT stubbed except in the tests that name it, so the default behaviour
under test is the real one: the canary refuses while the gate refuses.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

import app.db.bootstrap as bootstrap
from app.db import canary
from app.db.bootstrap import BootstrapError
from app.db.bootstrap_sql import PRECHECK_CURRENT_USER, PRECHECK_EXISTING_ROLES, Statement
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS
from app.db.scram import scram_sha256_verifier, verifier_search_terms
from tests.synthetic import DEV_REF, TEST_REF
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _no_network,
    _sql_executed,
    backend_dir,
)

ROLE = "nxcanary_0123456789abcdef"
CONTROL = "nxcanary-ctl-0123456789abcdef"


def _verifier() -> SecretStr:
    return scram_sha256_verifier("canary-throwaway-password-not-a-real-secret-0123456789")


def _answers(**overrides: Any) -> dict[str, Any]:
    return {
        PRECHECK_CURRENT_USER: overrides.get("current_user", "postgres"),
        PRECHECK_EXISTING_ROLES: lambda params: overrides.get("existing", []),
    }


ADDRESSES = ["203.0.113.10", "203.0.113.11"]  # two addresses, as the real pooler name resolves


def _resolve(host: str, port: int) -> list[str]:
    return list(ADDRESSES)


def _run(backend_dir: Path, conn: FakeConn) -> canary.CanaryTerms:
    return canary.run(
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(conn)),
        resolve=_resolve,
    )


def _gate(monkeypatch: pytest.MonkeyPatch, refusal: str | None) -> None:
    monkeypatch.setattr(bootstrap, "hook_gate_refusal", lambda conn, env="test": refusal)


# ---------------------------------------------------------------- T9 stays enforced


def test_the_canary_refuses_under_the_real_gate_and_executes_nothing(backend_dir: Path) -> None:
    conn = FakeConn(_answers())
    with pytest.raises(BootstrapError, match="T9"):  # the fake has no driver connection to inspect
        _run(backend_dir, conn)
    assert not any("CREATE ROLE" in sql or "set_config" in sql for sql in _sql_executed(conn))
    assert "rollback" in conn.events and "commit" not in conn.events


def test_a_blocked_hook_gate_blocks_the_canary(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, "Refusing (T9 DDL-hook gate): BLOCKED")
    conn = FakeConn(_answers())
    with pytest.raises(BootstrapError, match="BLOCKED"):
        _run(backend_dir, conn)
    assert not any("CREATE ROLE" in sql for sql in _sql_executed(conn))


# ---------------------------------------------------------------- what it runs


def test_the_statements_are_exact_and_end_in_rollback(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, None)
    conn = FakeConn(_answers())
    terms = _run(backend_dir, conn)
    executed = [sql for sql in _sql_executed(conn)]
    ran = executed[executed.index("SET LOCAL lock_timeout = '5s'") :]
    assert [s.split()[0] for s in ran] == [
        "SET",
        "SET",
        "SET",
        "CREATE",
        "SELECT",
        "SELECT",
        "DO",
        "ROLLBACK",
    ]
    assert ran[-1] == "ROLLBACK"  # the last thing sent: nothing can follow, nothing is committed
    assert ran[3] == (
        f"CREATE ROLE {terms.role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
        "NOBYPASSRLS NOINHERIT"
    )
    assert re.fullmatch(r"nxcanary_[0-9a-f]{16}", terms.role)
    assert re.fullmatch(r"nxcanary-ctl-[0-9a-f]{16}", terms.control)


def test_the_verifier_and_control_travel_only_as_bound_parameters(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, None)
    conn = FakeConn(_answers())
    terms = _run(backend_dir, conn)
    bound = [(sql, params) for sql, params in conn.executed if params and "set_config" in sql]
    assert len(bound) == 2
    control_value, verifier_value = (p[0] for _, p in bound)
    assert control_value == terms.control
    assert verifier_value.startswith("SCRAM-SHA-256$4096:")
    salt, key_prefix = verifier_search_terms(verifier_value)
    assert (terms.salt, terms.key_prefix) == (salt, key_prefix)
    for sql, _ in conn.executed:
        assert verifier_value not in sql and salt not in sql and key_prefix not in sql
    assert verifier_value not in repr(terms)  # fragments only, never the whole verifier


def test_no_event_trigger_ddl_and_no_nexoro_object(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    """No CREATE FUNCTION or other command in the event-trigger firing matrix; no Nexoro name."""
    _gate(monkeypatch, None)
    conn = FakeConn(_answers())
    _run(backend_dir, conn)
    text = "\n".join(_sql_executed(conn))
    assert not re.search(
        r"\b(CREATE|ALTER|DROP)\s+(FUNCTION|TABLE|SCHEMA|POLICY|EXTENSION)\b", text
    )
    assert not re.search(r"\b(GRANT|REVOKE|COMMENT)\b", text)
    for role in ALL_NEXORO_ROLES:
        assert not re.search(rf"\b{role}\b", text), role
    for schema in ALL_NEXORO_SCHEMAS:
        assert not re.search(rf"\b{schema}\.", text), schema
    assert "COMMIT" not in text.upper()


def test_each_run_uses_a_fresh_random_role_and_verifier(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, None)
    first, second = _run(backend_dir, FakeConn(_answers())), _run(backend_dir, FakeConn(_answers()))
    assert first.role != second.role and first.salt != second.salt


# ---------------------------------------------------------------- refusals before any statement


def test_a_non_bootstrap_session_or_an_existing_role_is_refused(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, None)
    for answers in (_answers(current_user="someone"), _answers(existing=["x"])):
        conn = FakeConn(answers)
        with pytest.raises(BootstrapError, match="Refusing"):
            _run(backend_dir, conn)
        assert not any("CREATE ROLE" in sql for sql in _sql_executed(conn))


def test_authorization_is_test_only_and_precedes_any_engine(backend_dir: Path) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("an engine was built")

    for ref in (None, DEV_REF, "wrong"):
        with pytest.raises((BootstrapError, TestIsolationError)):
            canary.run(
                confirm_ref=ref, backend_dir=backend_dir, engine_factory=no_engine, resolve=_resolve
            )
    with pytest.raises(SystemExit):
        canary._parser().parse_args(["--env", "dev", "--confirm-ref", DEV_REF])


def test_staging_is_accepted_and_authorized_as_staging(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], backend_dir: Path
) -> None:
    assert canary._parser().parse_args(["--env", "staging", "--confirm-ref", "x"]).env == "staging"
    seen: list[str] = []

    def authorized(confirm_ref: Any, bdir: Any, env: str = "test") -> Any:
        seen.append(env)
        raise BootstrapError("Refusing: stop here")

    monkeypatch.setattr(canary, "_authorized_settings", authorized)
    assert canary.main(["--env", "staging", "--confirm-ref", "x"]) == 2
    assert seen == ["staging"]  # staging goes through the staging guard, never the test one
    with pytest.raises(BootstrapError):
        canary.run(confirm_ref="x", backend_dir=backend_dir)
    assert seen == ["staging", "test"]  # the default stays test


@pytest.mark.parametrize(
    "role",
    [
        "nexoro_app", "nxcanary_", "nxcanary_0123456789abcde", "nxcanary_0123456789abcdeg",
        "NXCANARY_0123456789ABCDEF", f"{ROLE}; DROP ROLE x", f"{ROLE}x", "", "postgres",
    ],
)  # fmt: skip
def test_the_role_name_is_strictly_validated(role: str) -> None:
    with pytest.raises(DatabaseConfigError):
        canary.render_canary(role, _verifier(), CONTROL)


def test_log_search_terms_are_fragments_of_a_throwaway_verifier_only() -> None:
    verifier = _verifier().get_secret_value()
    salt, key_prefix = verifier_search_terms(verifier)
    assert salt in verifier and key_prefix in verifier
    assert len(key_prefix) == 20 and verifier not in (salt, key_prefix)
    with pytest.raises(ValueError):
        verifier_search_terms("SCRAM-SHA-256$4096:short$x:y")


def test_the_cli_prints_fragments_and_the_controls(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terms = canary.CanaryTerms(role=ROLE, control=CONTROL, salt="SALT", key_prefix="KEYPREFIX")
    monkeypatch.setattr(canary, "run", lambda **kwargs: terms)
    assert canary.main(["--env", "test", "--confirm-ref", TEST_REF]) == 0
    out = capsys.readouterr().out
    assert ROLE in out and CONTROL in out and "SALT" in out and "SCRAM-SHA-256$" in out
    assert "rolled back" in out

    def refuse(**kwargs: Any) -> Any:
        raise BootstrapError("Refusing (T9 DDL-hook gate): BLOCKED")

    monkeypatch.setattr(canary, "run", refuse)
    assert canary.main(["--env", "test", "--confirm-ref", TEST_REF]) == 2
    assert capsys.readouterr().out.startswith("ERROR: Refusing (T9")


def test_the_nested_control_is_the_same_kind_of_statement_as_the_password_one() -> None:
    """A control that cannot show a channel would record the verifier is worth nothing."""
    statements = canary.render_canary(ROLE, _verifier(), CONTROL)
    do = next(s.sql for s in statements if s.sql.startswith("DO "))
    nested_control = do.index(f"current_setting('{canary.CONTROL_GUC}')")
    nested_password = do.index(f"current_setting('{canary.VERIFIER_GUC}')")
    assert do.count("EXECUTE 'ALTER ROLE '") == 2 and nested_control < nested_password
    assert do.count(" PASSWORD ") == 2  # both nested statements have the same shape
    assert " SET " not in do  # ALTER ROLE ... SET <custom setting> is refused for postgres (42501)
    assert CONTROL not in do and _verifier().get_secret_value() not in do  # values only via GUCs
    assert "'-nested'" in do
    assert any("idle_in_transaction_session_timeout" in s.sql for s in statements[:4])
    terms = canary.CanaryTerms(role=ROLE, control=CONTROL, salt="s", key_prefix="k")
    assert terms.nested_control == CONTROL + "-nested" and CONTROL in terms.nested_control


# ---------------------------------------------------------------- exactly one login


def test_the_connection_is_pinned_to_one_address_and_uses_no_pool(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path
) -> None:
    _gate(monkeypatch, None)
    engine = FakeEngine(FakeConn(_answers()))
    canary.run(
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(engine),
        resolve=_resolve,
    )
    assert engine.factory_kwargs == {"for_migrations": True, "hostaddr": ADDRESSES[0]}


def test_an_unresolvable_pooler_refuses_before_any_engine(backend_dir: Path) -> None:
    def no_engine(*_: Any, **__: Any) -> Any:
        raise AssertionError("an engine was built")

    def no_dns(host: str, port: int) -> list[str]:
        raise OSError("dns")

    for resolver in (no_dns, lambda h, p: [], lambda h, p: ["not-an-ip"]):
        with pytest.raises(DatabaseConfigError, match="resolved"):
            canary.run(
                confirm_ref=TEST_REF,
                backend_dir=backend_dir,
                engine_factory=no_engine,
                resolve=resolver,
            )


def test_a_failed_connect_is_not_retried(backend_dir: Path) -> None:
    attempts: list[int] = []

    class Failing(FakeEngine):
        def connect(self) -> Any:
            attempts.append(1)
            return super().connect()

    engine = Failing(FakeConn(_answers()), fail_connect=True)
    with pytest.raises(BootstrapError):
        canary.run(
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(engine),
            resolve=_resolve,
        )
    assert attempts == [1] and engine.disposed


def test_no_retry_loop_exists_in_the_canary_or_the_transaction_runner() -> None:
    import inspect

    text = inspect.getsource(canary) + inspect.getsource(bootstrap._run_in_transaction)
    for word in ("retry", "retries", "while ", "for attempt", "range(", "sleep", "tenacity"):
        assert word not in text, word


# ---------------------------------------------------------------- a failure names itself


def test_each_nested_statement_names_its_step_and_reports_only_a_sqlstate() -> None:
    do = next(
        s.sql for s in canary.render_canary(ROLE, _verifier(), CONTROL) if s.sql.startswith("DO ")
    )
    assert do.count("EXCEPTION WHEN OTHERS OR query_canceled THEN") == 2
    assert "DETAIL = 'step=control sqlstate=' || SQLSTATE" in do
    assert "DETAIL = 'step=password sqlstate=' || SQLSTATE" in do
    assert "SQLERRM" not in do and "MESSAGE" not in do.upper().replace("MESSAGE_", "")


def _failing(detail: str | None) -> Any:
    from sqlalchemy.exc import OperationalError

    class Diag:
        message_detail = detail

    class OrigError(Exception):
        sqlstate = "P0001"
        diag = Diag()

    return OperationalError("x", None, OrigError())


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("step=password sqlstate=42501", "step=password sqlstate=42501"),
        ("sqlstate=22023", "sqlstate=22023"),
        ("step=control sqlstate=XX000", "step=control sqlstate=XX000"),
        (None, None),
        ("password authentication failed for user x", None),
        ("step=password sqlstate=42501 SCRAM-SHA-256$4096:abc", None),
        ("sqlstate=42501\nSECRET", None),
    ],
)
def test_only_a_short_code_is_ever_taken_from_the_nested_detail(
    detail: str | None, expected: str | None
) -> None:
    assert bootstrap._inner_failure(_failing(detail)) == expected


def test_the_error_the_operator_sees_carries_the_nested_step() -> None:
    conn = FakeConn(_answers())

    def boom(sql: str, *args: Any, **kwargs: Any) -> Any:
        raise _failing("step=password sqlstate=42501")

    conn.exec_driver_sql = boom  # type: ignore[method-assign]
    with pytest.raises(BootstrapError) as caught:
        bootstrap.execute_statements(
            conn,  # type: ignore[arg-type]
            [Statement("set the throwaway role's password inside the server", "DO 1")],
        )
    assert "nested step=password sqlstate=42501" in str(caught.value)
    assert "SCRAM" not in str(caught.value)
