# ruff: noqa: F811, E501
"""The staging migration/bootstrap guard, offline. Synthetic env files in a temporary directory, a fake engine, and
``psycopg.connect`` patched to fail: nothing connects to any database, and no file outside the temp folder is read."""

import hashlib
from pathlib import Path
from typing import Any

import pytest

import app.db.guard as guard
from app.core.env_files import _FILE_NAMES
from app.db import bootstrap
from app.db import migrate as migrate_module
from app.db.bootstrap import BootstrapError, authorize
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.guard import (
    refuse_staging_collision,
    require_staging_database,
    require_test_database,
)
from app.db.migrate import HEAD, apply, apply_statements, main, rollback
from app.db.settings import database_settings_from_mapping
from tests.synthetic import DEV_REF, TEST_REF, admin_url, mapping, write_env
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _hook_gate_passes,
    _no_network,
    backend_dir,
)
from tests.test_migrate_runner import apply_answers

FAKE_PASSWORD = "Zx9%2DQw8"  # synthetic; kept out of URL literals so the secret scan stays strict
STAGING_REF = "stagingrefcccccccccc"
PROD_REF = "prodrefdddddddddddddd"


def staging_values(**overrides: str) -> dict[str, str]:
    return mapping(
        **{
            "ENVIRONMENT": "staging",
            "SUPABASE_PROJECT_REF": STAGING_REF,
            "SUPABASE_URL": f"https://{STAGING_REF}.supabase.co",
            "DATABASE_ADMIN_URL": admin_url(ref=STAGING_REF),
            "NEXORO_APP_CONNECTION_LIMIT": "7",
            **overrides,
        }
    )


@pytest.fixture
def staged(backend_dir: Path) -> Path:
    """The synthetic backend dir (dev and test files) plus a valid dedicated staging file."""
    write_env(backend_dir / ".env.staging", staging_values())
    return backend_dir


def never_built(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("an engine was built for a target that should have been refused")


def digests(folder: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.iterdir())
        if p.is_file()
    }


# ---------------------------------------------------------------- a valid staging configuration


def test_a_valid_staging_configuration_migrates_only_the_staging_project(staged: Path) -> None:
    seen: list[Any] = []
    engine = FakeEngine(FakeConn(apply_answers()))

    def factory(settings: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(settings)
        return _factory(engine)(settings, *args, **kwargs)

    before = digests(staged)
    count = apply(
        confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=factory
    )
    assert count == len(apply_statements()) and engine.conn.events == ["begin", "commit"]
    assert [s.supabase_project_ref for s in seen] == [STAGING_REF] and seen[
        0
    ].environment == "staging"
    assert digests(staged) == before  # the test, dev and staging files were only read


def test_staging_rollback_is_guarded_the_same_way(staged: Path) -> None:
    with pytest.raises(BootstrapError, match="confirm-ref"):
        rollback(
            confirm_ref=TEST_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )
    (staged / ".env.staging").unlink()
    with pytest.raises(StagingIsolationError, match="missing"):
        rollback(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )


def test_the_default_is_still_test_and_it_ignores_the_staging_file(staged: Path) -> None:
    engine = FakeEngine(FakeConn(apply_answers()))
    apply(
        confirm_ref=TEST_REF, backend_dir=staged, engine_factory=_factory(engine)
    )  # no env argument
    assert engine.factory_args[0].supabase_project_ref == TEST_REF
    with pytest.raises(BootstrapError, match="confirm-ref"):
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, engine_factory=never_built
        )  # not the test ref


# ---------------------------------------------------------------- explicit selection only


