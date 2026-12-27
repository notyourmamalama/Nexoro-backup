# ruff: noqa: S608, T201 - names are constants
"""S8-T08 step 1: copy staging into a NEW, EMPTY Supabase project and prove the copy is complete.

    python -m tools.restore_hosted dump    --pg-bin <dir> --out <folder outside the repository>
    python -m tools.restore_hosted restore --pg-bin <dir> --out <folder> --ref <new> --host <pooler>
    python -m tools.restore_hosted sign-in --ref <new> --host <pooler>

``dump`` only reads staging (``backend/.env.staging``). It saves the nexoro* schemas, the sign-in
accounts (``auth.users`` and ``auth.identities``: never sessions or tokens) and a fingerprint.
``restore`` writes to the new project only. It refuses the staging, dev, test and production
projects and any project that already holds Nexoro data or accounts. Passwords are
asked at hidden prompts.

The folder then holds password hashes, email addresses and signing keys: delete it after the drill.
"""

import argparse
import re
import sys
import time
from collections.abc import Callable
from getpass import getpass
from pathlib import Path
from typing import Any

import httpx
import psycopg

from app.backup.copying import Connection, DrillError, dump, fingerprint, run_tool
from app.core.env_files import BACKEND_DIR
from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.bootstrap_sql import render_bootstrap
from app.db.guard import (
    KNOWN_OTHER_PROJECT_REFS,
    KNOWN_PRODUCTION_PROJECT_REFS,
    KNOWN_STAGING_PROJECT_REFS,
    require_staging_database,
)
from app.db.inspection import connection_kwargs
from app.db.names import APP_ROLE, OWNER_ROLES
from app.db.scram import scram_sha256_verifier

_ATTVER = re.compile(rb"^ALTER TABLE ONLY \S+ ALTER COLUMN \S+ SET \(pg_attver=\d+\);\r?\n", re.M)
_SCHEMA = re.compile(
    rb"^(CREATE SCHEMA nexoro\w*|ALTER SCHEMA nexoro\w* OWNER TO nexoro\w+);\r?\n", re.M
)


def _prepare(conn: psycopg.Connection[Any]) -> None:
    """The Nexoro roles and schemas on an empty project. ``nexoro_app`` gets no password, so nothing
    can sign in to the copy as the application."""
    config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "10"})
    statements = render_bootstrap(config, scram_sha256_verifier("unused-" + "x" * 40))
    for statement in statements:
        if "password" not in statement.label:
            conn.execute(statement.sql.encode())


def restore_script(pg_bin: Path, out: Path, *, strip_attver: bool = False) -> bytes:
    """Everything to load, as one script. The schemas already exist (``_prepare``), so their CREATE
    lines go. No ``--clean``: Supabase refuses DROP POLICY IF EXISTS when the table is missing."""
    script = run_tool(pg_bin, "pg_restore", {}, "-f", "-", str(out / "nexoro.dump"))
    script = _SCHEMA.sub(b"", script)
    lines = len(_ATTVER.findall(script))
    if strip_attver:
        script = _ATTVER.sub(b"", script)
    print(f"pg_attver lines: {lines}, {'removed' if strip_attver else 'kept'}")
    return script + b"\n" + (out / "accounts.sql").read_bytes()


def restore(target: Connection, pg_bin: Path, out: Path, *, strip_attver: bool = False) -> bool:
    started = time.monotonic()
    owners = ", ".join(OWNER_ROLES)
    with psycopg.connect(**target) as conn:
        state = conn.execute(
            "SELECT to_regclass('nexoro.tasks') IS NOT NULL, to_regrole('nexoro_app') IS NOT NULL, "
            "(SELECT count(*) FROM auth.users)"
        ).fetchone()
        if state is None or state[0] or state[2]:
            raise DrillError("refused: the target already holds Nexoro data or accounts")
        if not state[1]:
            _prepare(conn)
        # hosted ``postgres`` is no superuser: it may create objects for the owners only while it
        # inherits their rights. Taken back below.
        conn.execute(f"GRANT {owners} TO postgres WITH INHERIT TRUE, SET TRUE".encode())
    script = restore_script(pg_bin, out, strip_attver=strip_attver)
    # one transaction (-1): after any error nothing is loaded and the step can be run again
    psql = ("-X", "-q", "-1", "-v", "ON_ERROR_STOP=1", "-f", "-")
    run_tool(pg_bin, "psql", target, *psql, input=script)
    with psycopg.connect(**target) as conn:
        conn.execute(f"GRANT {owners} TO postgres WITH INHERIT FALSE, SET TRUE".encode())
    print(f"restored in {time.monotonic() - started:.0f} s")
    same = compare((out / "fingerprint.txt").read_text(encoding="utf-8"), fingerprint(target))
    return isolated(target) and same


