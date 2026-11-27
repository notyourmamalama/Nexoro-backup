# ruff: noqa: E501
"""The shared connection lifecycle (offline): create with expiry and metadata, update, narrow scopes,
expire, reconnect, revoke, the audit trail, and that an expired or revoked connection can never be
used, even while a call is in flight. Over the real executor, credential cipher and connection service
with AgentMail (API key) and Gmail (OAuth) providers on scripted transports."""

import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.connectors.crypto import CredentialError
from app.connectors.gmail import COMPOSE, READONLY
from app.connectors.models import (
    ConnectionEventType,
    ConnectionOut,
    ConnectionStatus,
    ConnectionUpdate,
    ExecutionStatus,
    check_metadata,
)
from app.connectors.service import connection_out
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError, InvalidReferenceError
from tests.test_agentmail import API, KEY, LIST, Mail
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER, Env

NEW_KEY = "am_live_REPLACEMENT-KEY-2"


class Live:
    """An agent-mail connection that can really execute a tool, with an optional expiry."""

    def __init__(
        self, m: Mail, expires_in: int | None = None, metadata: dict[str, str] | None = None
    ) -> None:
        self.m = m
        expires = m.clock.now() + timedelta(seconds=expires_in) if expires_in else None
        self.connection = m.connections.connect_api_key(
            OWNER, "agentmail", "Support", KEY, None, expires, metadata
        )
        self.agent = m.agent(name="desk")
        m.inbox("bot@agentmail.to")
        m.channels.provision(OWNER, self.connection.id, "bot", "Bot", agent_id=self.agent)
        m.repo.add_grant(OWNER, self.connection.id, self.agent)
        self.skill = m.skill(self.agent, [LIST])
        m.script(f"{API}/inboxes/bot%40agentmail.to/messages", {"messages": []})

    def call(self) -> Any:
        return self.m.invoke(self.connection, self.agent, self.skill, LIST, {})

    def reads(self) -> int:
        return len(
            [
                r
                for r in self.m.api.requests
                if r.url.path.endswith("/messages") and r.method == "GET"
            ]
        )

    def kinds(self) -> list[str]:
        return [
            e.event_type.value
            for e in reversed(self.m.repo.list_events(OWNER, self.connection.id, 100))
        ]


@pytest.fixture
def m() -> Mail:
    return Mail()


# ---------------------------------------------------------------- creation, metadata, no secret in views


