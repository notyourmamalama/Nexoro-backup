"""DS-1 application wiring: nothing is on by default, production takes only the real directories,
the signing key comes from an explicit mapping, and every lookup cleans up after itself.

Uses the fake engine of ``test_directories_postgres`` (a model of the SQL), so it proves the Python
wiring, not PostgreSQL. The real database path is ``test_principal_live.py``.
"""

import base64
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from sqlalchemy.engine import Engine

from app.core.config import Settings
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.errors import DatabaseConfigError
from app.db.principal_context import ContextKey, KeyStatus, verify_principal_token
from app.db.wiring import (
    KEY_ID_VARIABLE,
    KEY_VARIABLE,
    TRANSACTION_POOLER_PORT,
    Directories,
    build_directories,
    load_context_key,
    require_postgres_backed,
)
from app.main import app as module_level_app
from app.main import create_app
from tests.auth_support import LEAK_MARKER
from tests.rbac_support import FakeMembershipDirectory, FakeTokenVerifier, FakeUserDirectory
from tests.test_directories_postgres import (
    NOW,
    SECRET,
    T_A,
    T_OTHER,
    U_ACTIVE,
    U_ADMIN,
    ModelDatabase,
)

KEY_B64 = base64.urlsafe_b64encode(b"k" * 32).rstrip(b"=").decode()


@dataclass
class RecordingModel(ModelDatabase):
    """The model database that also records how each transaction ended."""

    events: list[str] = field(default_factory=list)
    url: Any = field(default_factory=lambda: SimpleNamespace(port=5432))

    @contextmanager
    def begin(self) -> Iterator["ModelDatabase"]:
        self.events.append("begin")
        try:
            with super().begin() as transaction:
                yield transaction
        except BaseException:
            self.events.append("rollback")
            raise
        self.events.append("commit")


def directories_over(db: RecordingModel) -> Directories:
    return build_directories(cast(Engine, db), ContextKey("k1", SECRET), clock=lambda: NOW)


@pytest.fixture
def db() -> RecordingModel:
    model = RecordingModel()
    model.seed()
    return model


# ------------------------------------------------------------------- the signing key


def test_no_key_variables_means_no_key() -> None:
    assert load_context_key({}) is None
    assert load_context_key({"UNRELATED": "x", KEY_ID_VARIABLE: "", KEY_VARIABLE: ""}) is None


def test_a_valid_key_is_loaded_and_signs_what_the_reference_verifier_accepts(
    db: RecordingModel,
) -> None:
    key = load_context_key({KEY_ID_VARIABLE: "k1", KEY_VARIABLE: KEY_B64})
    assert key is not None and key.kid == "k1" and key.secret == b"k" * 32
    db.keys = {"k1": (b"k" * 32, KeyStatus.ACTIVE)}
    wired = build_directories(cast(Engine, db), key, clock=lambda: NOW)
    assert wired.users.get_active(U_ACTIVE) is not None


@pytest.mark.parametrize(
    "environ",
    [
        {KEY_ID_VARIABLE: "k1"},
        {KEY_VARIABLE: KEY_B64},
        {KEY_ID_VARIABLE: "k1", KEY_VARIABLE: "not base64 !!"},
        {KEY_ID_VARIABLE: "k1", KEY_VARIABLE: "A"},
        {KEY_ID_VARIABLE: "k1", KEY_VARIABLE: base64.urlsafe_b64encode(b"short").decode()},
        {KEY_ID_VARIABLE: "bad kid!", KEY_VARIABLE: KEY_B64},
        {KEY_ID_VARIABLE: "k" * 65, KEY_VARIABLE: KEY_B64},
    ],
)
def test_a_half_set_malformed_or_weak_key_is_refused_without_echoing_it(
    environ: dict[str, str],
) -> None:
    with pytest.raises(DatabaseConfigError) as raised:
        load_context_key(environ)
    message = str(raised.value)
    assert KEY_ID_VARIABLE in message or KEY_VARIABLE in message  # it names the variable ...
    for value in environ.values():  # ... and never a value (long enough to be a real secret)
        assert len(value) < 8 or value not in message
    assert KEY_B64 not in message


def test_the_key_loader_reads_only_the_mapping_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ID_VARIABLE, "from-the-real-environment")
    monkeypatch.setenv(KEY_VARIABLE, KEY_B64)
    assert load_context_key({}) is None  # never ``os.environ`` by itself


# ------------------------------------------------------------------- building the directories


def test_the_transaction_pooler_is_refused(db: RecordingModel) -> None:
    db.url = SimpleNamespace(port=TRANSACTION_POOLER_PORT)
    with pytest.raises(DatabaseConfigError, match="transaction pooler"):
        build_directories(cast(Engine, db), ContextKey("k1", SECRET))


@pytest.mark.parametrize("port", [5432, 6544, None])
def test_the_session_pooler_and_direct_ports_are_accepted(db: RecordingModel, port: int) -> None:
    db.url = SimpleNamespace(port=port)
    wired = build_directories(cast(Engine, db), ContextKey("k1", SECRET))
    assert isinstance(wired.users, PostgresUserDirectory)
    assert isinstance(wired.memberships, PostgresMembershipDirectory)


