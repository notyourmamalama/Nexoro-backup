"""The worker process: ``python -m app.worker`` (``--check`` for a readiness probe, ``--once`` for a
single pass). The only place that reads ``os.environ`` and installs signal handlers.

It loops over the existing ``Dispatcher``: claim (``SKIP LOCKED``, so two workers never run the same
task), run through the existing ``TaskRunner``, persist status and usage there. It adds only the
loop, the pacing and a graceful stop: SIGTERM or SIGINT sets a flag, the run in progress finishes
(its claim is released or completed normally) and the process exits 0. Nothing dies mid-write."""

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable, Sequence
from types import FrameType

from app.comms.worker import InboundWorker
from app.core.security.redaction import install_redaction
from app.execution.dispatcher import Dispatcher
from app.execution.runtime import Runtime, runtime_from_environ
from app.monitoring.alerts import Alerts

logger = logging.getLogger("nexoro.worker")
WATCH_SECONDS = 5.0  # between two looks for machines that must go


class Worker:
    def __init__(
        self,
        dispatcher: Dispatcher,
        poll_seconds: float,
        stop: threading.Event | None = None,
        inbound: InboundWorker | None = None,
        alerts: Alerts | None = None,
        watch: Callable[[], object] | None = None,
    ) -> None:
        self._watch = watch
        self._dispatcher = dispatcher
        self._inbound = inbound
        self._poll = poll_seconds
        self._alerts = alerts or Alerts({})
        self.stop_event = stop or threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    def run_once(self) -> bool:
        """One pass; True when any task ran (so the next pass need not wait)."""
        try:
            results = self._dispatcher.run_pass(self.stop_event.is_set)
        except Exception:  # the dispatcher isolates tenants; this is the last line, no detail kept
            logger.warning("worker pass failed (details withheld)")
            self._alerts.pass_failed()
            return False
        for result in results:
            logger.info(
                "tenant=%s outcome=%s reason=%s runs=%d",
                result.tenant_id, result.outcome, result.reason, len(result.reports),
            )  # fmt: skip
        busy = any(r.outcome == "ran" for r in results)
        busy = self._inbound_pass() or busy
        self._alerts.passed(results)
        return busy

    def _inbound_pass(self) -> bool:
        """The inbound sweep: routes stored events (its own tenant isolation and backoff). True
        when it handled any event, so the next pass need not wait."""
        if self._inbound is None or self.stop_event.is_set():
            return False
        try:
            sweeps = self._inbound.run_pass(self.stop_event.is_set)
        except Exception:  # the worker isolates tenants; this is the last line, no detail kept
            logger.warning("inbound pass failed (details withheld)")
            self._alerts.failed("inbound_pass_failed")
            return False
        for sweep in sweeps:
            logger.info(
                "inbound tenant=%s outcome=%s reason=%s events=%d pulled=%d planned=%d",
                sweep.tenant_id, sweep.outcome, sweep.reason, len(sweep.results),
                sweep.pulled, sweep.planned,
            )  # fmt: skip
        return any(s.results or s.planned for s in sweeps)

    def _watching(self, watch: Callable[[], object]) -> None:
        while not self.stop_event.wait(WATCH_SECONDS):
            try:
                watch()
            except Exception:  # the next look tries again, no detail kept
                logger.warning("machine watch failed (details withheld)")

    def run(self) -> int:
        logger.info("worker started")
        if self._watch is not None:  # its own thread: a run can last minutes
            threading.Thread(
                target=self._watching, args=(self._watch,), name="machine-watch", daemon=True
            ).start()
        while not self.stop_event.is_set():
            busy = self.run_once()
            if not busy:
                self.stop_event.wait(self._poll)  # wakes at once on a stop request
        logger.info("worker stopped")
        return 0


def readiness(checks: dict[str, Callable[[], None]]) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for name, check in checks.items():
        try:
            check()
            out[name] = True
        except Exception:
            out[name] = False
    return out


def _install_signals(worker: Worker) -> None:
    def handler(signum: int, frame: FrameType | None) -> None:
        worker.stop()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):  # SIGBREAK exists on Windows only
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, handler)


def main(argv: Sequence[str] | None = None, runtime: Runtime | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument("--check", action="store_true", help="run the readiness checks and exit")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    install_redaction()
    try:
        built = runtime or runtime_from_environ()
    except Exception as error:  # configuration errors name variables, never values
        print(f"worker configuration refused: {error}", file=sys.stderr)  # noqa: T201
        return 2
    try:
        if args.check:
            results = readiness(built.checks)
            print(" ".join(f"{k}={'ok' if v else 'FAIL'}" for k, v in results.items()))  # noqa: T201
            return 0 if all(results.values()) else 1
        worker = Worker(
            built.dispatcher,
            built.poll_seconds,
            inbound=built.inbound,
            alerts=built.alerts,
            watch=built.watch,
        )
        if args.once:
            worker.run_once()
            return 0
        if built.screens is not None:
            try:
                built.screens.start()
            except OSError:
                print("worker: the screen view address is not free", file=sys.stderr)  # noqa: T201
                return 2
        _install_signals(worker)
        return worker.run()
    finally:
        built.close()


if __name__ == "__main__":
    sys.exit(main())