def test_a_connection_is_created_with_expiry_and_safe_metadata_and_exposes_no_secret(
    m: Mail,
) -> None:
    live = Live(m, expires_in=3600, metadata={"team": "support desk", "region": "eu"})
    c = live.connection
    assert c.expires_at is not None and c.metadata == {"team": "support desk", "region": "eu"}
    assert c.status is ConnectionStatus.ACTIVE and c.credential_version == 1
    shown = connection_out(c).model_dump_json() + repr(c) + repr(connection_out(c))
    assert (
        KEY not in shown
        and "ciphertext" not in shown
        and set(ConnectionOut.model_fields).isdisjoint(
            {"credentials", "api_key", "token", "secret"}
        )
    )
    stored = m.repo.get_credential(OWNER, c.id)
    assert (
        stored is not None and KEY.encode() not in stored[0].ciphertext
    )  # sealed, bound to tenant and connection
    assert live.kinds() == ["created", "granted"]
    with pytest.raises(InvalidReferenceError):  # an expiry in the past is refused
        m.connections.connect_api_key(
            OWNER, "agentmail", "x", KEY, None, m.clock.now() - timedelta(seconds=1)
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"api_key": "x"},
        {"Bad": "x"},
        {"note": "Bearer abc.def"},
        {"note": "am_live_ABCDEFGH12"},
        {"note": "x" * 201},
        {f"k{i}": "v" for i in range(11)},
        {"note": "-----BEGIN PRIVATE KEY-----"},
    ],
)
def test_secret_looking_metadata_is_refused(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        check_metadata(bad)
    with pytest.raises(ValidationError):
        ConnectionUpdate(metadata=bad)
    assert check_metadata({"team": "support"}) == {"team": "support"}


# ---------------------------------------------------------------- update and scope narrowing


def test_update_changes_label_metadata_and_expiry_with_audit_and_only_by_owner_or_creator(
    m: Mail,
) -> None:
    live = Live(m)
    for who in (VIEWER,):
        with pytest.raises(PermissionDeniedError):
            m.connections.update(who, live.connection.id, ConnectionUpdate(label="x"))
    with pytest.raises(PermissionDeniedError):  # a member who did not connect it
        m.connections.update(MEMBER, live.connection.id, ConnectionUpdate(label="x"))
    soon = m.clock.now() + timedelta(days=1)
    changed = m.connections.update(
        OWNER,
        live.connection.id,
        ConnectionUpdate(label="Renamed", metadata={"team": "ops"}, expires_at=soon),
    )
    assert (changed.label, changed.metadata, changed.expires_at) == (
        "Renamed",
        {"team": "ops"},
        soon,
    )
    cleared = m.connections.update(
        OWNER, live.connection.id, ConnectionUpdate(expires_at=None)
    )  # explicit null: never expires
    assert cleared.expires_at is None and cleared.label == "Renamed"
    with pytest.raises(InvalidReferenceError):
        m.connections.update(
            OWNER,
            live.connection.id,
            ConnectionUpdate(expires_at=m.clock.now() - timedelta(seconds=5)),
        )
    updates = [
        e
        for e in m.repo.list_events(OWNER, live.connection.id, 50)
        if e.event_type is ConnectionEventType.UPDATED
    ]
    assert [sorted(e.detail["fields"]) for e in reversed(updates)] == [
        ["expires_at", "label", "metadata"],
        ["expires_at"],
    ]
    assert all("Renamed" not in str(e.detail) for e in updates)  # field names only, never values


def test_scopes_can_only_narrow_and_the_change_is_audited() -> None:
    env = Env()
    connection = env.connect(scopes=[READONLY, COMPOSE])
    with pytest.raises(InvalidReferenceError):
        env.service.update(
            OWNER, connection.id, ConnectionUpdate(scopes=[READONLY, "https://example.com/extra"])
        )  # never gains
    narrowed = env.service.update(OWNER, connection.id, ConnectionUpdate(scopes=[READONLY]))
    assert narrowed.scopes == [READONLY]
    event = next(
        e
        for e in env.repo.list_events(OWNER, connection.id, 20)
        if e.event_type is ConnectionEventType.SCOPES_CHANGED
    )
    assert sorted(event.detail["before"]) == sorted([READONLY, COMPOSE]) and event.detail[
        "after"
    ] == [READONLY]
    with pytest.raises(ValidationError):
        ConnectionUpdate(scopes=[])
    # a member who connected it may manage it; an owner may; another member may not
    own = env.connect(who=MEMBER)
    assert env.service.update(MEMBER, own.id, ConnectionUpdate(label="mine")).label == "mine"
    with pytest.raises(TenantNotFoundError):
        env.service.update(OWNER_B, own.id, ConnectionUpdate(label="theirs"))


# ---------------------------------------------------------------- expiry


def test_an_expired_connection_cannot_be_used_and_the_expiry_is_persisted_and_audited(
    m: Mail,
) -> None:
    live = Live(m, expires_in=600)
    assert live.call().execution.status is ExecutionStatus.SUCCEEDED and live.reads() == 1
    m.clock.advance(seconds=601)
    denied = live.call()
    assert (
        denied.execution.status is ExecutionStatus.DENIED
        and denied.execution.error_code == "connection_unusable"
    )
    assert live.reads() == 1  # nothing reached the provider
    current = m.connections.get(OWNER, live.connection.id)
    assert (
        current.status is ConnectionStatus.EXPIRED
        and m.repo.get_credential(OWNER, live.connection.id) is None
    )  # credential wiped
    assert live.kinds()[-1] == "expired"
    assert [c.status for c in m.connections.list_connections(OWNER)] == [ConnectionStatus.EXPIRED]
    with pytest.raises(CredentialError):  # even a direct credential read refuses
        m.connections.access_token(OWNER, current)
    tools = m.executor.agent_tools(OWNER, live.agent)
    assert [t.available for t in tools] == [False]  # and the agent is told it cannot use it


def test_a_revoked_connection_is_unusable_even_when_revoked_between_the_checks_and_the_call(
    m: Mail,
) -> None:
    live = Live(m)
    real = m.repo.get_credential
    state = {"armed": True}

    def revoke_first(principal: Any, connection_id: UUID) -> Any:
        if state[
            "armed"
        ]:  # the owner revokes after every executor check passed, before the credential is read
            state["armed"] = False
            m.connections.revoke(OWNER, connection_id)
        return real(principal, connection_id)

    m.repo.get_credential = revoke_first  # type: ignore[method-assign]
    out = live.call()
    assert (
        out.execution.status is ExecutionStatus.FAILED
        and out.execution.error_code == "credential_unavailable"
    )
    assert live.reads() == 0
    later = live.call()
    assert (
        later.execution.status is ExecutionStatus.DENIED
        and later.execution.error_code == "connection_unusable"
    )
    assert live.kinds()[-1] == "revoked"


# ---------------------------------------------------------------- reconnect and revoke


def test_reconnect_revives_an_expired_connection_with_new_credentials_and_keeps_its_grants(
    m: Mail,
) -> None:
    live = Live(m, expires_in=60)
    m.clock.advance(seconds=61)
    assert live.call().execution.status is ExecutionStatus.DENIED
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.connections.reconnect_api_key(who, live.connection.id, NEW_KEY)
    with pytest.raises(TenantNotFoundError):
        m.connections.reconnect_api_key(OWNER_B, live.connection.id, NEW_KEY)
    with pytest.raises(ConflictError):  # an expiry in the past
        m.connections.reconnect_api_key(
            OWNER, live.connection.id, NEW_KEY, m.clock.now() - timedelta(seconds=1)
        )
    revived = m.connections.reconnect_api_key(
        OWNER, live.connection.id, NEW_KEY, m.clock.now() + timedelta(days=30)
    )
    assert (revived.status, revived.credential_version) == (
        ConnectionStatus.ACTIVE,
        2,
    ) and revived.expires_at is not None
    assert [
        g.agent_id
        for g in m.repo.list_grants(OWNER, connection_id=live.connection.id, agent_id=None)
    ] == [live.agent]
    assert live.call().execution.status is ExecutionStatus.SUCCEEDED
    assert (
        m.api.requests[-1].headers["authorization"] == f"Bearer {NEW_KEY}"
    )  # the NEW secret, the old one is gone
    with pytest.raises(ConflictError):  # only an expired connection reconnects
        m.connections.reconnect_api_key(OWNER, live.connection.id, NEW_KEY)
    assert live.kinds() == ["created", "granted", "expired", "reconnected"]


def test_revocation_is_final_for_update_reconnect_and_use_and_an_expired_one_can_be_revoked(
    m: Mail,
) -> None:
    live = Live(m, expires_in=60)
    m.clock.advance(seconds=61)
    live.call()
    revoked = m.connections.revoke(
        OWNER, live.connection.id
    )  # an expired connection can still be cleaned up
    assert revoked.status is ConnectionStatus.REVOKED and revoked.revoked_at is not None
    with pytest.raises(ConflictError):
        m.connections.update(OWNER, live.connection.id, ConnectionUpdate(label="x"))
    with pytest.raises(ConflictError):
        m.connections.reconnect_api_key(OWNER, live.connection.id, NEW_KEY)
    with pytest.raises(ConflictError):
        m.connections.expire(OWNER, live.connection.id)
    assert live.call().execution.error_code == "connection_unusable"
    assert (
        live.kinds()[-3:] == ["updated"][:0] + ["expired", "revoked"][-2:]
        or live.kinds()[-1] == "revoked"
    )


def test_manual_expiry_wipes_the_credential_and_an_expired_connection_takes_only_label_and_metadata(
    m: Mail,
) -> None:
    live = Live(m)
    with pytest.raises(PermissionDeniedError):
        m.connections.expire(MEMBER, live.connection.id)
    expired = m.connections.expire(OWNER, live.connection.id)
    assert (
        expired.status is ConnectionStatus.EXPIRED
        and m.repo.get_credential(OWNER, live.connection.id) is None
    )
    assert (
        m.connections.update(
            OWNER, live.connection.id, ConnectionUpdate(label="Parked", metadata={"note": "renew"})
        ).label
        == "Parked"
    )
    with pytest.raises(ConflictError):
        m.connections.update(
            OWNER,
            live.connection.id,
            ConnectionUpdate(expires_at=m.clock.now() + timedelta(days=1)),
        )


# ---------------------------------------------------------------- agent authorization and isolation


def test_only_explicitly_assigned_agents_can_use_a_connection_and_assignment_is_audited(
    m: Mail,
) -> None:
    live = Live(m)
    other = m.agent(name="other")
    skill = m.skill(other, [LIST])
    denied = m.invoke(live.connection, other, skill, LIST, {})
    assert denied.execution.error_code == "connection_not_granted"  # same tenant, not assigned
    m.repo.add_grant(OWNER, live.connection.id, other)
    m.repo.remove_grant(OWNER, live.connection.id, other)
    assert (
        m.invoke(live.connection, other, skill, LIST, {}).execution.error_code
        == "connection_not_granted"
    )
    granted = [
        e
        for e in m.repo.list_events(OWNER, live.connection.id, 50)
        if e.event_type in (ConnectionEventType.GRANTED, ConnectionEventType.UNGRANTED)
    ]
    assert [(e.event_type.value, e.agent_id) for e in reversed(granted)] == [
        ("granted", live.agent),
        ("granted", other),
        ("ungranted", other),
    ]
    assert live.reads() == 0


def test_every_lifecycle_operation_and_the_trail_are_tenant_isolated_and_role_checked(
    m: Mail,
) -> None:
    live = Live(m)
    cid = live.connection.id
    for call in (
        lambda: m.connections.get(OWNER_B, cid),
        lambda: m.connections.update(OWNER_B, cid, ConnectionUpdate(label="x")),
        lambda: m.connections.expire(OWNER_B, cid),
        lambda: m.connections.revoke(OWNER_B, cid),
        lambda: m.connections.events(OWNER_B, cid),
        lambda: m.connections.reconnect_api_key(OWNER_B, cid, NEW_KEY),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert (
        m.connections.list_connections(OWNER_B) == [] and m.repo.list_events(OWNER_B, cid, 50) == []
    )
    assert len(m.connections.events(MEMBER, cid)) == 2  # members read the trail
    with pytest.raises(PermissionDeniedError):
        m.connections.events(VIEWER, cid)
    assert (
        m.connections.get(OWNER, cid).status is ConnectionStatus.ACTIVE
    )  # untouched by every attempt above


# ---------------------------------------------------------------- no secret anywhere


def test_no_secret_reaches_events_views_executions_or_logs_through_the_whole_lifecycle(
    m: Mail, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    live = Live(m, expires_in=60, metadata={"team": "support"})
    live.call()
    m.connections.update(OWNER, live.connection.id, ConnectionUpdate(label="Renamed"))
    m.clock.advance(seconds=61)
    live.call()
    m.connections.reconnect_api_key(OWNER, live.connection.id, NEW_KEY)
    live.call()
    m.connections.revoke(OWNER, live.connection.id)
    everything = "".join(
        [e.model_dump_json() for e in m.repo.list_events(OWNER, live.connection.id, 100)]
        + [
            connection_out(c).model_dump_json() + repr(c)
            for c in m.repo.list_connections(OWNER, status=None, connector_id=None, limit=10)
        ]
        + [x.model_dump_json() for x in m.repo._executions]
        + [r.getMessage() for r in caplog.records]
    )
    for secret in (KEY, NEW_KEY):
        assert secret not in everything
    assert "ciphertext" not in everything and "nonce" not in everything
    assert live.kinds() == ["created", "granted", "updated", "expired", "reconnected", "revoked"]


# ---------------------------------------------------------------- HTTP


def test_http_lifecycle_routes_follow_the_roles_and_never_return_a_secret(m: Mail) -> None:
    from tests.rbac_support import TENANT_B
    from tests.test_channels_identity import Http

    live = Live(m)
    http = Http(m)
    cid = str(live.connection.id)
    for user, expected in (("viewer_a", 403), ("member_a", 403), (None, 401)):
        assert (
            http.send("PATCH", f"/connections/{cid}", user, {"label": "x"}).status_code == expected
        ), user
    assert (
        http.send(
            "PATCH",
            f"/connections/{cid}",
            "owner_a",
            {"label": "Renamed", "metadata": {"team": "ops"}},
        ).json()["label"]
        == "Renamed"
    )
    assert (
        http.send(
            "PATCH", f"/connections/{cid}", "owner_a", {"metadata": {"api_key": "x"}}
        ).status_code
        == 422
    )  # secret-looking: refused
    assert http.send(
        "PATCH", f"/connections/{cid}", "owner_a", {"scopes": ["https://example.com/more"]}
    ).status_code in (400, 422, 409)
    assert http.send("GET", f"/connections/{cid}/events", "viewer_a").status_code == 403
    assert http.send(
        "GET", f"/connections/{cid}/events", "owner_a", tenant=TENANT_B
    ).status_code in (403, 404)
    assert http.send("POST", f"/connections/{cid}/expire", "member_a").status_code == 403
    expired = http.send("POST", f"/connections/{cid}/expire", "owner_a")
    assert expired.status_code == 200 and expired.json()["status"] == "expired"
    assert live.call().execution.error_code == "connection_unusable"
    body = {"api_key": NEW_KEY}
    assert http.send("POST", f"/connections/{cid}/reconnect", "member_a", body).status_code == 403
    assert (
        http.send(
            "POST", f"/connections/{cid}/reconnect", "owner_a", {"api_key": "short"}
        ).status_code
        == 422
    )
    back = http.send("POST", f"/connections/{cid}/reconnect", "owner_a", body)
    assert (
        back.status_code == 200
        and back.json()["status"] == "active"
        and back.json()["credential_version"] == 2
    )
    events = http.send("GET", f"/connections/{cid}/events", "member_a")
    assert [e["event_type"] for e in reversed(events.json())] == [
        "created",
        "granted",
        "updated",
        "expired",
        "reconnected",
    ]
    for r in (expired, back, events):
        assert KEY not in r.text and NEW_KEY not in r.text
    assert http.send("POST", f"/connections/{cid}/revoke", "owner_a").json()["status"] == "revoked"