def test_production_accepts_only_the_postgres_directories(db: RecordingModel) -> None:
    require_postgres_backed(directories_over(db))
    fakes = Directories(FakeUserDirectory(), FakeMembershipDirectory())
    with pytest.raises(DatabaseConfigError, match="PostgreSQL-backed"):
        require_postgres_backed(fakes)
    half = Directories(
        PostgresUserDirectory.__new__(PostgresUserDirectory), FakeMembershipDirectory()
    )
    with pytest.raises(DatabaseConfigError):
        require_postgres_backed(half)


# ------------------------------------------------------------------- the app


def settings(environment: str = "test") -> Settings:
    return Settings(_env_file=None, environment=environment)


def test_nothing_is_installed_by_default() -> None:
    assert create_app(settings()).state.directories is None
    assert module_level_app.state.directories is None


def test_without_directories_every_authenticated_request_is_refused() -> None:
    """A valid token for a user nobody can look up: 401, and never a fake directory's answer."""
    from fastapi.testclient import TestClient

    from app.api import deps

    app = create_app(settings())
    verifier = FakeTokenVerifier()
    app.dependency_overrides[deps.get_token_verifier] = lambda: verifier
    token = verifier.issue(U_ACTIVE)
    client = TestClient(app)
    for path in ("/api/v1/me", f"/api/v1/client/tenants/{T_A}/me", "/api/v1/admin/me"):
        response = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
        assert response.json() == {"detail": "Not authenticated"}


def test_production_refuses_to_start_with_fake_directories() -> None:
    fakes = Directories(FakeUserDirectory(), FakeMembershipDirectory())
    with pytest.raises(DatabaseConfigError):
        create_app(settings("production"), directories=fakes)


def test_production_starts_with_the_postgres_directories_and_hides_the_docs(
    db: RecordingModel,
) -> None:
    app = create_app(settings("production"), directories=directories_over(db))
    assert app.state.directories is not None and app.docs_url is None


def app_over(db: RecordingModel) -> tuple[Any, FakeTokenVerifier]:
    from fastapi.testclient import TestClient

    from app.api import deps

    app = create_app(settings(), directories=directories_over(db))
    verifier = FakeTokenVerifier()
    app.dependency_overrides[deps.get_token_verifier] = lambda: verifier
    return TestClient(app), verifier


def test_the_app_authorizes_through_the_installed_postgres_directories(db: RecordingModel) -> None:
    client, verifier = app_over(db)
    owner, admin = verifier.issue(U_ACTIVE), verifier.issue(U_ADMIN)

    def get(path: str, token: str) -> Any:
        return client.get(path, headers={"Authorization": f"Bearer {token}"})

    assert get("/api/v1/me", owner).status_code == 200
    assert get(f"/api/v1/client/tenants/{T_A}/me", owner).json()["role"] == "owner"
    assert get(f"/api/v1/client/tenants/{T_OTHER}/me", owner).status_code == 404
    assert get("/api/v1/admin/me", owner).status_code == 403
    assert get("/api/v1/admin/me", admin).status_code == 200
    assert get(f"/api/v1/client/tenants/{T_A}/me", admin).status_code == 404  # DS-14 stays closed


def test_database_failures_are_generic_503s_through_the_whole_stack(
    db: RecordingModel, caplog: pytest.LogCaptureFixture
) -> None:
    client, verifier = app_over(db)
    db.fail_with = psycopg.OperationalError(f"host=db.internal password={LEAK_MARKER}")
    with caplog.at_level(logging.DEBUG):
        response = client.get(
            "/api/v1/me", headers={"Authorization": f"Bearer {verifier.issue(U_ACTIVE)}"}
        )
    assert response.status_code == 503
    assert response.json() == {"detail": "Service unavailable"}
    assert response.headers["retry-after"] and "www-authenticate" not in response.headers
    assert LEAK_MARKER not in response.text + caplog.text and "db.internal" not in caplog.text


# ------------------------------------------------------------------- cleanup


def test_every_lookup_ends_its_transaction_and_commits_when_it_succeeds(
    db: RecordingModel,
) -> None:
    wired = directories_over(db)
    wired.users.get_active(U_ACTIVE)
    wired.memberships.resolve(U_ACTIVE, T_A)
    wired.memberships.list_active(U_ACTIVE)
    assert db.events == ["begin", "commit"] * 3


def test_every_failing_lookup_rolls_back_and_releases_the_connection(db: RecordingModel) -> None:
    wired = directories_over(db)
    for error in (
        psycopg.OperationalError("down"),
        psycopg.errors.InsufficientPrivilege("refused"),
        RuntimeError("a bug"),
    ):
        db.events.clear()
        db.fail_with = error
        with pytest.raises((Exception,)):
            wired.users.get_active(U_ACTIVE)
        assert db.events == ["begin", "rollback"]  # never left open, never committed half-done


def test_a_context_never_outlives_its_transaction(db: RecordingModel) -> None:
    wired = directories_over(db)
    wired.users.get_active(U_ACTIVE)
    assert db._setting is None  # transaction-local: gone at commit
    token = next(p[0] for sql, p in db.log if "set_config" in sql)
    with pytest.raises(Exception):  # noqa: B017, PT011 - any rejection will do
        verify_principal_token(token, db.keys, txid=db.next_txid + 1, now=NOW)
