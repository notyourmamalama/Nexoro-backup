"""Worker alerts (offline): which signals are sent, when, and that they carry no secret."""

import http.server
import logging
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.db.errors import DatabaseConfigError
from app.execution.dispatcher import Target, TenantResult
from app.execution.runner import RunReport
from app.monitoring.alerts import FAILURES, QUEUE, WORKER, Alerts, alerts_from_environ
from app.tasks.models import TaskStatus
from app.worker import Worker

URLS = {name: f"https://ping.example/{name}" for name in (WORKER, FAILURES, QUEUE)}
TENANT = uuid4()


class Rig:
    def __init__(self, urls: dict[str, str] | None = None) -> None:
        self.now = 1000.0
        self.sent: list[tuple[str, str]] = []
        self.alerts = Alerts(
            URLS if urls is None else urls,
            clock=lambda: self.now,
            send=lambda url, body: self.sent.append((url.rsplit("example/")[1], body)),
        )

    def take(self) -> list[tuple[str, str]]:
        sent, self.sent = self.sent, []
        return sent

    def names(self) -> list[str]:
        return [name for name, _ in self.take()]


def ran(outcome: str, code: str | None = None) -> TenantResult:
    return TenantResult(TENANT, "ran", reports=[RunReport(outcome, uuid4(), 1, error_code=code)])


class Tasks:
    """The three questions the queue check asks."""

    def __init__(
        self, *minutes: float, suspended: bool = False, stopped: bool = False, broken: bool = False
    ) -> None:
        self.minutes, self.suspended, self.stopped, self.broken = (
            minutes,
            suspended,
            stopped,
            broken,
        )
        self.asked = 0

    def tenant_suspended(self, principal: Any) -> bool:
        self.asked += 1
        if self.broken:
            raise RuntimeError("down")
        return self.suspended

    def execution_stopped(self, principal: Any) -> bool:
        return self.stopped

    def list_tasks(self, principal: Any, **filters: Any) -> list[Any]:
        now = datetime.now(UTC)
        return [SimpleNamespace(updated_at=now - timedelta(minutes=m)) for m in self.minutes]


def look(rig: Rig, tasks: Tasks) -> None:
    rig.alerts.look(tasks, None)  # type: ignore[arg-type]


def test_a_healthy_worker_signals_at_most_once_a_minute() -> None:
    rig = Rig()
    rig.alerts.passed([])
    assert rig.names() == [WORKER, FAILURES, QUEUE]
    rig.now += 30
    rig.alerts.passed([])
    assert rig.names() == []
    rig.now += 31
    rig.alerts.passed([])
    assert rig.names() == [WORKER, FAILURES, QUEUE]


def test_a_failed_pass_alerts_at_once_then_at_most_once_a_minute_and_recovers() -> None:
    rig = Rig()
    rig.alerts.passed([])
    rig.take()
    rig.now += 2
    rig.alerts.pass_failed()
    rig.alerts.pass_failed()
    assert rig.names() == [f"{WORKER}/fail"]
    rig.now += 61
    rig.alerts.passed([])
    assert WORKER in rig.names()


def test_a_final_failure_alerts_at_once_and_clears_after_a_quiet_hour() -> None:
    rig = Rig()
    rig.alerts.passed([])
    rig.take()
    rig.now += 2
    rig.alerts.passed([ran("failed", "output_truncated"), ran("failed", "Jane <j@x.io>")])
    assert rig.take() == [(f"{FAILURES}/fail", "other=1 output_truncated=1")]
    rig.now += 3000
    rig.alerts.passed([])
    assert FAILURES not in rig.names()  # still within the hour: neither repeated nor cleared
    rig.now += 700
    rig.alerts.passed([])
    assert FAILURES in rig.names()


def test_failures_within_the_same_minute_are_counted_in_the_next_signal() -> None:
    rig = Rig()
    rig.alerts.passed([ran("failed", "a")])
    rig.take()
    rig.now += 5
    rig.alerts.passed([ran("failed", "b")])
    assert rig.take() == []
    rig.now += 60
    rig.alerts.passed([])
    assert (f"{FAILURES}/fail", "b=1") in rig.take()


def test_a_task_lost_in_a_crash_and_a_client_on_hold_alert() -> None:
    rig = Rig()
    rig.alerts.failed("lease_expired")  # reported by the recovery sweep, not by a run
    rig.alerts.passed([TenantResult(TENANT, "backoff", "database_unavailable")])
    assert (f"{FAILURES}/fail", "database_unavailable=1 lease_expired=1") in rig.take()


@pytest.mark.parametrize(
    "result",
    [
        ran("completed"),
        ran("retrying", "provider_timeout"),
        ran("awaiting_approval"),
        ran("failed", "approval_rejected"),  # a person's decision, not a fault
        ran("failed", "approval_expired"),
        TenantResult(TENANT, "backoff", "resting"),  # already reported when the hold began
        TenantResult(TENANT, "skipped", "membership_inactive"),  # a suspended client
    ],
)
def test_normal_outcomes_do_not_alert(result: TenantResult) -> None:
    rig = Rig()
    rig.alerts.passed([result])
    assert rig.names() == [WORKER, FAILURES, QUEUE]


