# ruff: noqa: E501, S608
# E501/S608: the catalog SQL is fixed constant text (no input), moved verbatim from the golden test.
"""Read-only catalog check: does a migrated database equal the reviewed golden snapshot?

    python -m app.db.catalog_check --env test|staging [--golden PATH]

Runs the nine fixed catalog queries of ``tests/test_pg_catalog_golden.py`` (now shared from here) and
one version-row query inside ONE read-only transaction (``read_only_transaction``: the server refuses
any write), through the same guard and connection path as ``app.db.bootstrap verify``. It compares
the result with ``tests/golden/nexoro_catalog.json`` and checks that ``nexoro_migrations.alembic_version``
holds exactly the head revision.

Exit status: 0 everything matches; 1 a difference or a wrong or missing version row; 2 refused or
failed. Output is names, counts and the first few differences: catalog metadata only, never a
credential or application data. It proves the CATALOG (relations, constraints, grants, policies,
functions, triggers, indexes) and the version row; it does not exercise any login or any row.
"""

import argparse
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

from sqlalchemy.exc import SQLAlchemyError

from app.core.env_files import BACKEND_DIR, EnvFileAmbiguousError, EnvFileMissingError, EnvKind
from app.db.bootstrap import (
    BootstrapError,
    _engine_kwargs,
    _sqlstate,
    authorize,
    load_context,
    quiet_driver_logs,
)
from app.db.engine import create_admin_engine, read_only_transaction
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.migrate import HEAD

GOLDEN: Final = BACKEND_DIR / "tests" / "golden" / "nexoro_catalog.json"
SHOWN: Final = 5  # differences printed per part
WIDTH: Final = 160  # characters printed per difference

_GRANTEE: Final = "CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END"

SNAPSHOT_SQL: Final[dict[str, str]] = {
    "relations": (
        "SELECT n.nspname || '.' || c.relname, c.relkind::text, pg_get_userbyid(c.relowner), "
        "c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname LIKE 'nexoro%%' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') ORDER BY 1"
    ),
    "table_grants": (
        f"SELECT n.nspname || '.' || c.relname, {_GRANTEE}, a.privilege_type, a.is_grantable "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(c.relacl) a "
        "WHERE n.nspname LIKE 'nexoro%%' AND a.grantee <> c.relowner ORDER BY 1, 2, 3"
    ),
    "column_grants": (
        f"SELECT n.nspname || '.' || c.relname, {_GRANTEE}, a.privilege_type, a.is_grantable, "
        "array_agg(att.attname ORDER BY att.attname) FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(att.attacl) a "
        "WHERE n.nspname LIKE 'nexoro%%' AND att.attnum > 0 AND NOT att.attisdropped AND a.grantee <> c.relowner "
        "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3"
    ),
    "policies": (
        "SELECT schemaname || '.' || tablename, policyname, permissive, roles::text, cmd, qual, with_check "
        "FROM pg_policies WHERE schemaname LIKE 'nexoro%%' ORDER BY 1, 2"
    ),
    "functions": (
        "SELECT n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', "
        "pg_get_userbyid(p.proowner), p.prosecdef, coalesce(p.proconfig::text, ''), "
        f"coalesce((SELECT string_agg({_GRANTEE}, ',' ORDER BY {_GRANTEE}) FROM aclexplode(p.proacl) a "
        "WHERE a.grantee <> p.proowner), '') FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname LIKE 'nexoro%%' ORDER BY 1"
    ),
    "triggers": (
        "SELECT n.nspname || '.' || c.relname, t.tgname, t.tgenabled::text, pg_get_triggerdef(t.oid) FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname LIKE 'nexoro%%' AND NOT t.tgisinternal ORDER BY 1, 2"
    ),
    "constraints": (
        "SELECT n.nspname || '.' || c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
        "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname LIKE 'nexoro%%' ORDER BY 1, 2"
    ),
    "indexes": (
        "SELECT schemaname || '.' || tablename, indexname, indexdef FROM pg_indexes "
        "WHERE schemaname LIKE 'nexoro%%' ORDER BY 1, 2"
    ),
    "schema_grants": (
        f"SELECT n.nspname, pg_get_userbyid(n.nspowner), {_GRANTEE}, a.privilege_type "
        "FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a "
        "WHERE n.nspname LIKE 'nexoro%%' AND a.grantee <> n.nspowner ORDER BY 1, 3, 4"
    ),
}

