"""Catalog verification rules (T-DP1, T-DP4, MIG-T1 schema level, T-D4) on synthetic rows.

Each rule is shown to pass on the designed state and to fail on a specific deviation.
"""

from typing import Any

import pytest

from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.catalog import (
    CheckResult,
    check_app_settings,
    check_default_privileges,
    check_memberships,
    check_migration_isolation,
    check_roles,
    check_schemas,
)
from app.db.names import (
    ALL_NEXORO_ROLES,
    APP_ROLE,
    APP_USAGE_SCHEMAS,
    AUTH_DEFINER_ROLE,
    AUTH_DEFINER_USAGE_SCHEMAS,
    OWNER_ROLES,
    SCHEMA_OWNERS,
)

LIMIT = 7
CONFIG = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": str(LIMIT)})


def _roles() -> list[dict[str, Any]]:
    return [
        {
            "rolname": role,
            "rolcanlogin": role == APP_ROLE,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
            "rolinherit": False,
            "rolconnlimit": LIMIT if role == APP_ROLE else -1,
        }
        for role in ALL_NEXORO_ROLES
    ]


def _memberships() -> list[dict[str, Any]]:
    return [
        {
            "role": owner,
            "member": "postgres",
            "admin_option": False,
            "inherit_option": False,
            "set_option": True,
        }
        for owner in OWNER_ROLES
    ]


def _schemas() -> list[dict[str, Any]]:
    rows = []
    for schema, owner in SCHEMA_OWNERS.items():
        for privilege in ("USAGE", "CREATE"):
            rows.append(
                {"schema": schema, "owner": owner, "grantee": owner, "privilege_type": privilege}
            )
        if schema in APP_USAGE_SCHEMAS:
            rows.append(
                {"schema": schema, "owner": owner, "grantee": APP_ROLE, "privilege_type": "USAGE"}
            )
        if schema in AUTH_DEFINER_USAGE_SCHEMAS:  # DS-1
            rows.append(
                {
                    "schema": schema,
                    "owner": owner,
                    "grantee": AUTH_DEFINER_ROLE,
                    "privilege_type": "USAGE",
                }
            )
    return rows


def _defaults() -> list[dict[str, Any]]:
    return [
        {"role": owner, "namespace": 0, "objtype": objtype, "grantee": owner, "privilege_type": p}
        for owner in OWNER_ROLES
        for objtype, p in (("f", "EXECUTE"), ("T", "USAGE"))
    ]


SETCONFIG = [
    'search_path=""',
    "statement_timeout=15s",
    "idle_in_transaction_session_timeout=30s",
    "lock_timeout=5s",
]


def _failed(results: list[CheckResult]) -> list[str]:
    return [r.name for r in results if not r.passed]


def test_designed_state_passes_every_check() -> None:
    results = [
        *check_roles(_roles(), LIMIT),
        *check_memberships(_memberships()),
        *check_schemas(_schemas()),
        *check_default_privileges(_defaults()),
        *check_migration_isolation(False, False),
        *check_app_settings(SETCONFIG, CONFIG),
    ]
    assert len(results) > 40
    assert _failed(results) == []


# ---- roles ----


@pytest.mark.parametrize(
    "attr", ["rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls"]
)
@pytest.mark.parametrize("role", ALL_NEXORO_ROLES)
def test_elevated_role_attribute_fails(role: str, attr: str) -> None:
    rows = _roles()
    next(r for r in rows if r["rolname"] == role)[attr] = True
    assert _failed(check_roles(rows, LIMIT)) == [f"role {role} has no elevated attributes"]


def test_owner_with_login_or_app_without_login_fails() -> None:
    rows = _roles()
    rows[0]["rolcanlogin"] = True
    next(r for r in rows if r["rolname"] == APP_ROLE)["rolcanlogin"] = False
    assert len(_failed(check_roles(rows, LIMIT))) == 2


def test_inherit_missing_role_and_wrong_limit_fail() -> None:
    rows = _roles()
    rows[1]["rolinherit"] = True
    assert _failed(check_roles(rows, LIMIT)) == [f"role {rows[1]['rolname']} is NOINHERIT"]
    assert any("exists" in n for n in _failed(check_roles(_roles()[1:], LIMIT)))
    assert any("connection limit" in n for n in _failed(check_roles(_roles(), LIMIT + 1)))
    assert any("connection limit" in n for n in _failed(check_roles(_roles(), None)))


# ---- memberships ----


def test_app_role_membership_fails() -> None:
    rows = [
        *_memberships(),
        {
            "role": "authenticated",
            "member": APP_ROLE,
            "admin_option": False,
            "inherit_option": True,
            "set_option": True,
        },
    ]
    assert _failed(check_memberships(rows)) == [f"{APP_ROLE} is a member of no role"]


def test_app_role_as_member_of_an_owner_fails() -> None:
    rows = [
        *_memberships(),
        {
            "role": OWNER_ROLES[0],
            "member": APP_ROLE,
            "admin_option": False,
            "inherit_option": False,
            "set_option": False,
        },
    ]
    failed = _failed(check_memberships(rows))
    assert f"{APP_ROLE} is a member of no role" in failed
    assert f"only postgres is a member of {OWNER_ROLES[0]}" in failed


