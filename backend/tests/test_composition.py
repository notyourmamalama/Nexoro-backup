# ruff: noqa: F811
# F811: shared fixtures are imported from the bootstrap test module, then used by name.
"""TEST composition root (offline): what it reads, what it builds, and what it refuses."""

import base64
from pathlib import Path
from unittest.mock import patch

import pytest

import app.core.env_files as env_files
from app.agents.postgres import PostgresAgentRepository
from app.agents.repository import InMemoryAgentRepository
from app.comms.postgres import PostgresChannelRepository
from app.comms.reply_postgres import PostgresReplyRepository
from app.connectors.postgres import PostgresConnectorRepository
from app.connectors.repository import InMemoryRepository as InMemoryConnectorRepository
from app.core.config import Settings
from app.core.env_files import env_file_path
from app.db import composition
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE
from app.main import create_app
from app.memory.postgres import PostgresRepository as PostgresMemoryRepository
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.skills.postgres import PostgresSkillRepository
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.repository import InMemoryRepository as InMemoryTaskRepository
from tests.test_bootstrap_tool import _no_network, backend_dir  # noqa: F401 - shared fixtures

SECRET_B64 = base64.urlsafe_b64encode(bytes(range(32, 64))).decode().rstrip("=")


def _with_key(backend_dir: Path, *lines: str) -> None:
    path = env_file_path("test", backend_dir)
    path.write_text(path.read_text(encoding="utf-8") + "\n" + "\n".join(lines) + "\n", "utf-8")


def test_it_builds_both_postgres_directories_without_connecting(backend_dir: Path) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    # _no_network makes any psycopg.connect raise: building must not log in.
    directories = composition.build_test_directories(backend_dir)
    assert isinstance(directories.users, PostgresUserDirectory)
    assert isinstance(directories.memberships, PostgresMembershipDirectory)
    assert SECRET_B64 not in repr(directories) and "k-1" not in repr(directories.users)


def test_a_missing_or_half_set_key_is_refused_by_name_only(backend_dir: Path) -> None:
    with pytest.raises(DatabaseConfigError, match=KEY_VARIABLE):
        composition.build_test_directories(backend_dir)
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1")
    with pytest.raises(DatabaseConfigError, match="together") as caught:
        composition.build_test_directories(backend_dir)
    assert SECRET_B64 not in str(caught.value)


def test_a_short_key_is_refused(backend_dir: Path) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}=AAAA")
    with pytest.raises(DatabaseConfigError, match="at least"):
        composition.build_test_directories(backend_dir)


def test_it_reads_only_the_three_names_it_needs(backend_dir: Path) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    seen: list[tuple[str, ...]] = []
    real = env_files.read_env_file

    def spy(kind: str, bdir: Path, keys: tuple[str, ...]) -> dict[str, str]:
        seen.append(tuple(keys))
        return real(kind, bdir, keys)  # type: ignore[arg-type]

    with patch("app.db.composition.read_env_file", spy):
        composition.build_test_directories(backend_dir)
    assert seen == [(composition.APP_PASSWORD_VARIABLE, KEY_ID_VARIABLE, KEY_VARIABLE)]


def test_the_test_app_has_the_postgres_directories_installed(backend_dir: Path) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.directories.users, PostgresUserDirectory)
    assert isinstance(app.state.directories.memberships, PostgresMembershipDirectory)


def test_the_test_app_never_falls_back_to_an_unconfigured_app(backend_dir: Path) -> None:
    with pytest.raises(DatabaseConfigError, match=KEY_VARIABLE):  # no key: no app
        composition.create_test_app(backend_dir)
    env_file_path("test", backend_dir).unlink()
    with pytest.raises(TestIsolationError):  # no .env.test: the Part C guard refuses
        composition.create_test_app(backend_dir)


def test_the_test_app_refuses_a_non_test_environment(backend_dir: Path) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    with patch.object(composition, "Settings") as settings:
        settings.return_value.environment = "production"
        with pytest.raises(DatabaseConfigError, match="'test'"):
            composition.create_test_app(backend_dir)


