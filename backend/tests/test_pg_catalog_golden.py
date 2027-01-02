# ruff: noqa: E501, F811, S608
"""The security catalog of the whole migrated chain, on a REAL PostgreSQL (marker pgreal).

Two layers, deliberately separate:

1. HARD-CODED INVARIANTS (this file): every ``nexoro*`` table has RLS and FORCE RLS except the three
   listed on purpose; nobody but the owner roles, ``nexoro_app`` and ``nexoro_auth_definer`` holds any
   table, column, function or schema privilege; ``PUBLIC``, ``anon``, ``authenticated`` and
   ``service_role`` hold nothing; every tenant policy names exactly ``nexoro_app`` and the signed tenant
   predicate. A regenerated golden file cannot change these.
2. THE GOLDEN SNAPSHOT (``tests/golden/nexoro_catalog.json``): every relation's owner, RLS flags, table
   and column privileges and policies, every function's owner, ``SECURITY DEFINER`` flag, ``search_path``
   and executors, and every schema's privileges. ANY difference fails, so a new table, a widened grant or
   an edited policy is a visible, reviewed change, never a silent one.

After an intended change, regenerate with ``NEXORO_UPDATE_GOLDEN=1`` (the test then FAILS on purpose so a
rewrite can never pass unreviewed), read ``git diff tests/golden/nexoro_catalog.json`` and commit it with
the migration."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.db.catalog_check import build_snapshot
from tests.pg_support import Cluster, rows
from tests.test_pg_integration import pg_cluster  # noqa: F401 - the shared fixture

pytestmark = [pytest.mark.pgreal, pytest.mark.registry]

GOLDEN = Path(__file__).parent / "golden" / "nexoro_catalog.json"
OWNERS = {"nexoro_owner", "nexoro_sec_owner", "nexoro_admin_definer", "nexoro_auth_definer"}
# The only tables without RLS, each for a stated reason (see DECISIONS and bg1/bg2 SQL):
NO_RLS = {
    "nexoro.platform_counters": "two aggregate numbers, no tenant data; reachable only through the bg2 functions",
    "nexoro_migrations.alembic_version": "migration state; the application role holds nothing on it",
    "nexoro_sec.context_keys": "signing keys; only nexoro_sec_owner reaches it",
}
NOBODY = {"PUBLIC", "anon", "authenticated", "service_role"}
TENANT_PREDICATE = "(tenant_id = ( SELECT nexoro_sec.current_tenant_id() AS current_tenant_id))"
# Identity tables: read by nexoro_auth_definer through verified-claims policies, never by nexoro_app.
IDENTITY = {"nexoro.users", "nexoro.memberships", "nexoro.tenants"}
RELINK_POLICIES = {
    (f"nexoro.{table}", f"rl1_{table}_{command.lower()}"): command
    for table, commands in {
        "tenants": ("UPDATE",),
        "users": ("UPDATE",),
        "memberships": ("UPDATE",),
        "channels": ("SELECT", "UPDATE"),
        "connections": ("SELECT", "UPDATE"),
        "channel_agents": ("SELECT", "DELETE"),
        "connection_events": ("SELECT", "INSERT"),
    }.items()
    for command in commands
}


def snapshot(c: Cluster) -> dict[str, Any]:
    return build_snapshot(lambda sql: rows(c, sql))


def test_invariants_that_a_regenerated_golden_file_cannot_change(pg_cluster: Cluster) -> None:
    snap = snapshot(pg_cluster)
    tables = {r[0]: r for r in snap["relations"] if r[1] in ("r", "p")}
    assert tables, "no tables found: the snapshot query is broken"
    # 1. RLS and FORCE RLS everywhere except the three stated exceptions
    unprotected = {name for name, r in tables.items() if not (r[3] and r[4])}
    assert unprotected == set(NO_RLS), sorted(unprotected ^ set(NO_RLS))
    for name in NO_RLS:  # and those three really have neither flag half-set
        assert not tables[name][3] and not tables[name][4], name
    # 2. every relation is owned by a Nexoro owner role, and nothing but tables exists in these schemas
    assert {r[2] for r in snap["relations"]} <= OWNERS
    assert {r[1] for r in snap["relations"]} <= {
        "r",
        "p",
        "S",
    }  # no view or foreign table could skip RLS
    # 3. nobody on the "nobody" list holds anything anywhere
    for part in ("table_grants", "column_grants", "schema_grants", "functions"):
        for row in snap[part]:
            names = set(
                str(
                    row[-1] if part == "functions" else row[1 if part != "schema_grants" else 2]
                ).split(",")
            )
            assert not names & NOBODY, (part, row)
    # 4. nexoro_app: nothing on the three exceptions that are not its own business, nothing on identity tables
    for part in ("table_grants", "column_grants"):
        for row in snap[part]:
            if row[1] == "nexoro_app":
                assert row[0] not in IDENTITY | {
                    "nexoro_sec.context_keys",
                    "nexoro_migrations.alembic_version",
                }, row
                assert row[0] != "nexoro.platform_counters", row  # bg2_0001
            assert row[1] in OWNERS | {"nexoro_app"}, (
                row
            )  # the only roles with any table or column grant
    # 5. no TRUNCATE / REFERENCES / TRIGGER for anyone but an owner, and no grant option for anyone
    for row in snap["table_grants"]:
        assert row[2] not in ("TRUNCATE", "REFERENCES", "TRIGGER") or row[1] in OWNERS, row
        assert row[3] is False, row
    # 6. policies: tenant tables carry the signed predicate and name nexoro_app only; identity tables
    #    are read by nexoro_auth_definer only; the owner has policies on platform reservation rows only;
    #    and the mailbox move function (rl1) has exactly the policies listed in RELINK_POLICIES
    relink = {(p[0], p[1]): (p[4], p[6]) for p in snap["policies"] if p[1].startswith("rl1_")}
    assert {k: v[0] for k, v in relink.items()} == RELINK_POLICIES
    for (table, name), (cmd, check) in relink.items():
        if table in IDENTITY or (table == "nexoro.connections" and cmd == "UPDATE"):
            assert check == "false", (table, name)  # these rows can be locked, never changed
    for table, name, permissive, roles, cmd, qual, check in snap["policies"]:
        assert permissive == ("RESTRICTIVE" if name.startswith("rw1_") else "PERMISSIVE"), (
            table,
            name,
        )
        if name.startswith("rl1_"):  # claim-scoped, and for the function's owner only
            assert roles == "{nexoro_auth_definer}", (table, name)
            assert all(
                "verified_tenant_claims()" in x for x in (qual, check) if x not in (None, "false")
            )
        elif name.startswith("ev2_pictures_purge_"):  # the clean-up touches expired rows only
            assert (roles, cmd in ("SELECT", "DELETE"), check) == (
                "{nexoro_admin_definer}",
                True,
                None,
            )
            assert qual == "(taken_at <= (now() - '14 days'::interval))"
        elif name.startswith(
            (
                "ad1_",
                "ad2_",
                "ad3_",
                "ad4_",
                "ad5_",
                "ad6_",
                "ad7_",
                "ad8_",
                "ad9_",
                "ad10_",
                "ad11_",
                "ad12_",
                "dp1_",
                "pl1_",
                "wn1_staff_",
                "tm1_",
                "ac1_",
            )
        ):  # the staff creation function (ad1): its own role, and never the app role
            assert roles == "{nexoro_admin_definer}", (table, name)
        elif table in IDENTITY:
            assert roles == "{nexoro_auth_definer}" and cmd == "SELECT", (table, name)
        elif roles == "{nexoro_owner}":
            assert table == "nexoro.token_reservations" and name.startswith("bg2_platform_"), (
                table,
                name,
            )
        elif name.startswith(
            "rw1_"
        ):  # the role rule: restrictive, narrows the tenant policies, app role only
            assert roles == "{nexoro_app}" and cmd in ("INSERT", "UPDATE", "DELETE"), (table, name)
            assert all("current_tenant_role()" in x for x in (qual, check) if x is not None), (
                table,
                name,
            )
        else:
            assert roles == "{nexoro_app}", (table, name, roles)
            clauses = [x for x in (qual, check) if x is not None]
            assert clauses and all(TENANT_PREDICATE in x for x in clauses), (
                table,
                name,
            )  # every clause, never just one
    # 7. every table with RLS has at least one policy (RLS with no policy is a locked table, a deliberate act)
    with_policy = {p[0] for p in snap["policies"]}
    assert {n for n, r in tables.items() if r[3]} - with_policy == set(), (
        "RLS tables without any policy"
    )
    # 8. every function is SECURITY DEFINER with a pinned search_path ending in pg_temp, or a trigger-free
    #    helper owned by an owner role; none is executable by the nobody list (checked in 3)
    for name, owner, definer, config, _executors in snap["functions"]:
        assert owner in OWNERS, name
        if definer:
            assert config.endswith('pg_temp"}'), (name, config)


def test_the_catalog_equals_the_reviewed_golden_snapshot(pg_cluster: Cluster) -> None:
    snap = snapshot(pg_cluster)
    if os.environ.get("NEXORO_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        pytest.fail(
            "golden snapshot rewritten: review `git diff tests/golden/nexoro_catalog.json`, then re-run"
        )
    assert GOLDEN.is_file(), (
        "no golden snapshot: run once with NEXORO_UPDATE_GOLDEN=1 and review it"
    )
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for part in snap:
        have, want = [json.dumps(x) for x in snap[part]], [json.dumps(x) for x in golden[part]]
        assert sorted(have) == sorted(want), (
            f"{part}: added {sorted(set(have) - set(want))[:5]} removed {sorted(set(want) - set(have))[:5]}"
        )
    assert set(snap) == set(golden)
