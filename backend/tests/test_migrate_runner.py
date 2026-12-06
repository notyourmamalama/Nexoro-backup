# ruff: noqa: F811, S608, E501
# F811: pytest fixtures imported from test_bootstrap_tool; S608/E501: fixed SQL text in assertions.
"""The TEST-only DS-1 migration runner (offline): targeting, confirmation, one transaction, rollback.

A fake engine records every statement; ``psycopg.connect`` is patched to fail if ever reached, and
the synthetic env files live in a temporary directory. Nothing here connects or reads a real file.
"""

import io
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config

import app.db.migrate as migrate
from alembic import command
from app.core.env_files import BACKEND_DIR
from app.db.bootstrap import BootstrapError
from app.db.bootstrap_sql import (
    NEXORO_ROLE_NAMES,
    PRECHECK_CURRENT_USER,
    PRECHECK_EXISTING_ROLES,
    PRECHECK_EXISTING_SCHEMAS,
    PRECHECK_FUNCTIONS_IN_SCHEMAS,
    PRECHECK_OBJECTS_IN_SCHEMAS,
    pin_search_path,
)
from app.db.errors import TestIsolationError
from app.db.migrate import (
    BASE,
    HEAD,
    PRECHECK_VERSION_TABLE,
    PRECHECK_VERSIONS,
    apply,
    apply_statements,
    main,
    render,
    rollback,
    rollback_statements,
    stamp_statements,
)
from app.db.names import ALL_NEXORO_SCHEMAS
from app.db.principal_sql import REVISION, downgrade_statements, upgrade_statements
from tests.synthetic import DEV_REF, TEST_REF, mapping, write_env
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _hook_gate_passes,
    _no_network,
    _sql_executed,
    backend_dir,
)

pytestmark = [pytest.mark.registry, pytest.mark.usefixtures("restore_logging")]


def apply_answers(**overrides: Any) -> dict[str, Any]:
    return {
        PRECHECK_CURRENT_USER: overrides.get("current_user", "postgres"),
        PRECHECK_EXISTING_ROLES: overrides.get("roles", list(NEXORO_ROLE_NAMES)),
        PRECHECK_EXISTING_SCHEMAS: overrides.get("schemas", list(ALL_NEXORO_SCHEMAS)),
        PRECHECK_OBJECTS_IN_SCHEMAS: overrides.get("objects", 0),
        PRECHECK_FUNCTIONS_IN_SCHEMAS: overrides.get("functions", 0),
    }


def rollback_answers(**overrides: Any) -> dict[str, Any]:
    # A recorded revision means the schemas hold its objects: not empty, unless a test says so.
    state = {"objects": 7, "functions": 4, **overrides}
    return {
        **apply_answers(**state),
        PRECHECK_VERSION_TABLE: overrides.get("table_exists", True),
        PRECHECK_VERSIONS: overrides.get("versions", [REVISION]),
    }


def run_apply(backend_dir: Path, conn: FakeConn, **kwargs: Any) -> tuple[int, FakeEngine]:
    engine = FakeEngine(conn)
    count = apply(
        confirm_ref=kwargs.pop("confirm_ref", TEST_REF),
        backend_dir=backend_dir,
        engine_factory=_factory(engine),
    )
    return count, engine


# ------------------------------------------------------------------- render (dry run)


def test_render_is_the_reviewed_migration_plus_the_version_record_and_reads_nothing() -> None:
    lines = render(
        to_revision=REVISION
    )  # no argument: no env file, no connection (psycopg.connect is patched to fail)
    pin = [s.redacted() for s in pin_search_path()]
    assert lines[: len(pin)] == pin  # M2: the pin comes first, then the reviewed migration
    lines = lines[len(pin) :]
    reviewed = [s.redacted() for s in upgrade_statements()]
    assert lines[: len(reviewed)] == reviewed
    assert lines[len(reviewed) :] == [s.redacted() for s in stamp_statements(to_revision=REVISION)]
    assert any("CREATE POLICY" in line for line in lines)
    assert any(f"VALUES ('{REVISION}')" in line for line in lines)


