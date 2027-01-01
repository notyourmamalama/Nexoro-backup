# ruff: noqa: E501
"""Production wiring (offline): model/escalation configuration from the environment, the worker loop
and its graceful stop, readiness, and the process entrypoint. The database-backed end to end is in
``test_pg_integration.py`` (real PostgreSQL)."""

import dataclasses
import json
import threading
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope
from app.db.errors import DatabaseConfigError
from app.execution.dispatcher import TenantResult
from app.execution.runtime import NotReadyError, Runtime, runtime_from_environ, worker_name
from app.llm.config import (
    ALLOWED_VARIABLE,
    ESCALATION_VARIABLE,
    KEY_VARIABLES_VARIABLE,
    ROUTES_VARIABLE,
    SUPPORTED_PROVIDERS,
    ModelConfigError,
    build_escalation,
    build_gateway,
    load_model_settings,
    missing_keys,
)
from app.llm.contracts import ModelError, ModelRequest, ModelResponse, Turn, Usage
from app.llm.fake import ScriptedProvider
from app.main import create_app
from app.worker import Worker, main, readiness

TENANT, OTHER, WORKER_AGENT, BOSS_AGENT = uuid4(), uuid4(), uuid4(), uuid4()
SECRET = "sk-super-secret-value"


def environ(**overrides: str) -> dict[str, str]:
    routes = {
        tier: [{"provider": "anthropic", "model": f"model-{tier}", "tier": tier}]
        for tier in ("nano", "worker", "boss")
    }
    base = {
        ROUTES_VARIABLE: json.dumps(routes),
        ALLOWED_VARIABLE: json.dumps({str(TENANT): ["nano", "worker", "boss"]}),
        KEY_VARIABLES_VARIABLE: json.dumps({"anthropic": "ANTHROPIC_API_KEY"}),
        ESCALATION_VARIABLE: json.dumps(
            {
                "targets": {str(TENANT): {"worker": str(WORKER_AGENT), "boss": str(BOSS_AGENT)}},
                "tier_aliases": {"nano": "nano", "worker": "worker", "boss": "boss"},
                "max_depth": 2,
                "token_budget": 1234,
            }
        ),
        "ANTHROPIC_API_KEY": SECRET,
    }
    return {**base, **overrides}


def request(alias: str, tier: Any, tenant: Any = TENANT) -> ModelRequest:
    return ModelRequest(
        model=alias, system="s", turns=(Turn(role="user", text="hi"),), max_tokens=50, tenant_id=tenant, max_tier=tier
    )  # fmt: skip


def answer() -> ModelResponse:
    return ModelResponse(
        text="ok", stop_reason="end_turn", usage=Usage(input_tokens=1, output_tokens=1), model="m"
    )


# ---------------------------------------------------------------------------- configuration


def test_no_routes_means_no_model_and_an_escalation_without_routes_is_refused() -> None:
    assert load_model_settings({}) is None
    from app.db.wiring import DISPATCHER_KEY_ID_VARIABLE  # noqa: F401 - the runtime's own check is below

    bare = {ESCALATION_VARIABLE: environ()[ESCALATION_VARIABLE]}
    assert load_model_settings(bare) is None  # build_runtime refuses this pairing (see the PG test)


def test_configuration_builds_a_gateway_that_enforces_tenant_and_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[ModelRequest] = []
    provider = ScriptedProvider(answer(), answer(), answer())
    monkeypatch.setitem(SUPPORTED_PROVIDERS, "anthropic", lambda key: provider)
    settings = load_model_settings(environ())
    assert settings is not None
    gateway = build_gateway(settings, environ())
    assert gateway.complete(request("nano", "nano")).provider == "anthropic"
    assert provider.requests[0].model == "model-nano"  # the alias became the configured real model
    assert gateway.complete(request("boss", "boss")).provider == "anthropic"
    for denied, code in (
        (
            request("boss", "nano"),
            "model_tier_not_allowed",
        ),  # Nano cannot reach a stronger model directly
        (request("worker", "nano"), "model_tier_not_allowed"),
        (
            request("nano", "boss", tenant=OTHER),
            "model_not_allowed",
        ),  # an unlisted tenant gets nothing
        (request("nano", "boss", tenant=None), "model_not_allowed"),
    ):
        with pytest.raises(ModelError) as raised:
            gateway.complete(denied)
        assert raised.value.code == code
    assert len(provider.requests) == 2 and seen == []  # nothing refused ever reached a provider


