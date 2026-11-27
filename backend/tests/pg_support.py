# ruff: noqa: S608, E501, S603
"""A disposable, local PostgreSQL for the DB-1 integration tests.

Nothing here can reach an existing database: it runs the PostgreSQL binaries found at
``NEXORO_IT_PG_BIN`` (a directory holding ``initdb``, ``pg_ctl`` and ``postgres``), initialises a NEW
cluster in a temporary directory, listens on 127.0.0.1 only on a free random port, and deletes
everything when the session ends. It never reads ``backend/.env*`` and never uses the TEST-project
guard (that guard exists for the shared Supabase test project, which these tests do not touch).

Provisioning mirrors the Supabase layout the migrations assume: the three API roles, a schema called
``extensions`` with ``pgcrypto`` in it, then the repo's own bootstrap (``render_bootstrap``: the five
Nexoro roles and schemas) and the reviewed migration chain (``app.db.migrate.apply_statements``),
all as the cluster superuser ``postgres`` in ONE transaction, the same statements the TEST runner
executes. Event-trigger hooks are not installed (their classifier is unit-tested separately)."""

import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.bootstrap_sql import Statement, render_bootstrap
from app.db.migrate import BASE, HEAD, apply_statements
from app.db.principal_context import ContextKey
from app.db.scram import scram_sha256_verifier
from app.db.tenant_context import TenantContextSigner

BIN_ENV = "NEXORO_IT_PG_BIN"
APP_PASSWORD = "it-app-password-0123456789-abcdefghij"  # noqa: S105 - a throwaway password for a throwaway local cluster
KEY_ID = "it-key-1"
KEY_SECRET = bytes(range(64, 128))  # the context signing key stored in the disposable database


def pg_bin() -> Path | None:
    raw = os.environ.get(BIN_ENV)
    if not raw:
        return None
    path = Path(raw)
    return path if (path / "initdb.exe").exists() or (path / "initdb").exists() else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _exe(directory: Path, name: str) -> str:
    return str(directory / (name + (".exe" if os.name == "nt" else "")))