def test_the_runner_runs_exactly_the_statements_of_the_revision_file() -> None:
    source = (BACKEND_DIR / "alembic" / "versions" / "ds1_0001_principal_lookup.py").read_text(
        encoding="utf-8"
    )
    assert "upgrade_statements()" in source and "downgrade_statements()" in source
    skip = len(pin_search_path())  # the M2 pin precedes the revision's own statements
    assert [s.sql for s in apply_statements(to_revision=REVISION)][skip:][
        : len(upgrade_statements())
    ] == [s.sql for s in upgrade_statements()]
    assert [s.sql for s in rollback_statements(REVISION)][skip:][: len(downgrade_statements())] == [
        s.sql for s in downgrade_statements()
    ]


def test_the_version_record_matches_what_alembic_writes_and_uses_the_owner_role() -> None:
    sql = [s.sql for s in stamp_statements(to_revision=REVISION)]
    assert sql[0] == "SET LOCAL ROLE nexoro_owner" and sql[-1] == "RESET ROLE"
    assert (
        "CREATE TABLE nexoro_migrations.alembic_version (version_num VARCHAR(32) NOT NULL" in sql[1]
    )
    assert "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)" in sql[1]
    assert (
        sql[2]
        == f"INSERT INTO nexoro_migrations.alembic_version (version_num) VALUES ('{REVISION}')"
    )
    assert [s.sql for s in rollback_statements(REVISION)][
        -2
    ] == "DROP TABLE nexoro_migrations.alembic_version"