def test_escalation_targets_are_per_tenant_and_limits_come_from_configuration() -> None:
    settings = load_model_settings(environ())
    assert settings is not None and settings.escalation is not None
    policy = build_escalation(settings.escalation)
    mine = TenantPrincipal(user_id=uuid4(), tenant=TenantScope(TENANT, TenantRole.MEMBER))
    theirs = TenantPrincipal(user_id=uuid4(), tenant=TenantScope(OTHER, TenantRole.MEMBER))
    assert (policy.targets(mine, "worker"), policy.targets(mine, "boss")) == (
        WORKER_AGENT,
        BOSS_AGENT,
    )
    assert (
        policy.targets(theirs, "worker") is None
    )  # another tenant has no target: it cannot escalate
    assert (policy.max_depth, policy.token_budget, policy.escalating_tiers) == (
        2,
        1234,
        frozenset({"nano"}),
    )
    assert policy.tier_aliases == {"nano": "nano", "worker": "worker", "boss": "boss"}


@pytest.mark.parametrize(
    ("override", "names"),
    [
        ({ROUTES_VARIABLE: "{not json " + SECRET}, ROUTES_VARIABLE),
        (
            {
                ROUTES_VARIABLE: json.dumps(
                    {"nano": [{"provider": "anthropic", "model": SECRET, "tier": "bogus"}]}
                )
            },
            ROUTES_VARIABLE,
        ),
        (
            {
                ROUTES_VARIABLE: json.dumps(
                    {"nano": [{"provider": "nope", "model": "m", "tier": "nano"}]}
                )
            },
            ROUTES_VARIABLE,
        ),
        ({KEY_VARIABLES_VARIABLE: json.dumps({})}, KEY_VARIABLES_VARIABLE),
        ({ALLOWED_VARIABLE: json.dumps({str(TENANT): ["ghost"]})}, ALLOWED_VARIABLE),
        ({ALLOWED_VARIABLE: json.dumps({"not-a-uuid": ["nano"]})}, ALLOWED_VARIABLE),
        (
            {ESCALATION_VARIABLE: json.dumps({"targets": {}, "tier_aliases": {"nano": "worker"}})},
            ESCALATION_VARIABLE,
        ),
        (
            {
                ESCALATION_VARIABLE: json.dumps(
                    {"targets": {str(TENANT): {"boss": "x"}}, "tier_aliases": {"boss": "boss"}}
                )
            },
            ESCALATION_VARIABLE,
        ),
    ],
)
def test_bad_configuration_is_refused_naming_the_variable_and_never_a_value(
    override: dict[str, str], names: str
) -> None:
    with pytest.raises(ModelConfigError) as raised:
        load_model_settings(environ(**override))
    assert (
        names in str(raised.value)
        and SECRET not in str(raised.value)
        and "bogus" not in str(raised.value)
    )


def test_keys_are_resolved_from_the_environment_at_call_time_and_never_shown() -> None:
    env = environ()
    settings = load_model_settings(env)
    assert settings is not None
    assert missing_keys(settings, env) == []
    assert missing_keys(settings, {**env, "ANTHROPIC_API_KEY": ""}) == ["anthropic"]
    gateway = build_gateway(settings, env)
    assert (
        SECRET not in repr(gateway)
        and SECRET not in repr(settings.routes)
        and SECRET not in repr(settings.key_variables)
    )
    with pytest.raises(
        ModelError
    ) as raised:  # no key in the environment: a fixed code, no provider call
        build_gateway(settings, {**env, "ANTHROPIC_API_KEY": ""}).complete(request("nano", "nano"))
    assert raised.value.code == "provider_not_configured"