@pytest.mark.parametrize(
    "env", ["Staging", "STAGING", "stage", "prod", "production", "development", "dev", ""]
)
def test_invalid_environment_names_are_refused_by_the_command_line(
    env: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for command in ("render", "apply", "rollback"):
        argv = [command, "--env", env] + (
            [] if command == "render" else ["--confirm-ref", STAGING_REF]
        )
        with pytest.raises(SystemExit) as exited:
            main(argv)
        assert exited.value.code == 2 and "invalid choice" in capsys.readouterr().err


def test_the_environment_must_be_named_and_nothing_else_selects_a_target(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["apply", "--confirm-ref", STAGING_REF])  # no --env: nothing is inferred
    for flag in ("--url", "--database-url", "--allow-dev", "--allow-staging"):
        with pytest.raises(SystemExit):
            main(["apply", "--env", "staging", "--confirm-ref", STAGING_REF, flag])


def test_the_staging_command_without_a_staging_file_refuses_and_never_reads_the_test_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(migrate_module, "BACKEND_DIR", tmp_path)  # a folder with no staging file
    assert main(["apply", "--env", "staging", "--confirm-ref", TEST_REF]) == 2
    out = capsys.readouterr().out
    assert "ERROR" in out and ".env.staging" in out and "missing" in out and TEST_REF not in out


def test_the_staging_file_is_never_a_production_file_and_production_is_not_selectable() -> None:
    assert set(_FILE_NAMES) == {"dev", "test", "staging"}
    assert ".env.production" not in _FILE_NAMES.values()


# ---------------------------------------------------------------- missing or ambiguous configuration


def test_a_missing_staging_file_is_refused_and_never_falls_back_to_the_test_file(
    backend_dir: Path,
) -> None:
    assert (backend_dir / ".env.test").exists() and (backend_dir / ".env").exists()
    with pytest.raises(StagingIsolationError, match=r"\.env\.staging is missing"):
        apply(
            confirm_ref=TEST_REF, backend_dir=backend_dir, env="staging", engine_factory=never_built
        )
    with pytest.raises(StagingIsolationError):
        require_staging_database(backend_dir)


@pytest.mark.parametrize("missing", ["DATABASE_ADMIN_URL", "SUPABASE_PROJECT_REF", "ENVIRONMENT"])
def test_missing_credentials_or_identity_are_refused_before_any_engine(
    staged: Path, missing: str
) -> None:
    values = staging_values()
    del values[missing]
    write_env(staged / ".env.staging", values)
    with pytest.raises(StagingIsolationError) as refused:
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )
    assert STAGING_REF not in str(refused.value) and "password" not in str(
        refused.value
    ).lower().replace("percent", "")


def test_a_database_name_bound_twice_is_ambiguous_and_refused(staged: Path) -> None:
    text = (staged / ".env.staging").read_text()
    (staged / ".env.staging").write_text(
        text + f"DATABASE_ADMIN_URL={admin_url(ref=TEST_REF)}\n"
    )  # a second, different URL
    with pytest.raises(
        StagingIsolationError, match="DATABASE_ADMIN_URL is set more than once"
    ) as refused:
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )
    assert TEST_REF not in str(refused.value) and "postgres." not in str(refused.value)


@pytest.mark.parametrize("environment", ["test", "development", "production"])
def test_a_staging_file_that_is_not_the_staging_environment_is_refused(
    staged: Path, environment: str
) -> None:
    write_env(staged / ".env.staging", staging_values(ENVIRONMENT=environment))
    with pytest.raises(StagingIsolationError, match="ENVIRONMENT"):
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )


def test_a_url_for_another_project_than_the_declared_ref_is_refused(staged: Path) -> None:
    write_env(staged / ".env.staging", staging_values(DATABASE_ADMIN_URL=admin_url(ref=TEST_REF)))
    with pytest.raises(StagingIsolationError, match="project reference mismatch"):
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )


def test_a_wrong_or_missing_confirmation_is_refused_before_any_engine(staged: Path) -> None:
    for ref in (None, "", TEST_REF, DEV_REF, STAGING_REF.upper(), STAGING_REF + " "):
        with pytest.raises(BootstrapError, match="confirm-ref"):
            apply(confirm_ref=ref, backend_dir=staged, env="staging", engine_factory=never_built)


# ---------------------------------------------------------------- never test, dev or production


def test_a_staging_file_pointing_at_the_test_database_is_refused(staged: Path) -> None:
    write_env(
        staged / ".env.staging",
        staging_values(
            SUPABASE_PROJECT_REF=TEST_REF,
            SUPABASE_URL=f"https://{TEST_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=TEST_REF),
        ),
    )
    with pytest.raises(StagingIsolationError, match="equals the test project ref"):
        apply(confirm_ref=TEST_REF, backend_dir=staged, env="staging", engine_factory=never_built)
    with pytest.raises(StagingIsolationError):
        require_staging_database(staged)


