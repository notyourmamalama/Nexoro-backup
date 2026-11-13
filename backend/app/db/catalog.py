"""Read-only catalog verification of the Stage 1.2 bootstrap state.

Queries (run inside ``read_only_transaction``) are separated from pure evaluation functions so every
rule is unit-testable offline with synthetic rows. Results carry names and rule descriptions only,
never credentials.

Rules (approved revised Stage 1.2 plan):
- Roles: owner roles NOLOGIN; all four NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION/NOBYPASSRLS
  and NOINHERIT; ``nexoro_app`` LOGIN with the approved connection limit.
- Memberships: ``nexoro_app`` is a member of nothing; owner roles are members of nothing; the only
  member of an owner role is ``postgres``, with SET and without INHERIT.
- Schemas: owned by the approved owner; effective ACL contains only the owner and, where designed,
  ``nexoro_app`` USAGE; never PUBLIC or a Supabase API role (T-DP4).
- Default privileges: for each owner role, global (namespace 0) entries for functions ('f') and
  types ('T') that contain no PUBLIC grant and no grantee other than the owner (T-DP1).
- MIG-T1 (schema level): ``nexoro_app`` has neither USAGE nor CREATE on ``nexoro_migrations``.
- ``nexoro_app`` role settings match the configured values (T-D4).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.db.bootstrap_config import BootstrapConfig
from app.db.names import (
    ALL_NEXORO_ROLES,
    ALL_NEXORO_SCHEMAS,
    APP_ROLE,
    APP_USAGE_SCHEMAS,
    AUTH_DEFINER_ROLE,
    AUTH_DEFINER_USAGE_SCHEMAS,
    BOOTSTRAP_ROLE,
    OWNER_ROLES,
    SCHEMA_MIGRATIONS,
    SCHEMA_OWNERS,
)

Row = Mapping[Any, Any]


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


Q_ROLES = (
    "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
    "rolbypassrls, rolinherit, rolconnlimit FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)"
)
Q_MEMBERSHIPS = (
    "SELECT r.rolname AS role, m.rolname AS member, am.admin_option, am.inherit_option, "
    "am.set_option FROM pg_catalog.pg_auth_members am "
    "JOIN pg_catalog.pg_roles r ON r.oid = am.roleid "
    "JOIN pg_catalog.pg_roles m ON m.oid = am.member "
    "WHERE r.rolname = ANY(%s) OR m.rolname = ANY(%s)"
)
Q_SCHEMA_ACL = (
    "SELECT n.nspname AS schema, pg_catalog.pg_get_userbyid(n.nspowner) AS owner, "
    "CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END "
    "AS grantee, a.privilege_type FROM pg_catalog.pg_namespace n "
    "CROSS JOIN LATERAL pg_catalog.aclexplode("
    "COALESCE(n.nspacl, pg_catalog.acldefault('n', n.nspowner))) a "
    "WHERE n.nspname = ANY(%s)"
)
Q_DEFAULT_ACL = (
    "SELECT pg_catalog.pg_get_userbyid(d.defaclrole) AS role, d.defaclnamespace AS namespace, "
    "d.defaclobjtype AS objtype, "
    "CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END "
    "AS grantee, a.privilege_type FROM pg_catalog.pg_default_acl d "
    "LEFT JOIN LATERAL pg_catalog.aclexplode(d.defaclacl) a ON true "
    "WHERE pg_catalog.pg_get_userbyid(d.defaclrole) = ANY(%s)"
)
Q_ROLE_SETTINGS = (
    "SELECT s.setconfig FROM pg_catalog.pg_db_role_setting s "
    "JOIN pg_catalog.pg_roles r ON r.oid = s.setrole WHERE r.rolname = %s AND s.setdatabase = 0"
)
Q_MIGRATION_PRIVILEGES = (
    "SELECT pg_catalog.has_schema_privilege(%s, %s, 'USAGE') AS usage, "
    "pg_catalog.has_schema_privilege(%s, %s, 'CREATE') AS create"
)


def check_roles(rows: Iterable[Row], connection_limit: int | None) -> list[CheckResult]:
    by_name = {row["rolname"]: row for row in rows}
    results: list[CheckResult] = []
    for role in ALL_NEXORO_ROLES:
        row = by_name.get(role)
        if row is None:
            results.append(CheckResult(f"role {role} exists", False, "missing"))
            continue
        forbidden = [
            attr
            for attr in (
                "rolsuper",
                "rolcreatedb",
                "rolcreaterole",
                "rolreplication",
                "rolbypassrls",
            )
            if row[attr]
        ]
        results.append(
            CheckResult(
                f"role {role} has no elevated attributes",
                not forbidden,
                ", ".join(forbidden),
            )
        )
        results.append(CheckResult(f"role {role} is NOINHERIT", not row["rolinherit"]))
        expected_login = role == APP_ROLE
        results.append(
            CheckResult(
                f"role {role} {'can' if expected_login else 'cannot'} log in",
                bool(row["rolcanlogin"]) == expected_login,
            )
        )
    app = by_name.get(APP_ROLE)
    if app is not None:
        results.append(
            CheckResult(
                f"role {APP_ROLE} connection limit is the approved value",
                connection_limit is not None and app["rolconnlimit"] == connection_limit,
            )
        )
    return results


def check_memberships(rows: Iterable[Row]) -> list[CheckResult]:
    rows = list(rows)
    results = [
        CheckResult(
            f"{APP_ROLE} is a member of no role",
            not [r for r in rows if r["member"] == APP_ROLE],
        ),
        CheckResult(
            "owner roles are members of no role",
            not [r for r in rows if r["member"] in OWNER_ROLES],
        ),
    ]
    for owner in OWNER_ROLES:
        members = [r for r in rows if r["role"] == owner]
        others = sorted({r["member"] for r in members} - {BOOTSTRAP_ROLE})
        results.append(
            CheckResult(
                f"only {BOOTSTRAP_ROLE} is a member of {owner}", not others, ", ".join(others)
            )
        )
        boot = [r for r in members if r["member"] == BOOTSTRAP_ROLE]
        results.append(
            CheckResult(
                f"{BOOTSTRAP_ROLE} can SET ROLE {owner}", any(r["set_option"] for r in boot)
            )
        )
        results.append(
            CheckResult(
                f"{BOOTSTRAP_ROLE} does not INHERIT {owner}",
                not any(r["inherit_option"] for r in boot),
            )
        )
    return results


def check_schemas(rows: Iterable[Row]) -> list[CheckResult]:
    rows = list(rows)
    results: list[CheckResult] = []
    for schema in ALL_NEXORO_SCHEMAS:
        entries = [r for r in rows if r["schema"] == schema]
        if not entries:
            results.append(CheckResult(f"schema {schema} exists", False, "missing"))
            continue
        owner = SCHEMA_OWNERS[schema]
        results.append(
            CheckResult(f"schema {schema} owned by {owner}", entries[0]["owner"] == owner)
        )
        allowed = {(owner, "USAGE"), (owner, "CREATE")}
        if schema in APP_USAGE_SCHEMAS:
            allowed.add((APP_ROLE, "USAGE"))
        if schema in AUTH_DEFINER_USAGE_SCHEMAS:  # DS-1: the lookup role's two read paths
            allowed.add((AUTH_DEFINER_ROLE, "USAGE"))
        actual = {(r["grantee"], r["privilege_type"]) for r in entries}
        unexpected = sorted(f"{g}:{p}" for g, p in actual - allowed)
        results.append(
            CheckResult(
                f"schema {schema} ACL is exactly as designed", not unexpected, ", ".join(unexpected)
            )
        )
        if schema in APP_USAGE_SCHEMAS:
            results.append(
                CheckResult(f"{APP_ROLE} has USAGE on {schema}", (APP_ROLE, "USAGE") in actual)
            )
        if schema in AUTH_DEFINER_USAGE_SCHEMAS:
            results.append(
                CheckResult(
                    f"{AUTH_DEFINER_ROLE} has USAGE on {schema}",
                    (AUTH_DEFINER_ROLE, "USAGE") in actual,
                )
            )
    return results


def check_default_privileges(rows: Iterable[Row]) -> list[CheckResult]:
    rows = list(rows)
    results: list[CheckResult] = []
    for owner in OWNER_ROLES:
        mine = [r for r in rows if r["role"] == owner]
        for objtype, label in (("f", "functions"), ("T", "types")):
            entries = [r for r in mine if r["objtype"] == objtype]
            global_entries = [r for r in entries if r["namespace"] == 0]
            results.append(
                CheckResult(
                    f"{owner}: global default ACL for {label} exists",
                    bool(global_entries),
                    "PUBLIC default not revoked" if not global_entries else "",
                )
            )
            grantees = sorted({str(r["grantee"]) for r in entries if r["grantee"]} - {owner})
            results.append(
                CheckResult(
                    f"{owner}: default {label} privileges grant nobody but the owner",
                    not grantees,
                    ", ".join(grantees),
                )
            )
        schema_specific = sorted({str(r["namespace"]) for r in mine if r["namespace"] != 0})
        results.append(
            CheckResult(f"{owner}: no schema-specific default privileges", not schema_specific, "")
        )
    return results


def check_migration_isolation(usage: bool, create: bool) -> list[CheckResult]:
    return [
        CheckResult(f"MIG-T1: {APP_ROLE} has no USAGE on {SCHEMA_MIGRATIONS}", not usage),
        CheckResult(f"MIG-T1: {APP_ROLE} has no CREATE on {SCHEMA_MIGRATIONS}", not create),
    ]


def _parse_setconfig(setconfig: Sequence[str] | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in setconfig or ():
        key, _, value = item.partition("=")
        parsed[key] = value
    return parsed


def check_app_settings(
    setconfig: Sequence[str] | None, config: BootstrapConfig
) -> list[CheckResult]:
    actual = _parse_setconfig(setconfig)
    results = [
        CheckResult(f"{APP_ROLE} search_path is empty", actual.get("search_path") in ("", '""'))
    ]
    for name, value in config.timeouts().items():
        results.append(CheckResult(f"{APP_ROLE} {name} = {value}", actual.get(name) == value))
    return results