# ---------------------------------------------------------------------------- the worker loop


class FakeDispatcher:
    def __init__(self, script: list[Any], worker: Worker | None = None) -> None:
        self.script = script
        self.calls = 0
        self.worker: Worker | None = worker
        self.stop_seen: list[bool] = []

    def run_pass(self, should_stop: Any = lambda: False) -> list[TenantResult]:
        self.calls += 1
        self.stop_seen.append(should_stop())
        step = self.script.pop(0) if self.script else "idle"
        if isinstance(step, Exception):
            raise step
        if step == "stop" and self.worker is not None:
            self.worker.stop()
        return [TenantResult(TENANT, "ran" if step in ("ran", "stop") else "idle")]


def test_the_worker_loops_until_stopped_runs_back_to_back_while_busy_and_waits_when_idle() -> None:
    dispatcher = FakeDispatcher(["ran", "ran", "idle", "stop"])
    worker = Worker(dispatcher, poll_seconds=0.01)  # type: ignore[arg-type]
    dispatcher.worker = worker
    assert worker.run() == 0 and dispatcher.calls == 4 and worker.stop_event.is_set()


def test_a_stop_request_ends_the_loop_without_another_pass_and_wakes_an_idle_wait() -> None:
    dispatcher = FakeDispatcher([])
    worker = Worker(dispatcher, poll_seconds=30)  # type: ignore[arg-type]
    done = threading.Event()

    def loop() -> None:
        worker.run()
        done.set()

    thread = threading.Thread(target=loop)
    thread.start()
    while dispatcher.calls == 0:
        pass
    worker.stop()  # it is inside a 30 s wait: the stop must wake it at once
    assert done.wait(5) and dispatcher.calls == 1
    thread.join()


def test_a_failing_pass_is_survived_not_fatal() -> None:
    dispatcher = FakeDispatcher([RuntimeError("boom " + SECRET), "stop"])
    worker = Worker(dispatcher, poll_seconds=0.01)  # type: ignore[arg-type]
    dispatcher.worker = worker
    assert worker.run() == 0 and dispatcher.calls == 2


def test_the_real_dispatcher_stops_between_runs_and_between_tenants_when_asked() -> None:
    from app.execution.dispatcher import Target
    from tests.rbac_support import TENANT_A
    from tests.test_connectors import OWNER
    from tests.test_dispatcher import SVC_A, World

    w = World()
    tasks = w.task(OWNER, w.a, 5)
    checks: list[None] = []

    def stop_after_first_run() -> bool:
        checks.append(
            None
        )  # check 1: before the tenant, check 2: before run 1, check 3: before run 2
        return len(checks) > 2

    result = w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass(stop_after_first_run)[0]
    assert len(result.reports) == 1
    assert sorted(w.status(OWNER, t).value for t in tasks) == ["completed"] + ["queued"] * 4
    assert (
        w.dispatcher([Target(TENANT_A, SVC_A)]).run_pass(lambda: True) == []
    )  # already stopped: nothing starts


# ---------------------------------------------------------------------------- readiness and entrypoint


def client(readiness_checks: dict[str, Any] | None) -> TestClient:
    return TestClient(
        create_app(Settings(_env_file=None, environment="test"), readiness=readiness_checks)
    )


def test_readiness_is_separate_from_liveness_and_opt_in() -> None:
    bare = client(None)
    assert bare.get("/health").status_code == 200  # alive
    not_ready = bare.get("/ready")
    assert (not_ready.status_code, not_ready.json()) == (
        503,
        {"status": "not_ready", "checks": {}},
    )  # nothing registered