def test_a_staging_file_pointing_at_the_dev_database_is_refused(staged: Path) -> None:
    write_env(
        staged / ".env.staging",
        staging_values(
            SUPABASE_PROJECT_REF=DEV_REF,
            SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
            DATABASE_ADMIN_URL=admin_url(ref=DEV_REF),
        ),
    )
    with pytest.raises(StagingIsolationError, match="equals the dev project ref"):
        require_staging_database(staged)


def test_a_staging_ref_equal_to_a_production_file_is_refused(staged: Path) -> None:
    write_env(
        staged / ".env.production", staging_values(ENVIRONMENT="production")
    )  # a production file with staging's ref
    with pytest.raises(StagingIsolationError, match="equals the production project ref"):
        require_staging_database(staged)


def test_a_production_file_whose_ref_cannot_be_read_blocks_staging(staged: Path) -> None:
    (staged / ".env.production").write_text(
        "ENVIRONMENT=production\n"
    )  # exists, but no readable ref
    with pytest.raises(StagingIsolationError, match="cannot be proven different"):
        require_staging_database(staged)


def test_a_distinct_production_file_is_only_compared_and_never_loaded_or_changed(
    staged: Path,
) -> None:
    write_env(
        staged / ".env.production",
        staging_values(
            ENVIRONMENT="production",
            SUPABASE_PROJECT_REF=PROD_REF,
            DATABASE_ADMIN_URL=admin_url(ref=PROD_REF),
        ),
    )
    before = digests(staged)
    settings = require_staging_database(staged)
    assert settings.supabase_project_ref == STAGING_REF
    assert (
        digests(staged) == before
    )  # staging commands never change production configuration or credentials


def test_a_pinned_production_project_is_refused_whatever_the_files_say(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard, "KNOWN_PRODUCTION_PROJECT_REFS", frozenset({STAGING_REF}))
    with pytest.raises(StagingIsolationError, match="known production project"):
        apply(
            confirm_ref=STAGING_REF, backend_dir=staged, env="staging", engine_factory=never_built
        )


def test_the_test_guard_refuses_a_test_ref_that_equals_staging_or_production(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    require_test_database(staged)  # distinct refs: fine
    write_env(
        staged / ".env.staging",
        staging_values(SUPABASE_PROJECT_REF=TEST_REF, DATABASE_ADMIN_URL=admin_url(ref=TEST_REF)),
    )
    with pytest.raises(TestIsolationError, match="equals the staging project ref"):
        require_test_database(staged)  # destructive test fixtures could otherwise reach staging
    write_env(staged / ".env.staging", staging_values())
    write_env(
        staged / ".env.production", mapping(ENVIRONMENT="production")
    )  # test ref in the production file
    with pytest.raises(TestIsolationError, match="equals the production project ref"):
        require_test_database(staged)


def test_a_staging_run_cannot_fall_back_to_the_test_environment_by_any_route(staged: Path) -> None:
    (staged / ".env.staging").unlink()
    for call in (
        lambda: apply(
            confirm_ref=TEST_REF, backend_dir=staged, env="staging", engine_factory=never_built
        ),
        lambda: rollback(
            confirm_ref=TEST_REF, backend_dir=staged, env="staging", engine_factory=never_built
        ),
        lambda: authorize(
            "staging",
            database_settings_from_mapping(mapping()),
            mutating=True,
            confirm_ref=TEST_REF,
            allow_dev=False,
            backend_dir=staged,
        ),
    ):
        with pytest.raises(StagingIsolationError):
            call()


# ---------------------------------------------------------------- the bootstrap, kept separate


def test_the_bootstrap_authorizes_staging_through_its_own_guard_and_never_teardown(
    staged: Path,
) -> None:
    settings = database_settings_from_mapping(staging_values())
    authorize(
        "staging",
        settings,
        mutating=True,
        confirm_ref=STAGING_REF,
        allow_dev=False,
        backend_dir=staged,
    )
    with pytest.raises(BootstrapError, match="allow-dev does not apply"):
        authorize(
            "staging",
            settings,
            mutating=True,
            confirm_ref=STAGING_REF,
            allow_dev=True,
            backend_dir=staged,
        )
    with pytest.raises(BootstrapError, match="confirm-ref"):
        authorize(
            "staging",
            settings,
            mutating=True,
            confirm_ref=TEST_REF,
            allow_dev=False,
            backend_dir=staged,
        )
    with pytest.raises(BootstrapError, match="test-only"):
        bootstrap.teardown(
            "staging", confirm_ref=STAGING_REF, backend_dir=staged, engine_factory=never_built
        )


def test_the_test_bootstrap_is_unchanged_by_the_existence_of_a_staging_file(staged: Path) -> None:
    settings = database_settings_from_mapping(mapping())
    authorize(
        "test", settings, mutating=True, confirm_ref=TEST_REF, allow_dev=False, backend_dir=staged
    )
    with pytest.raises(BootstrapError, match="confirm-ref"):
        authorize(
            "test",
            settings,
            mutating=True,
            confirm_ref=STAGING_REF,
            allow_dev=False,
            backend_dir=staged,
        )


def test_the_bootstrap_command_line_accepts_staging_and_refuses_it_without_the_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bootstrap, "BACKEND_DIR", tmp_path)  # a folder with no staging file
    assert bootstrap.main(["apply", "--env", "staging", "--confirm-ref", STAGING_REF]) == 2
    out = capsys.readouterr().out
    assert ".env.staging" in out and "missing" in out