def test_offline_alembic_rendering_still_works(capsys: pytest.CaptureFixture[str]) -> None:
    config = Config(str(BACKEND_DIR / "alembic.ini"), stdout=io.StringIO())
    command.upgrade(config, "head", sql=True)
    rendered = capsys.readouterr().out
    assert all(s.sql in rendered for s in upgrade_statements())
    env = (BACKEND_DIR / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "ONLINE_MIGRATIONS_ENABLED = False" in env  # online Alembic is still disabled


# ------------------------------------------------------------------- targeting


@pytest.mark.parametrize(
    "env", ["dev", "development", "prod", "production", "Staging", "stage", "", "TEST"]
)
@pytest.mark.parametrize("command_name", ["render", "apply", "rollback"])
def test_only_test_and_staging_can_be_named_on_the_command_line(
    env: str, command_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [command_name, "--env", env]
    if command_name != "render":
        argv += ["--confirm-ref", DEV_REF]
    with pytest.raises(SystemExit) as exited:
        main(argv)
    assert exited.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_there_is_no_allow_dev_or_other_override_flag(capsys: pytest.CaptureFixture[str]) -> None:
    for flag in ("--allow-dev", "--env-dir", "--url"):
        with pytest.raises(SystemExit):
            main(["apply", "--env", "test", "--confirm-ref", TEST_REF, flag])


def test_a_valid_test_configuration_is_accepted_and_applied(backend_dir: Path) -> None:
    conn = FakeConn(apply_answers())
    count, engine = run_apply(backend_dir, conn)
    assert count == len(apply_statements())
    assert conn.events == ["begin", "commit"]
    assert engine.factory_kwargs == {"for_migrations": True}
    assert engine.disposed


def test_a_test_file_that_is_not_the_test_environment_is_refused_before_any_engine(
    backend_dir: Path,
) -> None:
    for environment in ("production", "development", "staging"):
        write_env(
            backend_dir / ".env.test",
            mapping(ENVIRONMENT=environment, NEXORO_APP_CONNECTION_LIMIT="7"),
        )
        with pytest.raises((TestIsolationError, BootstrapError)):
            apply(confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_never_built)


def test_a_missing_test_file_is_refused_and_never_falls_back_to_the_dev_file(
    backend_dir: Path,
) -> None:
    (backend_dir / ".env.test").unlink()
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the exact type is the guard's business
        apply(confirm_ref=DEV_REF, backend_dir=backend_dir, engine_factory=_never_built)
    # The dev file still exists and the confirmation matches it, yet nothing proceeds.
    assert (backend_dir / ".env").exists()
    assert type(raised.value).__name__ in {"TestIsolationError", "EnvFileMissingError"}


def test_an_absent_dev_file_is_refused_so_the_collision_check_cannot_be_skipped(
    backend_dir: Path,
) -> None:
    """Regression (hardening): the Part C guard skips the dev-versus-test comparison when
    ``backend/.env`` does not exist. The runner must refuse instead, before reading the test file,
    for both mutating commands, with a message that carries no configuration value."""
    (backend_dir / ".env").unlink()
    assert (backend_dir / ".env.test").is_file()  # the test file alone is not enough
    for run in (apply, rollback):
        with pytest.raises(TestIsolationError, match=r"backend/\.env is missing") as raised:
            run(confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_never_built)
        assert TEST_REF not in str(raised.value) and DEV_REF not in str(raised.value)
    # The dry run needs no env file at all and is unaffected.
    assert render()


def test_a_test_ref_equal_to_the_dev_ref_is_refused(backend_dir: Path) -> None:
    write_env(backend_dir / ".env", mapping(ENVIRONMENT="development"))  # same ref as test
    with pytest.raises(TestIsolationError):
        apply(confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_never_built)


def _never_built(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("an engine was built for a target that should have been refused")


@pytest.mark.parametrize(
    "ref", [None, "", DEV_REF, TEST_REF.upper(), TEST_REF + " ", " " + TEST_REF]
)
def test_a_missing_or_wrong_project_reference_is_refused_before_any_engine(
    backend_dir: Path, ref: str | None
) -> None:
    with pytest.raises(BootstrapError, match="confirm-ref"):
        apply(confirm_ref=ref, backend_dir=backend_dir, engine_factory=_never_built)
    with pytest.raises(BootstrapError, match="confirm-ref"):
        rollback(confirm_ref=ref, backend_dir=backend_dir, engine_factory=_never_built)


def test_the_confirm_ref_argument_is_required_on_the_command_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("apply", "rollback"):
        with pytest.raises(SystemExit):
            main([name, "--env", "test"])


# ------------------------------------------------------------------- pre-checks


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"current_user": "someone_else"}, "must run as postgres"),
        (
            {"roles": [r for r in NEXORO_ROLE_NAMES if r != "nexoro_auth_definer"]},
            "amended bootstrap",
        ),
        ({"schemas": [s for s in ALL_NEXORO_SCHEMAS if s != "nexoro_auth"]}, "amended bootstrap"),
        ({"objects": 3}, "not empty"),
        ({"functions": 1}, "not empty"),
    ],
)
def test_apply_prechecks_refuse_before_any_change(
    backend_dir: Path, overrides: dict[str, Any], message: str
) -> None:
    conn = FakeConn(apply_answers(**overrides))
    with pytest.raises(BootstrapError, match=message):
        run_apply(backend_dir, conn)
    assert conn.events == ["begin", "rollback"]
    assert not any(
        sql.startswith(("CREATE", "GRANT", "SET LOCAL ROLE")) for sql in _sql_executed(conn)
    )


# ------------------------------------------------------------------- failure and rollback


def test_a_failure_mid_migration_rolls_back_everything_with_a_value_free_error(
    backend_dir: Path,
) -> None:
    conn = FakeConn(apply_answers(), fail_on="CREATE POLICY ds1_principal_reads_member_tenants")
    with pytest.raises(BootstrapError) as raised:
        run_apply(backend_dir, conn)
    assert conn.events == ["begin", "rollback"]  # never committed
    assert "commit" not in conn.events
    message = str(raised.value)
    assert "Step" in message and "rolled back" in message and "sqlstate=42501" in message
    assert raised.value.__context__ is None  # the driver error (it holds values) is unreachable
    ran = _sql_executed(conn)
    assert any(s.startswith("CREATE TABLE nexoro.users") for s in ran)  # it got that far
    assert not any("alembic_version" in s for s in ran)  # the version record is never half-written