_VERSION_TABLE_SQL: Final = "SELECT to_regclass('nexoro_migrations.alembic_version')::text"
_VERSION_ROWS_SQL: Final = "SELECT version_num FROM nexoro_migrations.alembic_version ORDER BY 1"

Run = Callable[[str], list[tuple[Any, ...]]]


def build_snapshot(run: Run) -> dict[str, Any]:
    """The catalog snapshot, one list per part, in the golden file's JSON shape."""
    snap: dict[str, Any] = {name: [list(r) for r in run(sql)] for name, sql in SNAPSHOT_SQL.items()}
    snap["column_grants"] = [[*r[:4], list(r[4])] for r in snap["column_grants"]]
    return snap


def compare(snap: dict[str, Any], golden: dict[str, Any]) -> list[str]:
    """Differences as short lines; empty when the snapshot equals the golden file exactly."""
    lines: list[str] = []
    for part in sorted(set(snap) | set(golden)):
        if part not in snap or part not in golden:
            lines.append(f"{part}: present in only one of the database and the golden file")
            continue
        have = sorted(json.dumps(x) for x in snap[part])
        want = sorted(json.dumps(x) for x in golden[part])
        if have == want:
            continue
        added, removed = sorted(set(have) - set(want)), sorted(set(want) - set(have))
        lines.append(
            f"{part}: {len(have)} in the database, {len(want)} in the golden file; "
            f"{len(added)} extra, {len(removed)} missing"
        )
        lines += [f"    extra:   {x[:WIDTH]}" for x in added[:SHOWN]]
        lines += [f"    missing: {x[:WIDTH]}" for x in removed[:SHOWN]]
    return lines


def check_version(table: str | None, versions: list[str], head: str) -> list[str]:
    """Problems with the version row; empty only when it holds exactly the head revision."""
    if table is None:
        return ["version table nexoro_migrations.alembic_version does not exist"]
    if versions != [head]:
        return [f"version row(s) {versions!r} are not exactly [{head!r}]"]
    return []


def check(
    kind: EnvKind, golden_path: Path | None = None, backend_dir: Path | None = None
) -> tuple[dict[str, int], list[str]]:
    """Run the check on ``kind`` (read-only). Returns (counts per part, problems)."""
    bdir = backend_dir or BACKEND_DIR
    settings, _, _ = load_context(kind, bdir)
    authorize(kind, settings, mutating=False, confirm_ref=None, allow_dev=False, backend_dir=bdir)
    golden = json.loads((golden_path or GOLDEN).read_text(encoding="utf-8"))
    engine = create_admin_engine(settings, bdir, **_engine_kwargs(settings, None, None))
    failure: str | None = None
    try:
        with quiet_driver_logs(), read_only_transaction(engine) as conn:

            def run(sql: str) -> list[tuple[Any, ...]]:
                return [tuple(r) for r in conn.exec_driver_sql(sql).fetchall()]

            snap = build_snapshot(run)
            table = conn.exec_driver_sql(_VERSION_TABLE_SQL).scalar()
            versions = [str(r[0]) for r in run(_VERSION_ROWS_SQL)] if table else []
    except SQLAlchemyError as exc:
        failure = _sqlstate(exc) or type(exc).__name__
    finally:
        engine.dispose()
    if failure is not None:
        raise BootstrapError(f"Read-only catalog check failed ({failure})")
    problems = check_version(table, versions, HEAD) + compare(snap, golden)
    return {part: len(rows) for part, rows in snap.items()}, problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.catalog_check", description=__doc__)
    parser.add_argument("--env", choices=("test", "staging"), required=True)
    parser.add_argument("--golden", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        counts, problems = check(args.env, args.golden)
    except (
        BootstrapError,
        DatabaseConfigError,
        TestIsolationError,
        StagingIsolationError,
        EnvFileMissingError,
        EnvFileAmbiguousError,
        OSError,
        ValueError,
    ) as exc:
        print(f"ERROR: {exc}")
        return 2
    print(f"Catalog on {args.env} (read-only): " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    for line in problems:
        print(f"[FAIL] {line}")
    if not problems:
        print(f"[PASS] version row is exactly {HEAD!r} and the catalog equals the golden file")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