def test_readiness_reports_names_and_booleans_only() -> None:
    def broken() -> None:
        raise NotReadyError("postgresql://user:" + SECRET + "@db.internal/postgres")

    good = client({"database": lambda: None})
    assert (good.get("/ready").status_code, good.get("/ready").json()) == (
        200,
        {"status": "ready", "checks": {"database": True}},
    )
    bad = client({"database": lambda: None, "model_keys": broken})
    response = bad.get("/ready")
    assert (response.status_code, response.json()["checks"]) == (
        503,
        {"database": True, "model_keys": False},
    )
    assert SECRET not in response.text and "db.internal" not in response.text
    assert bad.get("/health").status_code == 200  # liveness is unaffected by a failed dependency


def runtime(checks: dict[str, Any], dispatcher: Any = None) -> Runtime:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    return Runtime(dispatcher or FakeDispatcher([]), checks, "w1", 0.01, Engine())  # type: ignore[arg-type]


def test_check_exits_zero_only_when_every_check_passes(capsys: pytest.CaptureFixture[str]) -> None:
    def fail() -> None:
        raise NotReadyError(SECRET)

    assert main(["--check"], runtime({"database": lambda: None})) == 0
    assert main(["--check"], runtime({"database": lambda: None, "model_keys": fail})) == 1
    out = capsys.readouterr()
    assert "model_keys=FAIL" in out.out and SECRET not in out.out + out.err
    assert readiness({"a": lambda: None, "b": fail}) == {"a": True, "b": False}


def test_once_runs_a_single_pass_and_always_releases_the_engine() -> None:
    dispatcher = FakeDispatcher(["ran"])
    built = runtime({}, dispatcher)
    assert main(["--once"], built) == 0
    assert dispatcher.calls == 1 and built.engine.disposed  # type: ignore[attr-defined]


