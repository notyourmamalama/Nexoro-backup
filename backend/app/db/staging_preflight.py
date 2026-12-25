"""Read-only staging preflight: can ``bootstrap apply --env staging`` proceed?

    python -m app.db.staging_preflight

Connects once to the staging project named in ``backend/.env.staging`` (the strict staging guard,
session pooler, verify-full TLS, SCRAM) and reuses the test inspection's machinery unchanged:
``read_only_session`` (``BEGIN READ ONLY``, REPEATABLE READ, fixed allow-listed SELECTs, always
rolled back) and ``inspect_event_triggers`` (the evaluation the T9 DDL-hook gate runs inside every
apply). It creates, alters and drops nothing, and there is no flag that changes
that. ``app.db.inspection`` itself stays test-only.

Output: server version and major, event triggers and ``public.rls_auto_enable`` as reviewed
fingerprints (never function text), the bootstrap preconditions, and the hook-gate summary. No host,
project ref, credential or driver text is printed. It never records an approval: a BLOCKED hook
summary is a decision for the owner and ``docs/DECISIONS.md``.
"""

import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg

from app.core.env_files import BACKEND_DIR, EnvFileMissingError
from app.db.errors import DatabaseConfigError, StagingIsolationError
from app.db.guard import require_staging_database
from app.db.inspection import (
    Connect,
    InspectionError,
    _quiet_driver_logs,
    connection_kwargs,
    format_finding,
    inspect_event_triggers,
    read_only_session,
)
from app.db.inspection_checks import (
    Finding,
    evaluate_bootstrap_preconditions,
    evaluate_session,
    exit_status,
)
from app.db.inspection_sql import Q_EXISTING_ROLES, Q_EXISTING_SCHEMAS
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, BOOTSTRAP_ROLE, SUPABASE_API_ROLES
from app.db.tls_probe import check_probe_environment


def run(*, backend_dir: Path | None = None, connect: Connect | None = None) -> list[Finding]:
    check_probe_environment()  # before configuration is read or any connection is opened
    bdir = backend_dir or BACKEND_DIR
    settings = require_staging_database(bdir)
    failure: str | None = None
    findings: list[Finding] = []
    try:
        with (
            _quiet_driver_logs(),
            read_only_session(connect or psycopg.connect, connection_kwargs(settings, bdir)) as s,
        ):
            findings += evaluate_session(s.info, s.ssl_in_use)
            findings += evaluate_bootstrap_preconditions(
                s.info.get("server_version_num"),
                s.query(
                    Q_EXISTING_ROLES, ([*ALL_NEXORO_ROLES, BOOTSTRAP_ROLE, *SUPABASE_API_ROLES],)
                ),
                s.query(Q_EXISTING_SCHEMAS, (list(ALL_NEXORO_SCHEMAS),)),
            )
            findings += inspect_event_triggers(s, "staging")
    except psycopg.Error as exc:
        failure = exc.sqlstate or type(exc).__name__
    if failure is not None:
        raise InspectionError(f"Preflight failed ({failure}); the transaction was rolled back")
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    if list(argv if argv is not None else sys.argv[1:]):
        print("ERROR: no arguments are accepted")
        return 2
    try:
        findings = run()
    except (
        InspectionError,
        DatabaseConfigError,
        StagingIsolationError,
        EnvFileMissingError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    for finding in findings:
        print(format_finding(finding))
    code = exit_status(findings)
    print(f"Staging preflight finished: {'no' if code == 0 else 'some'} items need review.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