@dataclass
class Cluster:
    binaries: Path
    root: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="nexoro-it-pg-")))
    port: int = field(default_factory=_free_port)
    dbname: str = "nexoro_it"

    @property
    def data(self) -> Path:
        return self.root / "data"

    def start(self) -> None:
        # a NEW cluster; trust auth is confined to 127.0.0.1 and to this throwaway data directory
        subprocess.run(
            [_exe(self.binaries, "initdb"), "-D", str(self.data), "-U", "postgres", "--auth=trust", "-E", "UTF8", "--locale=C"],
            check=True, capture_output=True,
        )  # fmt: skip
        with (self.data / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write(
                f"\nlisten_addresses = '127.0.0.1'\nport = {self.port}\nfsync = off\nfull_page_writes = off\nmax_connections = 80\nlog_min_messages = warning\n"
            )
        self.start_server()
        with self.admin("postgres", autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {self.dbname}")
        with self.admin(autocommit=True) as conn:
            for role in ("anon", "authenticated", "service_role"):
                conn.execute(f"CREATE ROLE {role} NOLOGIN")
            conn.execute("CREATE SCHEMA extensions")
            conn.execute("CREATE EXTENSION pgcrypto WITH SCHEMA extensions")

    def start_server(self) -> None:
        # pg_ctl hands its output handles to the long-running server, so they must not be pipes: a
        # captured pipe never reaches end-of-file and this call would hang forever
        subprocess.run(
            [_exe(self.binaries, "pg_ctl"), "-D", str(self.data), "-l", str(self.root / "server.log"), "-w", "-t", "60", "start"],
            check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip

    def stop_server(self) -> None:
        """Stop the server but keep the data directory (an outage a test can then end)."""
        subprocess.run(
            [_exe(self.binaries, "pg_ctl"), "-D", str(self.data), "-m", "immediate", "-w", "stop"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        self.stop_server()
        shutil.rmtree(self.root, ignore_errors=True)

    @contextmanager
    def admin(
        self, dbname: str | None = None, *, autocommit: bool = False
    ) -> Iterator[psycopg.Connection[Any]]:
        """The superuser connection (``postgres``). Superusers bypass row-level security: tests use
        it only to set up or inspect, never to prove isolation."""
        conn = psycopg.connect(
            host="127.0.0.1",
            port=self.port,
            user="postgres",
            dbname=dbname or self.dbname,
            autocommit=autocommit,
        )
        try:
            yield conn
            if not autocommit:
                conn.commit()
        finally:
            conn.close()

    def run_statements(
        self, statements: list[Statement], *, notices: list[str] | None = None
    ) -> None:
        """All statements in ONE transaction as ``postgres`` (the runner's own model)."""
        with self.admin() as conn:
            if notices is not None:
                conn.add_notice_handler(lambda n: notices.append(n.message_primary or ""))
            for statement in statements:
                if statement.params:
                    conn.execute(
                        statement.sql.encode(), [p.get_secret_value() for p in statement.params]
                    )
                else:
                    conn.execute(statement.sql.encode())

    def bootstrap(self) -> None:
        config = bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "40"})
        self.run_statements(render_bootstrap(config, scram_sha256_verifier(APP_PASSWORD)))

    def migrate(
        self,
        from_revision: str = BASE,
        to_revision: str = HEAD,
        *,
        notices: list[str] | None = None,
    ) -> None:
        self.run_statements(apply_statements(from_revision, to_revision), notices=notices)

    def add_signing_key(self) -> None:
        with self.admin() as conn:
            conn.execute(
                "INSERT INTO nexoro_sec.context_keys (kid, secret, status) VALUES (%s, %s, 'active')",
                [KEY_ID, KEY_SECRET],
            )

    def app_engine(self, **kwargs: Any) -> Engine:
        """The application's database identity: ``nexoro_app`` (no superuser, RLS applies)."""
        url = f"postgresql+psycopg://nexoro_app:{APP_PASSWORD}@127.0.0.1:{self.port}/{self.dbname}"
        return create_engine(url, pool_size=kwargs.pop("pool_size", 20), max_overflow=0, **kwargs)

    def signer(self) -> TenantContextSigner:
        return TenantContextSigner(ContextKey(KEY_ID, KEY_SECRET))


def provisioned_cluster(binaries: Path, *, through: str = HEAD) -> Cluster:
    cluster = Cluster(binaries)
    try:
        cluster.start()
        cluster.bootstrap()
        cluster.migrate(BASE, through)
        cluster.add_signing_key()
    except BaseException:
        cluster.stop()
        raise
    return cluster


# ---------------------------------------------------------------------------- tenants


@dataclass(frozen=True)
class Member:
    tenant: UUID
    user: UUID
    role: str


def add_member(cluster: Cluster, tenant: UUID | None = None, role: str = "owner") -> Member:
    """A tenant (or a new member of one) in the identity tables, as the superuser."""
    tenant = tenant or uuid4()
    user = uuid4()
    with cluster.admin() as conn:
        conn.execute("INSERT INTO nexoro.tenants (id) VALUES (%s) ON CONFLICT DO NOTHING", [tenant])
        conn.execute("INSERT INTO nexoro.users (id) VALUES (%s)", [user])
        conn.execute(
            "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) VALUES (%s, %s, %s, 'active')",
            [user, tenant, role],
        )
    return Member(tenant, user, role)


def principal_of(member: Member) -> Any:
    from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope

    return TenantPrincipal(
        user_id=member.user, tenant=TenantScope(member.tenant, TenantRole(member.role))
    )


def scalar(cluster: Cluster, sql: str, params: list[Any] | None = None) -> Any:
    with cluster.admin() as conn:
        row = conn.execute(sql.encode(), params or []).fetchone()
        return row[0] if row else None


def rows(cluster: Cluster, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with cluster.admin() as conn:
        return [tuple(r) for r in conn.execute(sql.encode(), params or []).fetchall()]


def wait_until(check: Callable[[], bool], timeout: float = 10.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(step)
    return check()