def test_the_worker_looks_for_machines_that_must_go(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.worker.WATCH_SECONDS", 0.01)
    monkeypatch.setattr("app.worker._install_signals", lambda _: None)
    looked = threading.Event()

    class Busy(FakeDispatcher):
        def run_pass(self, should_stop: Any = None) -> Any:
            assert looked.wait(5)
            raise SystemExit  # ends the loop from inside, as a signal would

    built = dataclasses.replace(runtime({}, Busy([])), watch=looked.set)
    with pytest.raises(SystemExit):
        main([], built)


def test_a_refused_configuration_exits_2_naming_no_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("NEXORO_APP_DB_PASSWORD", SECRET)
    assert main([]) == 2
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err


@pytest.mark.parametrize("env_name", ["development", "test"])
def test_only_staging_and_production_may_run_the_production_worker(env_name: str) -> None:
    values = {
        "ENVIRONMENT": env_name,
        "SUPABASE_PROJECT_REF": "abcdefgh",
        "DATABASE_ADMIN_URL": "postgresql://x:y@h/postgres",
        "NEXORO_APP_DB_PASSWORD": "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1",
    }
    with pytest.raises(DatabaseConfigError, match="staging or production"):
        runtime_from_environ(values)


def test_worker_names_are_distinct_per_process_and_validated() -> None:
    assert worker_name({"NEXORO_WORKER_NAME": "pool a/1"}) == "pool-a-1"
    assert worker_name({}) != "" and worker_name({}).count(" ") == 0


# ---------------------------------------------------------------------------- composition (no connection is made)


def wiring_env(**overrides: str) -> dict[str, str]:
    import base64

    from app.db.wiring import DISPATCHER_KEY_ID_VARIABLE, DISPATCHER_KEY_VARIABLE
    from app.execution.dispatcher import TARGETS_VARIABLE

    secret = base64.urlsafe_b64encode(bytes(range(64))).decode()
    return environ(**{
        DISPATCHER_KEY_ID_VARIABLE: "disp-1", DISPATCHER_KEY_VARIABLE: secret,
        TARGETS_VARIABLE: f"{TENANT}:{uuid4()}", **overrides,
    })  # fmt: skip


def unreachable_engine(port: int = 5432) -> Any:
    from sqlalchemy import create_engine

    # never connects in these tests (the port is closed and nothing is executed on it)
    return create_engine(
        f"postgresql+psycopg://nexoro_app:x@127.0.0.1:{port}/none",
        connect_args={"connect_timeout": 1},
    )


def test_the_composition_root_wires_every_part_and_connects_to_nothing() -> None:
    from app.execution.runtime import build_runtime

    built = build_runtime(wiring_env(), unreachable_engine(), worker="w-test")
    runner = built.dispatcher._runner
    assert built.worker == "w-test" and built.poll_seconds == 2.0
    assert (
        runner._production is True and runner._model is not None and runner._escalation is not None
    )
    assert runner._escalation.token_budget == 1234 and runner._usage is not None
    assert set(built.checks) == {"database", "lease_timing", "dispatch_identity", "model_keys"}
    assert SECRET not in repr(built.dispatcher) and SECRET not in repr(runner)
    assert (
        readiness(built.checks)["database"] is False
    )  # nothing listens: a failed check, never an exception
    assert (
        readiness(built.checks)["dispatch_identity"] is False
    )  # identities cannot be resolved either
    assert readiness(built.checks)["model_keys"] is True
    no_key = build_runtime(wiring_env(ANTHROPIC_API_KEY=""), unreachable_engine())
    assert readiness(no_key.checks)["model_keys"] is False  # a missing provider key is not ready


def test_the_worker_logs_the_token_limits_it_started_with_and_no_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.core.security.redaction import redact_text
    from app.execution.runtime import build_runtime

    env = wiring_env(NEXORO_TOKEN_BUDGET="40000", NEXORO_PLATFORM_TOKEN_LIMIT="50000")
    with caplog.at_level("INFO", logger="nexoro.worker"):
        build_runtime(env, unreachable_engine())
    [line] = [r.getMessage() for r in caplog.records if "token limits" in r.getMessage()]
    # the real log filter must leave the numbers readable
    assert redact_text(line) == "token limits: per request=40000, escalation=1234, platform=50000"
    assert SECRET not in caplog.text


def test_a_worker_without_models_is_valid_and_has_no_gateway_or_model_check() -> None:
    from app.execution.runtime import build_runtime

    env = {
        k: v
        for k, v in wiring_env().items()
        if k not in (ROUTES_VARIABLE, ESCALATION_VARIABLE, ALLOWED_VARIABLE, KEY_VARIABLES_VARIABLE)
    }
    built = build_runtime(env, unreachable_engine())
    assert built.dispatcher._runner._model is None and set(built.checks) == {
        "database",
        "lease_timing",
        "dispatch_identity",
    }


class _Users:
    def __init__(self, active: bool, admin: bool = False) -> None:
        self.active, self.admin = active, admin

    def get_active(self, user_id: Any) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(is_platform_admin=self.admin) if self.active else None


class _Members:
    def __init__(self, role: Any) -> None:
        self.role = role

    def resolve(self, user_id: Any, tenant_id: Any) -> Any:
        from app.core.security.contracts import TenantScope

        return None if self.role is None else TenantScope(tenant_id=tenant_id, role=self.role)


def _dispatcher(users: Any, members: Any, *targets: Any) -> Any:
    from app.execution.dispatcher import Dispatcher, StaticTargetSource

    return Dispatcher(StaticTargetSource(list(targets)), users, members, object(), worker="w-check")  # type: ignore[arg-type]


def test_the_dispatch_identity_check_is_ready_only_when_every_target_resolves() -> None:
    from app.core.security.contracts import TenantRole
    from app.execution.dispatcher import Target
    from app.execution.runtime import NotReadyError, dispatch_identity_check

    target = Target(uuid4(), uuid4())
    dispatch_identity_check(
        _dispatcher(_Users(True), _Members(TenantRole.MEMBER), target)
    )()  # ready
    for users, members in (
        (_Users(False), _Members(TenantRole.MEMBER)),  # the service user is inactive
        (_Users(True), _Members(None)),  # no membership in that tenant
        (_Users(True), _Members(TenantRole.OWNER)),  # least privilege: only a member
        (_Users(True, admin=True), _Members(TenantRole.MEMBER)),  # never a platform administrator
    ):
        with pytest.raises(NotReadyError):
            dispatch_identity_check(_dispatcher(users, members, target))()


def test_the_dispatch_identity_check_fails_on_a_target_listed_twice_and_on_a_database_outage() -> (
    None
):
    from app.core.security.contracts import TenantRole
    from app.execution.dispatcher import Target
    from app.execution.runtime import NotReadyError, dispatch_identity_check

    one, user = uuid4(), uuid4()
    twice = _dispatcher(
        _Users(True), _Members(TenantRole.MEMBER), Target(one, user), Target(one, uuid4())
    )
    with pytest.raises(NotReadyError):
        dispatch_identity_check(
            twice
        )()  # a tenant named twice is ambiguous: refused, as at run time

    class Down(_Users):
        def get_active(self, user_id: Any) -> Any:
            raise RuntimeError("host db.internal refused the connection")

    with pytest.raises(NotReadyError) as raised:
        dispatch_identity_check(
            _dispatcher(Down(True), _Members(TenantRole.MEMBER), Target(uuid4(), user))
        )()
    assert "db.internal" not in repr(raised.value) and raised.value.__cause__ is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"NEXORO_DISPATCHER_KEY": ""}, "NEXORO_DISPATCHER_KEY"),
        ({"NEXORO_DISPATCH_TARGETS": ""}, "lists no tenant"),
        ({"NEXORO_DISPATCH_TARGETS": "garbage"}, "malformed"),
        ({"NEXORO_DISPATCH_SOURCE": "file"}, "may only be"),
        ({"NEXORO_DISPATCH_SOURCE": "database"}, "are both set"),  # the explicit list is also set
        ({"NEXORO_PRINCIPAL_KEY_ID": "disp-1"}, "must differ"),
        ({ROUTES_VARIABLE: ""}, "needs model routes"),  # an escalation policy with nothing to route
    ],
)
def test_the_composition_root_refuses_an_incomplete_or_unsafe_setup(
    change: dict[str, str], message: str
) -> None:
    from app.execution.runtime import build_runtime

    with pytest.raises((DatabaseConfigError, ModelConfigError), match=message):
        build_runtime(wiring_env(**change), unreachable_engine())


