# ruff: noqa: E501, S608
"""The viewer seed on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the result is accepted by the
worker's own identity check, and every refusal leaves the database as it was."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.core.security.service_identity import ServiceIdentities, ServiceTarget
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.principal_context import ContextKey, PrincipalContextSigner
from app.db.seed_viewer import FUNCTION, TABLES, seed_statements
from tests.pg_support import KEY_ID, KEY_SECRET, Cluster, add_member, provisioned_cluster, scalar
from tests.test_pg_integration import _binaries

pytestmark = pytest.mark.pgreal


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    """Its own cluster: the tool requires exactly ONE platform admin, and the shared one collects many."""
    own = provisioned_cluster(_binaries())
    try:
        with own.admin() as conn:
            conn.execute("INSERT INTO nexoro.users (id, is_platform_admin) VALUES (%s, true)", [uuid4()])  # fmt: skip
        yield own
    finally:
        own.stop()


def state(cluster: Cluster) -> tuple[Any, ...]:
    counts = tuple(scalar(cluster, f"SELECT count(*) FROM {t}") for t in TABLES)
    forced = scalar(cluster, "SELECT count(*) FROM pg_class WHERE oid = ANY(%s::regclass[]) AND relrowsecurity AND relforcerowsecurity", [list(TABLES)])  # fmt: skip
    return (*counts, forced)


def refused(cluster: Cluster, tenant: UUID, user: UUID, why: str) -> None:
    before = state(cluster)
    with pytest.raises(psycopg.Error, match=why):
        cluster.run_statements(seed_statements(tenant, user))
    assert state(cluster) == before and before[-1] == len(TABLES)


def test_the_seeded_viewer_is_accepted_by_the_identity_check_and_only_for_its_client(
    cluster: Cluster,
) -> None:
    tenant, other, user = add_member(cluster).tenant, add_member(cluster).tenant, uuid4()
    before = state(cluster)
    cluster.run_statements(seed_statements(tenant, user))
    after = state(cluster)
    assert after == (before[0], before[1] + 1, before[2] + 1, before[3] + 1, len(TABLES))
    assert scalar(cluster, "SELECT detail->>'tenant_id' FROM nexoro.audit_logs WHERE function = %s AND detail->>'service_user' = %s", [FUNCTION, str(user)]) == str(tenant)  # fmt: skip

    engine = cluster.app_engine(pool_size=1)
    try:
        signer = PrincipalContextSigner(ContextKey(KEY_ID, KEY_SECRET))
        users = PostgresUserDirectory(engine, signer)
        memberships = PostgresMembershipDirectory(engine, signer)

        def resolve(t: UUID) -> Any:
            return ServiceIdentities([ServiceTarget(t, user)], users, memberships).resolve(t)

        assert resolve(tenant).principal.user_id == user
        assert resolve(other) is None
    finally:
        engine.dispose()

    refused(cluster, tenant, user, "the user row already exists")
    refused(cluster, tenant, uuid4(), "already has a viewer")


def test_unknown_or_suspended_clients_and_existing_users_are_refused(cluster: Cluster) -> None:
    owner = add_member(cluster)
    refused(cluster, uuid4(), uuid4(), "does not exist or is not active")
    refused(cluster, owner.tenant, owner.user, "the user row already exists")
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tenants SET status = 'suspended' WHERE id = %s", [owner.tenant])
    refused(cluster, owner.tenant, uuid4(), "does not exist or is not active")


def test_a_second_platform_admin_is_refused_and_changes_nothing(cluster: Cluster) -> None:
    tenant, second = add_member(cluster).tenant, uuid4()
    with cluster.admin() as conn:
        conn.execute("INSERT INTO nexoro.users (id, is_platform_admin) VALUES (%s, true)", [second])
    try:
        refused(cluster, tenant, uuid4(), "exactly one active platform admin")
    finally:
        with cluster.admin() as conn:
            conn.execute("DELETE FROM nexoro.users WHERE id = %s", [second])
