# ruff: noqa: S603, S608, T201, E501 - fixed argument lists to local PostgreSQL tools; names come from catalogs
"""S8-T08 restore drill: restore a pg_dump of a hosted Nexoro database into a THROWAWAY local PostgreSQL.

Nothing here can reach a hosted database: it starts a new cluster in a temporary directory on 127.0.0.1 (the
integration-test harness), creates the Nexoro roles with the repository's own bootstrap, restores the dump,
runs ``restore_fingerprint.sql`` and compares it line by line with the fingerprint saved from the hosted side.

Usage (from ``backend/``, ``PYTHONPATH=.``):
    python -m tools.restore_drill --dump C:\\path\\staging.dump --pg-bin C:\\path\\pgsql\\bin --staging-fingerprint fp.txt

``fp.txt`` holds one ``section|item|value`` line per row of the fingerprint run on the hosted database.

Known difference on purpose: a dump of a Supabase database contains ``ALTER COLUMN ... SET (pg_attver=N)`` lines that
stock PostgreSQL rejects; they are removed here (and counted) before the restore is applied.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

from tests.pg_support import Cluster, _exe

_PG_ATTVER = re.compile(rb"^ALTER TABLE ONLY \S+ ALTER COLUMN \S+ SET \(pg_attver=\d+\);\n", re.M)
_FINGERPRINT = Path(__file__).parents[1] / "app/backup/restore_fingerprint.sql"


def _read_expected(path: Path) -> dict[tuple[str, str], str]:
    expected: dict[tuple[str, str], str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            section, item, value = line.split("|", 2)
            expected[(section, item)] = value
    return expected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--staging-fingerprint", type=Path, required=True)
    args = parser.parse_args()
    expected = _read_expected(args.staging_fingerprint)
    fingerprint = _FINGERPRINT.read_text(encoding="utf-8")

    cluster = Cluster(args.pg_bin)
    try:
        cluster.start()
        cluster.bootstrap()  # the roles and schemas, as on a new project; no migrations
        plain = subprocess.run(
            [_exe(args.pg_bin, "pg_restore"), "--clean", "--if-exists", "-f", "-", str(args.dump)],
            check=True, capture_output=True,
        ).stdout.replace(b"\r\n", b"\n")  # fmt: skip
        script, stripped = _PG_ATTVER.subn(b"", plain)
        print(f"pg_attver lines removed: {stripped}; any left: {b'pg_attver' in script}")
        run = subprocess.run(
            [_exe(args.pg_bin, "psql"), "-h", "127.0.0.1", "-p", str(cluster.port), "-U", "postgres",
             "-d", cluster.dbname, "-X", "-q", "-f", "-"],
            input=script, capture_output=True,
        )  # fmt: skip
        errors = [ln for ln in run.stderr.decode("utf-8", "replace").splitlines() if "ERROR" in ln]
        print(f"psql exit {run.returncode}; ERROR lines: {len(errors)}")
        for line in errors[:20]:
            print("  ", line[:200])
        with cluster.admin() as conn:
            conn.execute(
                "set timezone to 'UTC'"
            )  # timestamps print in the session zone; the hosted run used UTC
            rows = {(a, b): v for a, b, v in conn.execute(fingerprint).fetchall()}
    finally:
        cluster.stop()

    differ = [(k, v, rows.get(k)) for k, v in expected.items() if rows.get(k) != v]
    print(
        f"compared {len(expected)} fingerprint lines: {len(expected) - len(differ)} match, {len(differ)} differ"
    )
    for key, hosted, restored in differ:
        print(f"  DIFF {key}: hosted {hosted} restored {restored}")
    return 0 if not errors and not differ else 1


if __name__ == "__main__":
    sys.exit(main())