# ---------------------------------------------------------------- the staging worker and API


def test_a_staging_runtime_refuses_the_test_dev_or_production_project(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = database_settings_from_mapping(staging_values())
    refuse_staging_collision(ok, staged)  # distinct from test and dev: fine
    collides = database_settings_from_mapping(
        staging_values(SUPABASE_PROJECT_REF=TEST_REF, DATABASE_ADMIN_URL=admin_url(ref=TEST_REF))
    )
    with pytest.raises(DatabaseConfigError, match="equals the test project ref"):
        refuse_staging_collision(collides, staged)
    monkeypatch.setattr(guard, "KNOWN_PRODUCTION_PROJECT_REFS", frozenset({STAGING_REF}))
    with pytest.raises(DatabaseConfigError, match="known production project"):
        refuse_staging_collision(ok, staged)


def test_the_runtime_collision_check_does_not_apply_to_production(staged: Path) -> None:
    production = database_settings_from_mapping(
        staging_values(
            ENVIRONMENT="production",
            SUPABASE_PROJECT_REF=TEST_REF,
            DATABASE_ADMIN_URL=admin_url(ref=TEST_REF),
        )
    )
    refuse_staging_collision(
        production, staged
    )  # production safeguards are the existing ones, untouched


def test_the_real_worker_and_api_refuse_a_staging_project_that_is_the_test_project(
    tmp_path: Path,
) -> None:
    from app.execution.runtime import runtime_from_environ
    from app.production_app import StartupRefusedError, create_production_app

    write_env(tmp_path / ".env.test", mapping(NEXORO_APP_CONNECTION_LIMIT="7"))
    env = {
        **staging_values(SUPABASE_PROJECT_REF=TEST_REF, DATABASE_ADMIN_URL=admin_url(ref=TEST_REF)),
        "NEXORO_APP_DB_PASSWORD": "x" * 24,
    }
    with pytest.raises(DatabaseConfigError, match="equals the test project ref"):
        runtime_from_environ(env, tmp_path)
    with pytest.raises(StartupRefusedError, match="equals the test project ref"):
        create_production_app(env, tmp_path)


def test_head_is_unchanged_so_staging_runs_the_same_reviewed_chain() -> None:
    assert any(s.label == f"record revision {HEAD}" for s in apply_statements())


# ---------------------------------------------------------------- the real projects, pinned by name


REAL_STAGING = "duddzxdyknwjbxcfnhwr"
REAL_DEV = "gilgovyarovgkwjxoaea"
REAL_TEST = "qerahvviwqyadsipafnp"
POOLER = "aws-0-eu-west-1.pooler.supabase.com"


def real_file(folder: Path, ref: str, port: int = 5432, environment: str = "staging") -> None:
    url = f"postgresql://postgres.{ref}:Zx9%2DQw8%2DEr7@{POOLER}:{port}/postgres"
    write_env(
        folder / ".env.staging",
        staging_values(ENVIRONMENT=environment, SUPABASE_PROJECT_REF=ref, DATABASE_ADMIN_URL=url),
    )


def test_the_real_staging_project_is_accepted_on_its_own_with_no_other_env_file_present(
    tmp_path: Path,
) -> None:
    real_file(
        tmp_path, REAL_STAGING
    )  # a checkout (a worktree) that holds none of the other environments' files
    settings = require_staging_database(tmp_path)
    assert settings.supabase_project_ref == REAL_STAGING and settings.environment == "staging"


@pytest.mark.parametrize(("ref", "label"), [(REAL_DEV, "dev"), (REAL_TEST, "test")])
def test_the_real_dev_and_test_projects_are_refused_by_name_even_when_their_files_are_absent(
    tmp_path: Path, ref: str, label: str
) -> None:
    real_file(tmp_path, ref)
    assert not (tmp_path / ".env").exists() and not (tmp_path / ".env.test").exists()
    with pytest.raises(StagingIsolationError, match=f"is the {label} project"):
        require_staging_database(tmp_path)
    with pytest.raises(StagingIsolationError, match=f"is the {label} project"):
        apply(confirm_ref=ref, backend_dir=tmp_path, env="staging", engine_factory=never_built)
    with pytest.raises(DatabaseConfigError, match=f"is the {label} project"):
        refuse_staging_collision(
            database_settings_from_mapping(
                staging_values(SUPABASE_PROJECT_REF=ref, DATABASE_ADMIN_URL=admin_url(ref=ref))
            ),
            tmp_path,
        )


def test_a_staging_file_must_use_the_session_pooler_port(tmp_path: Path) -> None:
    real_file(tmp_path, REAL_STAGING, port=6543)  # Supavisor transaction mode
    with pytest.raises(StagingIsolationError, match="session pooler"):
        require_staging_database(tmp_path)
    with pytest.raises(StagingIsolationError, match="session pooler"):
        apply(
            confirm_ref=REAL_STAGING,
            backend_dir=tmp_path,
            env="staging",
            engine_factory=never_built,
        )


def test_the_direct_database_host_and_a_plain_postgres_user_are_not_accepted_for_staging(
    tmp_path: Path,
) -> None:
    for url in (
        f"postgresql://postgres:{FAKE_PASSWORD}@db.{REAL_STAGING}.supabase.co:5432/postgres",  # direct (IPv6-only on the free plan)
        f"postgresql://postgres:{FAKE_PASSWORD}@{POOLER}:5432/postgres",  # the pooler needs postgres.<ref>
    ):
        write_env(
            tmp_path / ".env.staging",
            staging_values(SUPABASE_PROJECT_REF=REAL_STAGING, DATABASE_ADMIN_URL=url),
        )
        with pytest.raises(StagingIsolationError, match="DATABASE_ADMIN_URL rejected"):
            require_staging_database(tmp_path)


def test_the_test_guard_refuses_the_staging_project_even_with_no_staging_file(
    backend_dir: Path,
) -> None:
    from tests.synthetic import admin_url as url_for

    write_env(
        backend_dir / ".env.test",
        mapping(
            SUPABASE_PROJECT_REF=REAL_STAGING,
            DATABASE_ADMIN_URL=url_for(ref=REAL_STAGING),
            NEXORO_APP_CONNECTION_LIMIT="7",
        ),
    )
    with pytest.raises(TestIsolationError, match="is the staging project"):
        require_test_database(backend_dir)


def test_the_pinned_refs_are_consistent() -> None:
    assert (
        REAL_STAGING in guard.KNOWN_STAGING_PROJECT_REFS
        and REAL_STAGING not in guard.KNOWN_OTHER_PROJECT_REFS
    )
    assert guard.KNOWN_OTHER_PROJECT_REFS == {REAL_DEV: "dev", REAL_TEST: "test"}
    assert not (set(guard.KNOWN_OTHER_PROJECT_REFS) & guard.KNOWN_STAGING_PROJECT_REFS)