def test_the_version_record_is_written_last_inside_the_same_transaction(backend_dir: Path) -> None:
    conn = FakeConn(apply_answers())
    run_apply(backend_dir, conn)
    ran = _sql_executed(conn)
    first_stamp = next(i for i, s in enumerate(ran) if "alembic_version" in s)
    last_upgrade = max(
        i for i, s in enumerate(ran) if s.startswith("GRANT EXECUTE ON FUNCTION nexoro_auth")
    )
    assert last_upgrade < first_stamp
    assert conn.events == ["begin", "commit"]


def test_a_commit_failure_is_reported_without_claiming_success(backend_dir: Path) -> None:
    conn = FakeConn(apply_answers(), fail_commit=True)
    with pytest.raises(BootstrapError, match="nothing was committed unless"):
        run_apply(backend_dir, conn)
    assert "commit-failed" in conn.events


def test_rollback_runs_the_reviewed_downgrade_then_removes_the_version_table(
    backend_dir: Path,
) -> None:
    conn = FakeConn(rollback_answers())
    engine = FakeEngine(conn)
    count = rollback(
        confirm_ref=TEST_REF,
        from_revision=REVISION,
        backend_dir=backend_dir,
        engine_factory=_factory(engine),
    )
    assert count == len(rollback_statements(REVISION))
    assert conn.events == ["begin", "commit"] and engine.disposed
    ran = _sql_executed(conn)
    assert ran.index("DROP TABLE nexoro_migrations.alembic_version") > ran.index(
        "DROP FUNCTION nexoro_sec.verified_principal()"
    )


def test_rollback_prechecks_touch_the_migration_schema_only_as_its_owner(backend_dir: Path) -> None:
    """Regression (review): ``postgres`` has no USAGE on ``nexoro_migrations``, and PostgreSQL checks
    it even for ``to_regclass``. Both the existence check and the version read must therefore run
    after ``SET LOCAL ROLE nexoro_owner`` and before ``RESET ROLE``."""
    for table_exists in (True, False):
        conn = FakeConn(rollback_answers(table_exists=table_exists))
        try:
            rollback(
                confirm_ref=TEST_REF,
                from_revision=REVISION,
                backend_dir=backend_dir,
                engine_factory=_factory(FakeEngine(conn)),
            )
        except BootstrapError:
            assert not table_exists
        ran = _sql_executed(conn)
        switch = ran.index("SET LOCAL ROLE nexoro_owner")
        exists = ran.index(PRECHECK_VERSION_TABLE)
        assert switch < exists
        if table_exists:
            assert exists < ran.index(PRECHECK_VERSIONS) < ran.index("RESET ROLE")
        # nothing names the migration schema before the switch
        assert not any("nexoro_migrations" in sql for sql in ran[:switch])


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"table_exists": False}, "not recorded as applied"),
        ({"versions": []}, "recorded revision"),
        ({"versions": ["something_else"]}, "recorded revision"),
        ({"versions": [REVISION, "later"]}, "recorded revision"),
        ({"roles": []}, "amended bootstrap"),
    ],
)
def test_rollback_prechecks_refuse_and_change_nothing(
    backend_dir: Path, overrides: dict[str, Any], message: str
) -> None:
    conn = FakeConn(rollback_answers(**overrides))
    with pytest.raises(BootstrapError, match=message):
        rollback(
            confirm_ref=TEST_REF,
            from_revision=REVISION,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    assert conn.events == ["begin", "rollback"]
    assert not any(s.startswith(("DROP", "REVOKE")) for s in _sql_executed(conn))


def test_a_failing_rollback_is_not_partial(backend_dir: Path) -> None:
    conn = FakeConn(rollback_answers(), fail_on="DROP TABLE nexoro.users")
    with pytest.raises(BootstrapError, match="rolled back"):
        rollback(
            confirm_ref=TEST_REF,
            from_revision=REVISION,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(conn)),
        )
    assert conn.events == ["begin", "rollback"]