def test_owner_role_membership_and_inherit_fail() -> None:
    rows = _memberships()
    rows.append(
        {
            "role": "pg_read_all_data",
            "member": OWNER_ROLES[1],
            "admin_option": False,
            "inherit_option": True,
            "set_option": True,
        }
    )
    assert _failed(check_memberships(rows)) == ["owner roles are members of no role"]
    rows = _memberships()
    rows[2]["inherit_option"] = True
    rows[2]["set_option"] = False
    assert _failed(check_memberships(rows)) == [
        f"postgres can SET ROLE {OWNER_ROLES[2]}",
        f"postgres does not INHERIT {OWNER_ROLES[2]}",
    ]


# ---- schemas (T-DP4) ----


@pytest.mark.parametrize("grantee", ["PUBLIC", "anon", "authenticated", "service_role"])
@pytest.mark.parametrize("schema", list(SCHEMA_OWNERS))
def test_public_or_api_role_on_any_schema_fails(schema: str, grantee: str) -> None:
    rows = [
        *_schemas(),
        {
            "schema": schema,
            "owner": SCHEMA_OWNERS[schema],
            "grantee": grantee,
            "privilege_type": "USAGE",
        },
    ]
    assert _failed(check_schemas(rows)) == [f"schema {schema} ACL is exactly as designed"]


def test_app_role_create_wrong_owner_and_missing_schema_fail() -> None:
    rows = [
        *_schemas(),
        {
            "schema": "nexoro",
            "owner": "nexoro_owner",
            "grantee": APP_ROLE,
            "privilege_type": "CREATE",
        },
    ]
    assert _failed(check_schemas(rows)) == ["schema nexoro ACL is exactly as designed"]
    rows = [{**r, "owner": "postgres"} if r["schema"] == "nexoro_sec" else r for r in _schemas()]
    assert "schema nexoro_sec owned by nexoro_sec_owner" in _failed(check_schemas(rows))
    rows = [r for r in _schemas() if r["schema"] != "nexoro_admin"]
    assert _failed(check_schemas(rows)) == ["schema nexoro_admin exists"]
    rows = [r for r in _schemas() if not (r["schema"] == "nexoro" and r["grantee"] == APP_ROLE)]
    assert _failed(check_schemas(rows)) == [f"{APP_ROLE} has USAGE on nexoro"]


# ---- default privileges (T-DP1) ----


def test_public_default_still_present_fails() -> None:
    """No pg_default_acl row means the built-in PUBLIC EXECUTE default still applies."""
    rows = [r for r in _defaults() if not (r["role"] == OWNER_ROLES[0] and r["objtype"] == "f")]
    assert _failed(check_default_privileges(rows)) == [
        f"{OWNER_ROLES[0]}: global default ACL for functions exists"
    ]


@pytest.mark.parametrize("grantee", ["PUBLIC", APP_ROLE, "anon"])
def test_default_grant_to_anyone_but_the_owner_fails(grantee: str) -> None:
    rows = [
        *_defaults(),
        {
            "role": OWNER_ROLES[1],
            "namespace": 0,
            "objtype": "T",
            "grantee": grantee,
            "privilege_type": "USAGE",
        },
    ]
    assert _failed(check_default_privileges(rows)) == [
        f"{OWNER_ROLES[1]}: default types privileges grant nobody but the owner"
    ]


def test_schema_specific_default_privileges_fail() -> None:
    rows = [
        *_defaults(),
        {
            "role": OWNER_ROLES[2],
            "namespace": 16_384,
            "objtype": "r",
            "grantee": None,
            "privilege_type": None,
        },
    ]
    assert _failed(check_default_privileges(rows)) == [
        f"{OWNER_ROLES[2]}: no schema-specific default privileges"
    ]


# ---- MIG-T1 and T-D4 ----


@pytest.mark.parametrize(("usage", "create"), [(True, False), (False, True), (True, True)])
def test_any_migration_schema_privilege_fails(usage: bool, create: bool) -> None:
    assert len(_failed(check_migration_isolation(usage, create))) == int(usage) + int(create)


def test_app_settings_mismatch_fails() -> None:
    assert len(_failed(check_app_settings(None, CONFIG))) == 4
    wrong = [s.replace("15s", "60s") for s in SETCONFIG]
    assert _failed(check_app_settings(wrong, CONFIG)) == [f"{APP_ROLE} statement_timeout = 15s"]
    no_path = [s for s in SETCONFIG if not s.startswith("search_path")]
    assert _failed(check_app_settings(no_path, CONFIG)) == [f"{APP_ROLE} search_path is empty"]
    public_path = ["search_path=public", *SETCONFIG[1:]]
    assert _failed(check_app_settings(public_path, CONFIG)) == [f"{APP_ROLE} search_path is empty"]


def test_app_usage_on_the_migration_schema_fails() -> None:
    rows = [
        *_schemas(),
        {
            "schema": "nexoro_migrations",
            "owner": "nexoro_owner",
            "grantee": APP_ROLE,
            "privilege_type": "USAGE",
        },
    ]
    assert _failed(check_schemas(rows)) == ["schema nexoro_migrations ACL is exactly as designed"]


def test_schema_specific_entry_does_not_count_as_the_global_revoke() -> None:
    """A per-schema 'f' entry cannot remove the built-in PUBLIC EXECUTE default (D6)."""
    rows = [
        {**r, "namespace": 16_384} if r["role"] == OWNER_ROLES[0] and r["objtype"] == "f" else r
        for r in _defaults()
    ]
    assert _failed(check_default_privileges(rows)) == [
        f"{OWNER_ROLES[0]}: global default ACL for functions exists",
        f"{OWNER_ROLES[0]}: no schema-specific default privileges",
    ]