def compare(source: str, target: str) -> bool:
    def table(text: str) -> dict[str, str]:
        rows = (line.rsplit("|", 1) for line in text.splitlines())
        return {key: value for key, value in rows if not key.startswith("z_")}

    want, got = table(source), table(target)
    differ = sorted(key for key in want.keys() | got.keys() if want.get(key) != got.get(key))
    print(f"compared {len(want)} lines: {len(differ)} differ")
    for key in differ:
        print(f"  DIFFERENT {key}: source {want.get(key)}, copy {got.get(key)}")
    return not differ


def isolated(target: Connection) -> bool:
    """As the application with no client selected: no task is visible, the user list is refused."""
    with psycopg.connect(**target) as conn:
        conn.execute(f"GRANT {APP_ROLE} TO postgres WITH INHERIT FALSE, SET TRUE".encode())
        conn.execute(f"SET LOCAL ROLE {APP_ROLE}".encode())
        found = conn.execute("SELECT count(*) FROM nexoro.tasks").fetchone()
        try:
            conn.execute("SELECT 1 FROM nexoro.users LIMIT 1")
            refused = False
        except psycopg.errors.InsufficientPrivilege:
            refused = True
        conn.rollback()  # the grant above never lands
    ok = found == (0,) and refused
    print(f"clients kept apart: {'yes' if ok else 'NO'}")
    return ok


def sign_in(
    target: Connection, url: str, key: str, email: str, password: str,
    post: Callable[..., httpx.Response] = httpx.post,
) -> bool:  # fmt: skip
    """A real password sign-in on the copy, matched to that person's Nexoro memberships."""
    reply = post(
        f"{url}/auth/v1/token?grant_type=password",
        headers={"apikey": key},
        json={"email": email, "password": password},
        timeout=30,
    )
    if reply.status_code != 200:
        # the code alone (such as invalid_credentials): the message could quote what was typed
        code = re.search(r'"error_code":\s*"(\w+)"', reply.text)
        print(f"sign-in refused: HTTP {reply.status_code} {code[1] if code else ''}")
        return False
    print("signed in on the copy")
    with psycopg.connect(**target) as conn:
        found = conn.execute(
            "SELECT count(*) FROM nexoro.memberships WHERE user_id = %s",
            [reply.json()["user"]["id"]],
        ).fetchone()
    count = found[0] if found else 0
    print(f"that person belongs to {count} client(s) in the copy")
    return count > 0


def hosted_target(ref: str, host: str) -> Connection:
    known = {*KNOWN_OTHER_PROJECT_REFS, *KNOWN_STAGING_PROJECT_REFS, *KNOWN_PRODUCTION_PROJECT_REFS}
    if ref in known:
        raise DrillError("refused: that is an existing Nexoro project, not the new empty one")
    if not re.fullmatch(r"[a-z]{20}", ref) or not re.fullmatch(
        r"[a-z0-9-]+\.pooler\.supabase\.com", host
    ):
        raise DrillError("give the new project's 20-letter ref and its session pooler host")
    staging = require_staging_database()
    if staging.supabase_project_ref == ref:
        raise DrillError("refused: that is the staging project")
    return {
        **connection_kwargs(staging, BACKEND_DIR),  # the same verified TLS settings
        "host": host,
        "port": 5432,
        "dbname": "postgres",
        "user": f"postgres.{ref}",
        "password": getpass("Database password of the NEW project (hidden): "),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="S8-T08 hosted restore drill")
    parser.add_argument("step", choices=("dump", "restore", "sign-in"))
    parser.add_argument("--pg-bin", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ref", default="")
    parser.add_argument("--host", default="")
    parser.add_argument("--strip-attver", action="store_true")
    args = parser.parse_args()
    if args.step != "sign-in" and not (args.pg_bin and args.out):
        parser.error("--pg-bin and --out are required")
    try:
        if args.step == "dump":
            source = connection_kwargs(require_staging_database(), BACKEND_DIR)
            print(f"copied: {dump(source, args.pg_bin, args.out)} bytes with the sign-in accounts")
            return 0
        target = hosted_target(args.ref, args.host)
        if args.step == "restore":
            return (
                0 if restore(target, args.pg_bin, args.out, strip_attver=args.strip_attver) else 1
            )
        key = getpass("Publishable (anon) key of the NEW project (hidden): ")
        email = input("Email of a staging test user: ")
        password = getpass("That user's password (hidden): ")
        url = f"https://{args.ref}.supabase.co"
        return 0 if sign_in(target, url, key, email, password) else 1
    except DrillError as refused:
        print(f"STOPPED: {refused}")
    except psycopg.Error as error:
        wrong = "password authentication failed" in str(error)
        why = "wrong database password" if wrong else error.sqlstate or type(error).__name__
        print(f"STOPPED: database error: {why}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