# ------------------------------------------------------------------- command line


def test_main_reports_success_and_refusals_with_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(migrate, "apply", lambda **kw: 42)
    assert main(["apply", "--env", "test", "--confirm-ref", TEST_REF]) == 0
    assert "applied to nexoro-test: 42 statements" in capsys.readouterr().out

    def refuse(**kw: Any) -> int:
        raise BootstrapError("Refusing: example")

    monkeypatch.setattr(migrate, "rollback", refuse)
    assert main(["rollback", "--env", "test", "--confirm-ref", TEST_REF]) == 2
    assert "ERROR: Refusing: example" in capsys.readouterr().out


def test_main_render_prints_the_plan_without_any_env_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["render", "--env", "test"]) == 0
    out = capsys.readouterr().out
    assert "CREATE FUNCTION nexoro_auth.get_active_user" in out and "PASSWORD" not in out.upper()


@pytest.mark.parametrize("call", [migrate.apply, migrate.rollback])
def test_the_real_engine_is_pinned_to_one_resolved_address(
    monkeypatch: pytest.MonkeyPatch, backend_dir: Path, call: Any
) -> None:
    seen: list[dict[str, Any]] = []

    def make(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise RuntimeError("stop: the engine was requested")

    monkeypatch.setattr(migrate, "create_admin_engine", make)
    with pytest.raises(RuntimeError, match="stop"):
        call(
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            resolve=lambda h, p: ["203.0.113.10", "203.0.113.11"],
        )
    assert seen == [{"for_migrations": True, "hostaddr": "203.0.113.10"}]


# ---------------------------------------------------------------- M2: the search_path pin (apply, rollback)

PIN = "SET LOCAL search_path = pg_catalog, pg_temp"
SELECTIONS = {
    "apply from base": lambda: apply_statements(),
    "apply from ds1": lambda: apply_statements(REVISION, HEAD),
    "apply one revision": lambda: apply_statements(to_revision=REVISION),
    "rollback one step": lambda: rollback_statements(),
    "rollback everything": lambda: rollback_statements(HEAD, BASE),
}


@pytest.mark.parametrize("name", list(SELECTIONS))
def test_every_apply_and_rollback_plan_pins_the_search_path_first_and_only_once(name: str) -> None:
    sql = [s.sql for s in SELECTIONS[name]()]
    assert sql[0] == PIN  # before the first statement of any revision
    assert sql.count(PIN) == 1
    assert [s for s in sql if s.startswith("SET ") and "search_path" in s] == [
        PIN
    ]  # SET LOCAL only
    assert len(sql) > 1  # the plan is not just the pin


def test_the_runners_execute_exactly_their_plan_starting_with_the_pin(backend_dir: Path) -> None:
    apply_conn = FakeConn(apply_answers())
    apply(
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(apply_conn)),
    )
    rollback_conn = FakeConn(rollback_answers())
    rollback(
        confirm_ref=TEST_REF,
        from_revision=REVISION,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(rollback_conn)),
    )
    for conn, plan in (
        (apply_conn, apply_statements()),
        (rollback_conn, rollback_statements(REVISION)),
    ):
        ran = _sql_executed(conn)
        # the pre-checks and the T9 gate come first; from the pin on, the runner runs the whole plan
        assert ran[ran.index(PIN) :] == [s.sql for s in plan]
        assert not any(s.startswith(("CREATE", "DROP", "ALTER")) for s in ran[: ran.index(PIN)])
