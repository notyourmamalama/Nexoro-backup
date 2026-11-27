"""Migration-registry verification: run whenever ``REVISIONS`` or migration registration changes.

    $env:NEXORO_IT_PG_BIN = "<dir with initdb, pg_ctl, postgres>"   # disposable local PG 17
    python tools/registry_check.py

It runs exactly the tests marked ``registry`` (``pytest -m registry``): the offline registry,
runner and alembic-config tests, the head pins, and the real-PostgreSQL catalog tests that apply the
whole chain, check forced RLS, grants and policies, and roll back and re-apply. It FAILS if any
of them was skipped, so a missing local PostgreSQL can never read as a pass. No database other
than the disposable local one is touched; it never reads ``backend/.env*``.
"""

import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def main() -> int:
    run = subprocess.run(  # noqa: S603 - fixed interpreter and arguments, no shell
        [sys.executable, "-m", "pytest", "-m", "registry", "-q", "-p", "no:cacheprovider", "-rs"],
        cwd=BACKEND, capture_output=True, text=True,
    )  # fmt: skip
    print(run.stdout + run.stderr)
    skipped = re.search(r"(\d+) skipped", run.stdout)
    if run.returncode == 0 and skipped:
        print(f"FAIL: {skipped.group(1)} registry test(s) skipped; set NEXORO_IT_PG_BIN")
        return 1
    return run.returncode


if __name__ == "__main__":
    raise SystemExit(main())
