# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad9_0001`` and ``AdminIntegrations`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): staff create
an API-key connection (sealed, bound to the client, never plaintext anywhere) and a mailbox channel for a client, with
the provider mocked at the HTTP boundary. Claims, staff checks and workspace boundaries are enforced by the database."""

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response
from sqlalchemy.exc import DBAPIError

from app.admin.integrations import AdminIntegrations
from app.admin.postgres import PostgresAdminTenantRepository
from app.connectors.agentmail import AgentMailProvider
from app.connectors.crypto import SealedSecret
from app.connectors.provider import ToolRegistry
from app.db.tenant_context import ChannelCreate, ConnectionCreate, CredentialRead
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.skills.errors import ConflictError, InvalidReferenceError, UpstreamError
from tests.pg_support import Cluster
from tests.test_agentmail import API
from tests.test_gmail import Google, MockTransport
from tests.test_pg_add_specialist import make, world
from tests.test_pg_add_specialist import run as add_specialist
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_connections import CIPHER, KEY
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

DENIED, INVALID = "42501", "22023"
INBOX = "desk@agentmail.to"


class Rig:
    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.staff, self.tenant, _ = world(cluster)
        self.api = Google()
        self.api.responses[f"{API}/inboxes?"] = Response(200, json={"inboxes": []})
        self.api.responses[f"{API}/inboxes"] = Response(
            200, json={"inbox_id": INBOX, "email": INBOX}
        )
        self.repo = PostgresAdminTenantRepository(cluster.app_engine(pool_size=1), cluster.signer())
        registry = ToolRegistry([AgentMailProvider(MockTransport(self.api))])
        self.service = AdminIntegrations(self.repo, registry, CIPHER)

    def connect(self, label: str = "Desk", key: str = KEY) -> UUID:
        return self.service.connect(self.staff.user, self.tenant, "agentmail", label, key)

    def agent(self) -> UUID:
        add = make(self.tenant)
        assert add_specialist(self.cluster, self.staff.user, add) == "ok"
        return add.agent_id


@pytest.fixture
def rig(pg_cluster: Cluster) -> Rig:
    return Rig(pg_cluster)


def test_staff_connect_stores_a_sealed_key_bound_to_the_client_with_event_and_audit(
    rig: Rig,
) -> None:
    connection = rig.connect()
    c = rig.cluster
    assert count(c, "SELECT count(*) FROM nexoro.connections WHERE id = %s AND tenant_id = %s AND auth_type = 'api_key' AND status = 'active' AND created_by = %s AND connector_id = 'agentmail'", connection, rig.tenant, rig.staff.user) == 1  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.connection_events WHERE connection_id = %s AND event_type = 'created' AND actor_id = %s", connection, rig.staff.user) == 1  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'create_connection' AND admin_user_id = %s AND detail->>'connection_id' = %s::text", rig.staff.user, connection) == 1  # fmt: skip
    with c.admin() as conn:
        key_id, nonce, ciphertext = conn.execute("SELECT key_id, nonce, ciphertext FROM nexoro.connection_credentials WHERE connection_id = %s", [connection]).fetchone()  # fmt: skip
        everything = " ".join(str(r) for t in ("nexoro.audit_logs", "nexoro.connection_events") for r in conn.execute(f"SELECT * FROM {t}").fetchall())  # fmt: skip
    assert (
        KEY.encode() not in bytes(ciphertext) and KEY not in everything
    )  # never plaintext, never in an audit or event row
    opened = json.loads(CIPHER.open(SealedSecret(key_id, bytes(nonce), bytes(ciphertext)), purpose="connection", tenant_id=rig.tenant, record_id=str(connection)))  # fmt: skip
    assert opened["access_token"] == KEY
    with pytest.raises(Exception):  # noqa: B017, PT011 - sealed for this client and connection only
        CIPHER.open(SealedSecret(key_id, bytes(nonce), bytes(ciphertext)), purpose="connection", tenant_id=uuid4(), record_id=str(connection))  # fmt: skip
    assert any(
        "/inboxes" in str(r.url) for r in rig.api.requests
    )  # the key was checked at the provider


def test_a_key_the_provider_refuses_stores_nothing(rig: Rig) -> None:
    rig.api.responses = {f"{API}/inboxes": Response(401, json={"message": "bad key"})}
    with pytest.raises(UpstreamError):
        rig.connect()
    assert (
        count(
            rig.cluster, "SELECT count(*) FROM nexoro.connections WHERE tenant_id = %s", rig.tenant
        )
        == 0
    )


def test_a_shared_and_a_dedicated_channel_are_provisioned_with_the_sealed_key(rig: Rig) -> None:
    connection, agent = rig.connect(), rig.agent()
    channel, address = rig.service.provision_channel(rig.staff.user, rig.tenant, connection, "desk", "Desk", None, False)  # fmt: skip
    assert address == INBOX
    posts = [r for r in rig.api.requests if r.method == "POST" and str(r.url).endswith("/inboxes")]
    assert (
        posts and posts[-1].headers["Authorization"] == f"Bearer {KEY}"
    )  # opened from the sealed credential
    c = rig.cluster
    assert count(c, "SELECT count(*) FROM nexoro.channels WHERE id = %s AND connection_id = %s AND shared AND status = 'active' AND created_by = %s", channel, connection, rig.staff.user) == 1  # fmt: skip
    assert (
        count(c, "SELECT count(*) FROM nexoro.channel_agents WHERE channel_id = %s", channel) == 0
    )
    rig.api.responses[f"{API}/inboxes"] = Response(
        200, json={"inbox_id": "two@agentmail.to", "email": "two@agentmail.to"}
    )
    other, _ = rig.service.provision_channel(
        rig.staff.user, rig.tenant, connection, "two", "Two", agent, True
    )
    assert count(c, "SELECT count(*) FROM nexoro.channels WHERE id = %s AND NOT shared", other) == 1
    assert count(c, "SELECT count(*) FROM nexoro.channel_agents WHERE channel_id = %s AND agent_id = %s AND can_send AND granted_by = %s", other, agent, rig.staff.user) == 1  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'read_credential' AND admin_user_id = %s", rig.staff.user) == 2  # every read is audited  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'create_channel' AND admin_user_id = %s", rig.staff.user) == 2  # fmt: skip


def test_a_shared_channel_that_can_send_a_retired_agent_and_a_foreign_connection_are_refused(
    rig: Rig,
) -> None:
    connection, agent = rig.connect(), rig.agent()
    with pytest.raises(ConflictError):
        rig.service.provision_channel(rig.staff.user, rig.tenant, connection, "x", "X", None, True)  # fmt: skip
    with rig.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [agent])
    with pytest.raises(InvalidReferenceError):
        rig.service.provision_channel(
            rig.staff.user, rig.tenant, connection, "y", "Y", agent, False
        )
    other = Rig(rig.cluster)
    with pytest.raises(InvalidReferenceError):
        rig.service.provision_channel(rig.staff.user, rig.tenant, other.connect(), "z", "Z", None, False)  # another client's connection  # fmt: skip
    assert (
        count(rig.cluster, "SELECT count(*) FROM nexoro.channels WHERE tenant_id = %s", rig.tenant)
        == 0
    )


def test_a_revoked_connection_gives_no_credential_and_no_channel(rig: Rig) -> None:
    connection = rig.connect()
    with rig.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.connections SET status = 'revoked', revoked_at = now() WHERE id = %s", [connection])  # fmt: skip
    with pytest.raises(InvalidReferenceError):
        rig.service.provision_channel(rig.staff.user, rig.tenant, connection, "d", "D", None, False)
    assert not [
        r for r in rig.api.requests if r.method == "POST" and str(r.url).endswith("/inboxes")
    ]


@dataclass(frozen=True)
class Forged:
    inner: Any
    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (self.inner.claim() | self.changes).items() if v is not None}


def raw(
    cluster: Cluster, user: UUID, tenant: UUID, claim: Any, sql: str, args: tuple[Any, ...]
) -> str:
    engine = cluster.app_engine(pool_size=1)
    try:
        with engine.begin() as c:
            txid = c.exec_driver_sql(_TXID).scalar_one()
            c.exec_driver_sql(
                _SET_CONTEXT, (cluster.signer().sign(user, tenant, int(txid), integration=claim),)
            )
            c.exec_driver_sql(sql, args)
        return "ok"
    except DBAPIError as error:
        return str(getattr(error.orig, "sqlstate", None))
    finally:
        engine.dispose()


def test_the_database_refuses_forged_wrong_staff_and_reused_claims(rig: Rig) -> None:
    c, tenant, staff = rig.cluster, rig.tenant, rig.staff.user
    connection = uuid4()
    new = ConnectionCreate(
        tenant, connection, "agentmail", "Desk", ("mail.send",), "k-1", b"n" * 12, b"c" * 40
    )
    args = (
        tenant,
        connection,
        "agentmail",
        "Desk",
        ["mail.send"],
        "k-1",
        b"n" * 12,
        b"c" * 40,
    )
    sql = "SELECT nexoro_admin.create_connection(%s, %s, %s, %s, %s, %s, %s, %s)"
    for changes in ({"label": "Other"}, {"ciphertext_sha256": "0" * 64}, {"nonce_sha256": "0" * 64}, {"scopes": "x"}, {"connector": "gmail"}, {"purpose": "platform_read_credential"}):  # fmt: skip
        assert raw(c, staff, tenant, Forged(new, changes), sql, args) == DENIED, changes
    for who in (Creator(c, admin=False), Creator(c, active=False)):
        assert raw(c, who.user, tenant, new, sql, args) == DENIED
    assert raw(c, staff, tenant, new, sql, args) == "ok"
    assert raw(c, staff, tenant, new, sql, args) != "ok"  # a used claim and an existing id
    assert count(c, "SELECT count(*) FROM nexoro.connections WHERE id = %s", connection) == 1
    read = CredentialRead(tenant, connection)
    rsql = "SELECT nexoro_admin.read_credential(%s, %s)"
    assert (
        raw(
            c, staff, tenant, Forged(read, {"connection": str(uuid4())}), rsql, (tenant, connection)
        )
        == DENIED
    )
    assert raw(c, Creator(c, admin=False).user, tenant, read, rsql, (tenant, connection)) == DENIED
    _, other, _ = world(c)
    assert raw(c, staff, other, CredentialRead(other, connection), rsql, (other, connection)) == INVALID  # another workspace's connection  # fmt: skip
    assert raw(c, staff, tenant, read, rsql, (tenant, connection)) == "ok"
    channel = ChannelCreate(tenant, uuid4(), connection, "agentmail", INBOX, INBOX, None, False)
    csql = "SELECT nexoro_admin.create_channel(%s, %s, %s, %s, %s, %s, %s, %s)"
    cargs = (tenant, channel.channel_id, connection, "agentmail", INBOX, INBOX, None, False)
    for changes in ({"address": "x@y.z"}, {"external_id": "x"}, {"can_send": True}, {"agent": str(uuid4())}, {"connection": str(uuid4())}):  # fmt: skip
        assert raw(c, staff, tenant, Forged(channel, changes), csql, cargs) == DENIED, changes
    assert raw(c, staff, tenant, channel, csql, cargs) == "ok"
    assert raw(c, staff, tenant, channel, csql, cargs) != "ok"


def test_the_application_role_cannot_write_connections_credentials_or_channels_on_its_own(
    rig: Rig,
) -> None:
    connection = rig.connect()
    engine = rig.cluster.app_engine(pool_size=1)
    try:
        for sql, params in (
            ("INSERT INTO nexoro.connections (id, tenant_id, connector_id, label, auth_type, scopes, created_by) VALUES (gen_random_uuid(), %s, 'agentmail', 'x', 'api_key', ARRAY['a'], gen_random_uuid())", (rig.tenant,)),
            ("INSERT INTO nexoro.channels (id, tenant_id, connection_id, kind, provider, external_id, address, shared, created_by) VALUES (gen_random_uuid(), %s, %s, 'email', 'agentmail', 'e', 'e@x.y', true, gen_random_uuid())", (rig.tenant, connection)),
        ):  # fmt: skip
            with pytest.raises(Exception), engine.begin() as c:  # noqa: B017, PT011 - no signed context: refused
                c.exec_driver_sql(sql, params)
    finally:
        engine.dispose()
    assert (
        count(
            rig.cluster, "SELECT count(*) FROM nexoro.connections WHERE tenant_id = %s", rig.tenant
        )
        == 1
    )