def test_the_test_app_installs_the_postgres_agent_repository_over_the_same_engine(
    backend_dir: Path,
) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.agent_repository, PostgresAgentRepository)
    assert app.state.agent_repository._engine is app.state.directories.users._engine  # one pool


def test_the_agent_repository_is_not_built_without_the_key(backend_dir: Path) -> None:
    with pytest.raises(DatabaseConfigError, match=KEY_VARIABLE):
        composition.build_test_services(backend_dir)


def test_nothing_installs_an_agent_repository_by_default_and_production_refuses_a_fake() -> None:
    assert create_app(Settings(_env_file=None, environment="test")).state.agent_repository is None
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed agent repository"):
        create_app(
            Settings(_env_file=None, environment="production"), agents=InMemoryAgentRepository()
        )


def test_the_test_app_installs_the_postgres_skill_repository_over_the_same_engine(
    backend_dir: Path,
) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.skill_repository, PostgresSkillRepository)
    assert app.state.skill_repository._engine is app.state.directories.users._engine  # one pool
    assert app.state.skill_repository._engine is app.state.agent_repository._engine


def test_nothing_installs_a_skill_repository_by_default_and_production_refuses_a_fake() -> None:
    assert create_app(Settings(_env_file=None, environment="test")).state.skill_repository is None
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed skill repository"):
        create_app(
            Settings(_env_file=None, environment="production"), skills=InMemorySkillRepository()
        )


def test_the_test_app_installs_the_postgres_memory_repository_over_the_same_engine(
    backend_dir: Path,
) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.memory_repository, PostgresMemoryRepository)
    assert app.state.memory_repository._engine is app.state.directories.users._engine  # one pool


def test_the_test_app_installs_the_postgres_task_repository_over_the_same_engine(
    backend_dir: Path,
) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.task_repository, PostgresTaskRepository)
    assert app.state.task_repository._engine is app.state.directories.users._engine  # one pool


def test_the_test_app_installs_the_connector_repository_and_no_cipher_without_a_key_setting(
    backend_dir: Path,
) -> None:
    _with_key(backend_dir, f"{KEY_ID_VARIABLE}=k-1", f"{KEY_VARIABLE}={SECRET_B64}")
    app = composition.create_test_app(backend_dir)
    assert isinstance(app.state.connector_repository, PostgresConnectorRepository)
    assert app.state.connector_repository._engine is app.state.directories.users._engine
    assert app.state.credential_cipher is None  # no credential key configured: fail closed
    providers = {p.spec.id: p for p in app.state.tool_registry.providers()}
    assert (
        set(providers) == {"gmail", "agentmail", "agentidentity"}
        and providers["gmail"].configured is False
    )
    assert providers["agentmail"].configured is True  # the tenant brings its own key
    assert isinstance(app.state.channel_repository, PostgresChannelRepository)
    assert isinstance(app.state.reply_repository, PostgresReplyRepository)


def test_nothing_installs_a_connector_repository_by_default_and_production_refuses_a_fake() -> None:
    default = create_app(Settings(_env_file=None, environment="test"))
    assert default.state.connector_repository is None and default.state.credential_cipher is None
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed connector repository"):
        create_app(
            Settings(_env_file=None, environment="production"),
            connectors=InMemoryConnectorRepository(),
        )


def test_nothing_installs_a_task_repository_by_default_and_production_refuses_a_fake() -> None:
    assert create_app(Settings(_env_file=None, environment="test")).state.task_repository is None
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed task repository"):
        create_app(
            Settings(_env_file=None, environment="production"), tasks=InMemoryTaskRepository()
        )


def test_nothing_installs_a_memory_repository_by_default_and_production_refuses_a_fake() -> None:
    assert create_app(Settings(_env_file=None, environment="test")).state.memory_repository is None
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed memory repository"):
        create_app(
            Settings(_env_file=None, environment="production"), memory=InMemoryMemoryRepository()
        )
