"""T9: the fail-closed DDL-hook gate run inside every mutating bootstrap/migration transaction.

``DECISIONS.md`` (Conditions before Stage 1.2 can be approved) requires that, immediately before DDL
is applied, the event triggers and ``public.rls_auto_enable`` are re-checked against reviewed
approval records. Before this module that was procedure only: nothing in ``apply`` stopped a run
whose hooks had changed, or had never been approved.

How it works. ``hook_gate_refusal`` runs the SAME read-only evaluation as
``python -m app.db.inspection event-triggers`` (``inspection.inspect_event_triggers``: fixed
SELECTs, the same evaluators, approvals only from valid ``DECISIONS.md`` records) on the SAME
connection and inside the SAME transaction that is about to run the DDL, after the runner's own
pre-checks and before its first statement. It returns ``None`` only when the summary is OK. Any
other outcome returns a value-free refusal: the summary counts, a failed query (SQLSTATE only), or
"could not run". There is no flag, environment variable or parameter that waives it, and nothing
here creates or edits an approval: while ``APPROVED_EVENT_TRIGGERS`` and friends are empty the
summary is BLOCKED, so the gate refuses.

Limits (stated, not hidden): the checks are fingerprints and role-authority comparisons (see the
inspection's assurance limits); they run in the apply transaction's own isolation level, so a
concurrent change surfaces as UNKNOWN rather than as agreement; and they cannot see what a
Supabase-managed hook does beyond its definition text.
"""

from typing import Any

import psycopg
from sqlalchemy.engine import Connection

from app.db.approval_records import PolicyEnv
from app.db.inspection import ReadOnlySession, inspect_event_triggers
from app.db.inspection_checks import DDL_HOOKS_SECTION, Unavailable
from app.db.inspection_sql import Q_SESSION

REFUSAL_PREFIX = "Refusing (T9 DDL-hook gate): "


class _TransactionSession(ReadOnlySession):
    """The inspection's query interface on the apply transaction's connection.

    Inherits the fixed-query allow-list and the savepoint-per-query behaviour: only the exact
    ``inspection_sql`` constants can run, and a refused query becomes ``Unavailable`` (UNKNOWN)
    without aborting the apply transaction. It does NOT claim the transaction is read-only.
    """

    def load_info(self) -> bool:
        rows = self.query(Q_SESSION)
        if isinstance(rows, Unavailable) or len(rows) != 1:
            return False
        self.info = dict(rows[0])
        return True


def _driver_connection(conn: Connection) -> Any | None:
    """The DBAPI (psycopg) connection of the SQLAlchemy connection, or None if unavailable."""
    return getattr(getattr(conn, "connection", None), "driver_connection", None)


def hook_gate_refusal(conn: Connection, env: PolicyEnv = "test") -> str | None:
    """None if the hook re-check passes; otherwise a value-free reason the caller must raise."""
    raw = _driver_connection(conn)
    if raw is None or not hasattr(raw, "cursor"):
        return REFUSAL_PREFIX + "the re-check could not run (no driver connection)"
    failure: str | None = None
    findings = []
    try:
        session = _TransactionSession(raw)
        if not session.load_info():
            return REFUSAL_PREFIX + "the re-check could not read the session"
        findings = inspect_event_triggers(session, env)
    except psycopg.Error as exc:
        failure = f"the re-check failed (sqlstate={exc.sqlstate or type(exc).__name__})"
    except Exception as exc:  # noqa: BLE001 - fail closed: any crash is a refusal, class name only
        failure = f"the re-check crashed ({type(exc).__name__})"
    if failure is not None:  # returned outside the except block: no driver text in the chain
        return REFUSAL_PREFIX + failure
    summary = [f for f in findings if f.section == DDL_HOOKS_SECTION]
    if len(summary) != 1:
        return REFUSAL_PREFIX + "the re-check returned no single summary"
    if summary[0].status != "OK":
        return REFUSAL_PREFIX + summary[0].detail
    return None
