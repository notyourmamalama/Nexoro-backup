# ruff: noqa: S603, S608 - fixed argument lists to PostgreSQL tools; names are constants
"""One complete copy of Nexoro's data and the sign-in accounts, all from one single moment.

Used by the backup job (``app.backup.job``) and by hand (``tools.restore_hosted``). It only reads.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import psycopg

from app.core.env_files import BACKEND_DIR

FINGERPRINT = Path(__file__).with_name("restore_fingerprint.sql")
AUTH_TABLES = ("auth.users", "auth.identities")  # never sessions or tokens
FILES = ("nexoro.dump", "accounts.sql", "fingerprint.txt")
_ENV = {
    "host": "PGHOST",
    "port": "PGPORT",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "dbname": "PGDATABASE",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "ssl_min_protocol_version": "PGSSLMINPROTOCOLVERSION",
    "gssencmode": "PGGSSENCMODE",
    "require_auth": "PGREQUIREAUTH",
    "connect_timeout": "PGCONNECT_TIMEOUT",
}
Connection = dict[str, Any]


class DrillError(Exception):
    """A refusal or a failed step, safe to print."""


def run_tool(pg_bin: Path, name: str, connection: Connection, *args: str, **kwargs: Any) -> bytes:
    """Run a PostgreSQL tool. The password travels in its environment, never on the command line."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    env |= {_ENV[k]: str(v) for k, v in connection.items() if k in _ENV}
    done = subprocess.run([str(pg_bin / name), *args], env=env, capture_output=True, **kwargs)
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").splitlines()
        # an error's CONTEXT and DETAIL lines can quote a row, so only the message lines are shown
        shown = [ln[:300] for ln in lines if re.search(r"error:|ERROR:|FATAL:", ln)][:5]
        raise DrillError(f"{name} failed: " + (" | ".join(shown) or f"exit {done.returncode}"))
    return bytes(done.stdout)


def fingerprint(connection: Connection) -> str:
    with psycopg.connect(**connection) as conn:
        conn.read_only = True
        return _fingerprint(conn)


def _fingerprint(conn: psycopg.Connection[Any]) -> str:
    conn.execute("SET LOCAL timezone TO 'UTC'")  # rows print timestamps in the session's zone
    rows = conn.execute(FINGERPRINT.read_bytes()).fetchall()
    for table in AUTH_TABLES:
        found = conn.execute(f"SELECT count(*) FROM {table}".encode()).fetchone()
        rows.append(("l_accounts", table, str(found[0] if found else None)))
    return "\n".join("|".join(str(part) for part in row) for row in rows)


def dump(source: Connection, pg_bin: Path, out: Path) -> int:
    """Write the three ``FILES`` to ``out`` and return their size in bytes. People may keep working
    meanwhile: every part reads the same database snapshot, held open by this connection."""
    if out.resolve().is_relative_to(BACKEND_DIR.parent.resolve()):
        raise DrillError("choose a folder outside the repository: the dump holds secrets")
    out.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(**source) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        counted = conn.execute(
            "SELECT (SELECT count(*) FROM nexoro.tenants), (SELECT count(*) FROM auth.users), "
            "pg_export_snapshot()"
        ).fetchone()
        if counted is None or not counted[0] or not counted[1]:
            raise DrillError("refused: no client or no sign-in account is visible to this login")
        same = ("--snapshot", str(counted[2]))
        # pictures live 14 days and a copy for a month: the copy must not keep them longer (S7-T05)
        rows = ("--exclude-table-data", "nexoro.task_pictures")
        run_tool(
            pg_bin, "pg_dump", source, *same, "-Fc", "-n", "nexoro*", *rows,
            "-f", str(out / FILES[0]),
        )  # fmt: skip
        tables = [part for table in AUTH_TABLES for part in ("-t", table)]
        run_tool(
            pg_bin, "pg_dump", source, *same, "--data-only", *tables, "-f", str(out / FILES[1])
        )
        (out / FILES[2]).write_text(_fingerprint(conn), encoding="utf-8")
    return sum((out / name).stat().st_size for name in FILES)
