# ruff: noqa: T201 - a command-line tool
"""The read-only login of the automatic backups (S8-T10), staging only.

    python -m tools.backup_login new
    python -m tools.backup_login check --pg-bin <dir>

``new`` connects to nothing. It makes a password, shows it ONCE for the password manager, and prints
the SQL for the Supabase SQL editor. The SQL holds a one-way form of the password, not the password.
``check`` signs in to staging as that login (password at a hidden prompt), proves it can write
nowhere, makes one full copy in a temporary folder and deletes it.
"""

import argparse
import secrets
import sys
import tempfile
from getpass import getpass
from pathlib import Path

import psycopg

from app.backup.copying import Connection, DrillError, dump
from app.backup.job import LOGIN, PASSWORD
from app.core.env_files import BACKEND_DIR
from app.db.errors import StagingIsolationError
from app.db.guard import require_staging_database
from app.db.inspection import connection_kwargs
from app.db.scram import scram_sha256_verifier

# everything this login could change: tables, new objects, or more rights for itself
CAN_CHANGE = """
SELECT 'table ' || c.oid::regclass::text FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND (n.nspname LIKE 'nexoro%' OR n.nspname IN ('auth', 'storage', 'public'))
  AND (has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
       OR has_any_column_privilege(c.oid, 'INSERT, UPDATE'))
UNION ALL
SELECT 'schema ' || nspname FROM pg_namespace
WHERE (nspname LIKE 'nexoro%' OR nspname IN ('auth', 'storage', 'public'))
  AND has_schema_privilege(oid, 'CREATE')
UNION ALL
SELECT 'role ' || rolname FROM pg_roles
WHERE rolname = current_user AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication)
UNION ALL
SELECT 'member of ' || roleid::regrole::text FROM pg_auth_members
WHERE member = current_user::regrole AND roleid <> 'pg_read_all_data'::regrole
ORDER BY 1
"""


def statements(password: str) -> str:
    return (
        f"CREATE ROLE {LOGIN} LOGIN BYPASSRLS CONNECTION LIMIT 3 "
        f"PASSWORD '{scram_sha256_verifier(password).get_secret_value()}';\n"
        f"GRANT pg_read_all_data TO {LOGIN};"
    )


def check(connection: Connection, pg_bin: Path) -> bool:
    with psycopg.connect(**connection) as conn:
        conn.read_only = True
        can_change = [str(row[0]) for row in conn.execute(CAN_CHANGE.encode()).fetchall()]
    if can_change:
        print(f"FAIL: this login can change: {', '.join(can_change[:10])}")
        return False
    print("it can change nothing")
    with tempfile.TemporaryDirectory(prefix="nexoro-backup-") as folder:
        size = dump(connection, pg_bin, Path(folder))
    print(f"PASS: one full copy made, {size} bytes, and deleted")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="S8-T10 backup login")
    parser.add_argument("step", choices=("new", "check"))
    parser.add_argument("--pg-bin", type=Path)
    args = parser.parse_args()
    if args.step == "new":
        password = secrets.token_urlsafe(32)
        print(f"Password ({PASSWORD}; password manager only, shown once):\n{password}\n")
        print(f"SQL for the staging SQL editor:\n{statements(password)}")
        return 0
    if not args.pg_bin:
        parser.error("--pg-bin is required")
    try:
        settings = require_staging_database()
        connection = {
            **connection_kwargs(settings, BACKEND_DIR),
            "user": f"{LOGIN}.{settings.supabase_project_ref}",
            "password": getpass(f"Password of {LOGIN} (hidden): "),
        }
        return 0 if check(connection, args.pg_bin) else 1
    except (DrillError, StagingIsolationError) as refused:
        print(f"STOPPED: {refused}")
    except psycopg.Error as error:
        wrong = "password authentication failed" in str(error)
        why = "wrong password" if wrong else error.sqlstate or type(error).__name__
        print(f"STOPPED: database error: {why}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