def test_the_transaction_pooler_is_refused() -> None:
    from app.execution.runtime import build_runtime

    with pytest.raises(DatabaseConfigError, match="transaction pooler"):
        build_runtime(wiring_env(), unreachable_engine(6543))


def test_the_task_lease_and_heartbeat_are_configurable_and_validated() -> None:
    from app.execution.runtime import HEARTBEAT_VARIABLE, LEASE_VARIABLE, build_runtime

    runner = build_runtime(wiring_env(), unreachable_engine()).dispatcher._runner
    assert (runner._lease, runner._heartbeat) == (60, 15.0)  # the defaults
    custom = {LEASE_VARIABLE: "30", HEARTBEAT_VARIABLE: "10"}
    runner = build_runtime(wiring_env(**custom), unreachable_engine()).dispatcher._runner
    assert (runner._lease, runner._heartbeat) == (30, 10.0)
    for bad in (
        {LEASE_VARIABLE: "60", HEARTBEAT_VARIABLE: "30"},  # fewer than three beats per lease
        {LEASE_VARIABLE: "2"},  # below the minimum lease
        {LEASE_VARIABLE: "soon"},
        {HEARTBEAT_VARIABLE: "0"},
    ):
        with pytest.raises(DatabaseConfigError) as refused:
            build_runtime(wiring_env(**bad), unreachable_engine())
        assert "NEXORO_TASK_" in str(refused.value)  # names a variable, never a value


def test_the_database_source_needs_no_explicit_list_and_reads_no_database_to_start() -> None:
    from app.execution.runtime import build_runtime
    from app.execution.targets_db import DatabaseTargetSource

    env = wiring_env(NEXORO_DISPATCH_SOURCE="database")
    del env["NEXORO_DISPATCH_TARGETS"]
    runtime = build_runtime(env, unreachable_engine())  # builds without connecting
    assert isinstance(runtime.dispatcher._source, DatabaseTargetSource)
