"""Alembic environment for Nexoro.

- No URL lives in ``alembic.ini``. Online runs take the admin connection from ``DatabaseSettings``
  loaded from an explicitly selected env file: ``alembic -x env=test ...`` or ``-x env=dev ...``.
  There is no default and no fallback.
- The admin connection uses the Supabase ``postgres`` role (BYPASSRLS): migrations/bootstrap only.
- TLS is verify-full (shared with the engine factory). SQL parameters are hidden from logs.
- **Stage 1.1: online migrations are disabled** (``ONLINE_MIGRATIONS_ENABLED = False``). Enabling
  them is a later, separately approved stage. Offline mode (``--sql``) needs no credentials and no
  connection.
"""

from logging.config import fileConfig

from alembic import context
from app.db.engine import create_admin_engine
from app.db.hook_gate import hook_gate_refusal
from app.db.names import SCHEMA_MIGRATIONS
from app.db.settings import load_database_settings

ONLINE_MIGRATIONS_ENABLED = False

# Migration state lives in nexoro_migrations (owned by nexoro_owner; nexoro_app has no USAGE or
# CREATE on it, MIG-T1). Stage 1.2 decision (review finding I-6). Stage 1.3 requirement, not
# implemented here: online migrations must run with SET LOCAL ROLE nexoro_owner (postgres does not
# inherit the owner roles), and migrations touching nexoro_sec / nexoro_admin need their own owner.
VERSION_TABLE_SCHEMA = SCHEMA_MIGRATIONS

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# No models yet (Stage 1.3 introduces them).
target_metadata = None


def run_migrations_offline() -> None:
    """Emit SQL to the script output. No URL, credentials or connection are used."""
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=VERSION_TABLE_SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run against a database. Disabled in Stage 1.1."""
    if not ONLINE_MIGRATIONS_ENABLED:
        raise RuntimeError(
            "Online migrations are disabled in Stage 1.1 (no database connections allowed)."
        )

    kind = context.get_x_argument(as_dictionary=True).get("env")
    if kind not in ("dev", "test"):
        raise RuntimeError(
            "Select the target explicitly: alembic -x env=test ... or -x env=dev ..."
        )

    # Shared factory: same URL validation, TLS verify-full, libpq-environment and logging guards.
    connectable = create_admin_engine(load_database_settings(kind), for_migrations=True)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=VERSION_TABLE_SCHEMA,
        )
        with context.begin_transaction():
            # T9: even if online migrations are ever enabled, no DDL runs before the hook gate.
            refusal = hook_gate_refusal(connection)
            if refusal is not None:
                raise RuntimeError(refusal)
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