def test_a_long_wait_or_a_full_queue_alerts_and_clears() -> None:
    for tasks in (Tasks(1, 11), Tasks(*[0.1] * 200)):
        rig = Rig()
        look(rig, tasks)
        rig.alerts.passed([])
        assert f"{QUEUE}/fail" in rig.names()
        rig.now += 61
        look(rig, Tasks(1))
        rig.alerts.passed([])
        assert QUEUE in rig.names()


def test_a_deliberate_stop_is_not_a_queue_alert_and_a_failed_look_never_raises() -> None:
    for tasks in (Tasks(60, suspended=True), Tasks(60, stopped=True), Tasks(60, broken=True)):
        rig = Rig()
        look(rig, tasks)
        rig.alerts.passed([])
        assert QUEUE in rig.names()


def test_the_queue_is_read_only_when_a_signal_is_due_and_wanted() -> None:
    rig, tasks = Rig(), Tasks()
    rig.alerts.passed([])
    look(rig, tasks)
    assert tasks.asked == 0
    look(Rig(urls={}), tasks)
    assert tasks.asked == 0


def test_nothing_is_sent_without_an_address() -> None:
    rig = Rig(urls={})
    rig.alerts.failed("x")
    rig.alerts.passed([ran("failed", "x")])
    rig.alerts.pass_failed()
    assert rig.sent == []


def test_a_broken_alert_service_never_stops_the_worker(caplog: pytest.LogCaptureFixture) -> None:
    def refuse(url: str, body: str) -> None:
        raise OSError(url)

    with caplog.at_level(logging.DEBUG):
        Alerts(URLS, send=refuse).passed([])
    assert "alert signal not delivered" in caplog.text and "ping.example" not in caplog.text


def test_the_real_sender_posts_the_text_and_logs_no_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    got: list[tuple[str, bytes]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - the library's name
            got.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    with caplog.at_level(logging.DEBUG):
        Alerts({FAILURES: f"http://127.0.0.1:{server.server_port}/secret-id"}).passed(
            [ran("failed", "boom")]
        )
    server.server_close()
    assert got == [("/secret-id/fail", b"boom=1")] and "secret-id" not in caplog.text


@pytest.mark.parametrize(
    "bad", ["http://x.example/a", "not a url", "https://", "https://x.example/a?k=1"]
)
def test_a_bad_address_is_refused_naming_the_variable_only(bad: str) -> None:
    with pytest.raises(DatabaseConfigError) as raised:
        alerts_from_environ({"NEXORO_ALERT_QUEUE_URL": bad})
    assert "NEXORO_ALERT_QUEUE_URL" in str(raised.value) and bad not in str(raised.value)


def test_the_worker_reports_each_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig()

    class Dispatcher:
        script: list[Any] = [[ran("failed", "x")], RuntimeError("boom")]

        def run_pass(self, should_stop: Any) -> Any:
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step

    class Inbound:
        def run_pass(self, should_stop: Any) -> Any:
            raise RuntimeError("boom")

    worker = Worker(Dispatcher(), 0.01, inbound=Inbound(), alerts=rig.alerts)  # type: ignore[arg-type]
    worker.run_once()
    assert rig.take() == [
        (WORKER, ""),
        (f"{FAILURES}/fail", "inbound_pass_failed=1 x=1"),
        (QUEUE, ""),
    ]
    worker.run_once()
    assert rig.names() == [f"{WORKER}/fail"]


def test_the_real_worker_is_wired_to_its_alerts(caplog: pytest.LogCaptureFixture) -> None:
    from app.execution.runtime import build_runtime
    from tests.test_worker_runtime import unreachable_engine, wiring_env

    env = wiring_env(NEXORO_ALERT_FAILURES_URL="https://ping.example/secret-id")
    with caplog.at_level("INFO"):
        built = build_runtime(env, unreachable_engine())
    assert "alerts on: failures" in caplog.text and "secret-id" not in caplog.text
    assert built.alerts is not None and built.dispatcher._look is not None
    sent: list[tuple[str, str]] = []
    built.alerts._send = lambda url, body: sent.append((url, body))
    lost = SimpleNamespace(
        status=TaskStatus.FAILED, error_code="lease_expired", conversation_id=None
    )
    built.dispatcher._runner._tasks._notify_failed(None, [lost])  # type: ignore[arg-type, list-item]
    built.alerts.passed([])
    assert sent == [("https://ping.example/secret-id/fail", "lease_expired=1")]


def test_the_queue_is_read_before_the_client_s_tasks_run() -> None:
    from tests.rbac_support import TENANT_A
    from tests.test_connectors import OWNER
    from tests.test_dispatcher import SVC_A, World

    world = World()
    world.task(OWNER, world.a)
    repo = world.rig.tasks._repo
    rig = Rig()
    dispatcher = world.dispatcher(
        [Target(TENANT_A, SVC_A)], look=lambda principal: rig.alerts.look(repo, principal)
    )
    seen: list[int] = []
    run_once = world.runner.run_once

    def spy(*args: Any) -> Any:
        seen.append(rig.alerts._queued)
        return run_once(*args)

    world.runner.run_once = spy  # type: ignore[assignment, method-assign]
    dispatcher.run_pass()
    assert seen[0] == 1
