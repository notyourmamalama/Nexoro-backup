"""Fixed names of Nexoro database roles and schemas (approved decisions D2/D3).

These are the only identifiers the bootstrap renders into SQL. They are constants, never input.
"""

from typing import Final

APP_ROLE: Final = "nexoro_app"
OWNER_ROLE: Final = "nexoro_owner"
SEC_OWNER_ROLE: Final = "nexoro_sec_owner"
ADMIN_DEFINER_ROLE: Final = "nexoro_admin_definer"
# DS-1 (principal lookup under RLS): owner of the fixed-purpose lookup functions and the only role,
# besides the owners, that may read the identity tables. NOLOGIN and NOBYPASSRLS, like the owners.
AUTH_DEFINER_ROLE: Final = "nexoro_auth_definer"

OWNER_ROLES: Final = (OWNER_ROLE, SEC_OWNER_ROLE, ADMIN_DEFINER_ROLE, AUTH_DEFINER_ROLE)
ALL_NEXORO_ROLES: Final = (*OWNER_ROLES, APP_ROLE)

SCHEMA_APP: Final = "nexoro"
SCHEMA_MIGRATIONS: Final = "nexoro_migrations"
SCHEMA_SEC: Final = "nexoro_sec"
SCHEMA_ADMIN: Final = "nexoro_admin"
SCHEMA_AUTH: Final = "nexoro_auth"  # DS-1: the lookup functions

# schema -> owner role (D2/D3)
SCHEMA_OWNERS: Final = {
    SCHEMA_APP: OWNER_ROLE,
    SCHEMA_MIGRATIONS: OWNER_ROLE,
    SCHEMA_SEC: SEC_OWNER_ROLE,
    SCHEMA_ADMIN: ADMIN_DEFINER_ROLE,
    SCHEMA_AUTH: AUTH_DEFINER_ROLE,
}
ALL_NEXORO_SCHEMAS: Final = tuple(SCHEMA_OWNERS)

# schemas on which nexoro_app gets USAGE (D7); never the migration schema (MIG-T1)
APP_USAGE_SCHEMAS: Final = (SCHEMA_APP, SCHEMA_SEC, SCHEMA_ADMIN, SCHEMA_AUTH)

# DS-1: schemas on which nexoro_auth_definer gets USAGE, granted by their owner at bootstrap. It
# reads the identity tables in ``nexoro`` and calls the principal verifier in ``nexoro_sec``; it has
# no privilege on ``nexoro_migrations`` or ``nexoro_admin``.
AUTH_DEFINER_USAGE_SCHEMAS: Final = (SCHEMA_APP, SCHEMA_SEC)

# Supabase API roles that must hold no privilege on any Nexoro schema
SUPABASE_API_ROLES: Final = ("anon", "authenticated", "service_role")

# The Supabase admin role that runs the bootstrap; its own defaults are never modified (D6)
BOOTSTRAP_ROLE: Final = "postgres"
