"""S6-T10: the customer's OAuth lifecycle against a FAKE Google (the transport is in memory)."""

import logging
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import Response

from app.connectors import gmail
from app.connectors.gmail import COMPOSE, READONLY
from app.connectors.models import ConnectionStatus, OAuthComplete, OAuthStart
from app.connectors.provider import ProviderError
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import AccountError, ConflictError, InvalidReferenceError, UpstreamError
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_connectors import ACCESS, MEMBER, OWNER, OWNER_B, REFRESH, Env

SCOPES = sorted([READONLY, COMPOSE])


@pytest.fixture
def env() -> Env:
    return Env()


def start(env: Env, who: Any = OWNER, **extra: Any) -> str:
    started = env.service.start_oauth(
        who, OAuthStart(connector_id="gmail", scopes=SCOPES, label="Inbox", **extra)
    )
    return parse_qs(urlparse(started.authorization_url).query)["state"][0]


def finish(env: Env, state: str, who: Any = OWNER) -> Any:
    return env.service.complete_oauth(who, OAuthComplete(state=state, code="auth-code"))


def expired(env: Env) -> Any:
    connection = env.connect(scopes=SCOPES)
    return env.service.expire(OWNER, connection.id)


def exchanges(env: Env) -> int:
    return len([r for r in env.google.requests if str(r.url) == gmail.TOKEN_URL])


def revocation(env: Env, connection_id: Any) -> str:
    events = env.service.events(OWNER, connection_id)
    return next(e.detail["provider_revocation"] for e in events if e.event_type == "revoked")


def test_connect_starts_with_state_and_pkce_and_a_valid_callback_stores_it_sealed(env: Env) -> None:
    started = env.service.start_oauth(
        OWNER, OAuthStart(connector_id="gmail", scopes=SCOPES, label="Inbox")
    )
    query = parse_qs(urlparse(started.authorization_url).query)
    assert query["code_challenge_method"] == ["S256"] and query["state"][0]
    env.tokens(SCOPES)
    connection = finish(env, query["state"][0])
    assert connection.status is ConnectionStatus.ACTIVE
    sealed = env.repo._credentials[(TENANT_A, connection.id)]
    assert REFRESH.encode() not in sealed.ciphertext


def test_a_forged_replayed_or_foreign_state_is_refused_without_an_exchange(env: Env) -> None:
    env.tokens(SCOPES)
    state = start(env)
    for bad, who in (("x" * 43, OWNER), (state, OWNER_B), (state, MEMBER)):
        with pytest.raises(ConflictError):
            finish(env, bad, who)
    assert exchanges(env) == 0
    finish(env, state)
    with pytest.raises(ConflictError):
        finish(env, state)  # replay
    assert exchanges(env) == 1


def test_an_expired_authorization_is_refused(env: Env) -> None:
    state = start(env)
    env.clock.advance(seconds=601)
    with pytest.raises(ConflictError):
        finish(env, state)
    assert exchanges(env) == 0 and env.service.list_connections(OWNER) == []


def test_reconnect_revives_the_same_connection_with_its_grants(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    agent = env.agent()
    env.service.grant(OWNER, connection.id, agent)
    env.service.expire(OWNER, connection.id)
    env.tokens(SCOPES, access="ya29.NEW")
    revived = finish(env, start(env, connection_id=connection.id))
    assert revived.id == connection.id and revived.status is ConnectionStatus.ACTIVE
    assert [g.agent_id for g in env.service.grants(OWNER, connection.id)] == [agent]
    assert env.service.access_token(OWNER, revived) == "ya29.NEW"
    assert len(env.service.list_connections(OWNER)) == 1


def test_a_failed_or_narrower_reconnect_leaves_it_expired(env: Env) -> None:
    connection = expired(env)
    state = start(env, connection_id=connection.id)
    env.google.responses[gmail.TOKEN_URL] = Response(500)
    with pytest.raises(UpstreamError):
        finish(env, state)
    env.tokens([READONLY])  # the person unticked a permission
    with pytest.raises(InvalidReferenceError):
        finish(env, start(env, connection_id=connection.id))
    assert env.service.get(OWNER, connection.id).status is ConnectionStatus.EXPIRED
    assert (TENANT_A, connection.id) not in env.repo._credentials


def test_only_an_undisconnected_connection_of_this_tenant_can_be_reconnected(env: Env) -> None:
    live = env.connect(scopes=SCOPES)
    env.service.expire(OWNER, live.id)
    with pytest.raises(TenantNotFoundError):
        start(env, OWNER_B, connection_id=live.id)
    state = start(env, connection_id=live.id)
    env.service.revoke(OWNER, live.id)  # disconnected while the person was at the provider
    before = exchanges(env)
    with pytest.raises(ConflictError):
        finish(env, state)
    assert exchanges(env) == before  # no token was even asked for


def test_disconnect_records_a_confirmed_revocation_and_ends_use(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    assert env.service.revoke(OWNER, connection.id).status is ConnectionStatus.REVOKED
    assert revocation(env, connection.id) == "confirmed"
    with pytest.raises(Exception, match="credential unavailable"):
        env.service.access_token(OWNER, env.service.get(OWNER, connection.id))


@pytest.mark.parametrize("status", [400, 500])
def test_a_refused_revocation_is_recorded_unconfirmed_and_still_disconnects(
    env: Env, status: int
) -> None:
    connection = env.connect(scopes=SCOPES)
    env.google.responses[gmail.REVOKE_URL] = Response(status)
    assert env.service.revoke(OWNER, connection.id).status is ConnectionStatus.REVOKED
    assert revocation(env, connection.id) == "unconfirmed"
    assert (TENANT_A, connection.id) not in env.repo._credentials


def test_disconnecting_an_expired_connection_confirms_nothing(env: Env) -> None:
    connection = expired(env)
    env.service.revoke(OWNER, connection.id)
    assert revocation(env, connection.id) == "unconfirmed"
    assert not [r for r in env.google.requests if str(r.url) == gmail.REVOKE_URL]


def test_another_tenant_can_neither_read_nor_disconnect(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    for path in ("", "/events"):
        url = f"/connections/{connection.id}{path}"
        assert env.send("GET", TENANT_B, url, "viewer_a").status_code == 404
    url = f"/connections/{connection.id}/revoke"
    assert env.send("POST", TENANT_B, url, "viewer_a").status_code == 404
    assert env.service.get(OWNER, connection.id).status is ConnectionStatus.ACTIVE


def test_no_token_code_or_state_reaches_a_log_or_a_response(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    env.tokens(SCOPES)
    state = start(env)
    made = env.send(
        "POST", TENANT_A, "/connections/oauth/complete", "owner_a",
        {"state": state, "code": "secret-auth-code"},
    )  # fmt: skip
    assert made.status_code == 201
    env.google.responses[gmail.REVOKE_URL] = Response(500)
    cid = made.json()["id"]
    texts = [
        made.text,
        env.send("POST", TENANT_A, f"/connections/{cid}/revoke", "owner_a").text,
        env.send("GET", TENANT_A, f"/connections/{cid}/events", "owner_a").text,
        caplog.text,
    ]
    for secret in (ACCESS, REFRESH, "secret-auth-code", state):
        assert not any(secret in t for t in texts)


def test_google_revoke_raises_unless_google_says_ok(env: Env) -> None:
    env.google.responses[gmail.REVOKE_URL] = Response(400, json={"error": "invalid_token"})
    with pytest.raises(ProviderError):
        env.provider.revoke("t")


def test_a_refused_refresh_is_recorded_on_the_call_and_changes_nothing_stored(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    credential = env.repo._credentials[(TENANT_A, connection.id)]
    events = env.service.events(OWNER, connection.id)
    env.clock.advance(seconds=3600)
    env.google.responses[gmail.TOKEN_URL] = Response(400, json={"error": "invalid_grant"})
    execution = env.invoke(connection.id, agent, skill).execution
    assert execution.error_code == "refresh_refused"
    after = env.service.get(OWNER, connection.id)
    assert after.status is ConnectionStatus.ACTIVE and after == connection
    assert env.repo._credentials[(TENANT_A, connection.id)] == credential
    new = [e for e in env.service.events(OWNER, connection.id) if e not in events]
    assert {e.event_type for e in new} <= {"granted"}  # the helper's grant, nothing about tokens

    env.google.responses[gmail.TOKEN_URL] = Response(503)  # an outage is not a refusal
    assert env.invoke(connection.id, agent, skill).execution.error_code == "provider_unavailable"


def test_an_active_connection_can_be_reauthorised_keeping_its_grants(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    agent = env.agent()
    env.service.grant(OWNER, connection.id, agent)
    credential = env.repo._credentials[(TENANT_A, connection.id)]

    state = start(env, connection_id=connection.id)
    env.google.responses[gmail.TOKEN_URL] = Response(400, json={"error": "invalid_grant"})
    with pytest.raises(UpstreamError):
        finish(env, state)
    assert env.service.get(OWNER, connection.id) == connection
    assert env.repo._credentials[(TENANT_A, connection.id)] == credential

    state = start(env, connection_id=connection.id)
    env.tokens(SCOPES, access="ya29.AGAIN")
    again = finish(env, state)
    assert (again.id, again.status, again.credential_version) == (
        connection.id,
        ConnectionStatus.ACTIVE,
        2,
    )
    assert env.service.access_token(OWNER, again) == "ya29.AGAIN"
    assert [g.agent_id for g in env.service.grants(OWNER, connection.id)] == [agent]
    with pytest.raises(PermissionDeniedError):
        start(env, MEMBER, connection_id=connection.id)  # not theirs


# ---------------------------------------------------------------- the same Google account

PROFILE = f"{gmail.API}/profile"


def revocations_sent(env: Env) -> int:
    return len([r for r in env.google.requests if str(r.url) == gmail.REVOKE_URL])


def refused(env: Env, connection_id: Any) -> str:
    """Reauthorise and expect a refusal that leaves everything stored as it was."""
    before = env.service.get(OWNER, connection_id)
    credential = env.repo._credentials.get((TENANT_A, connection_id))
    grants = env.service.grants(OWNER, connection_id)
    events = env.service.events(OWNER, connection_id)
    env.tokens(SCOPES, access="ya29.OTHER", refresh="1//OTHER")
    with pytest.raises(AccountError) as error:
        finish(env, start(env, connection_id=connection_id))
    assert env.service.get(OWNER, connection_id) == before
    assert env.repo._credentials.get((TENANT_A, connection_id)) == credential
    assert env.service.grants(OWNER, connection_id) == grants
    assert env.service.events(OWNER, connection_id) == events
    assert revocations_sent(env) == 0  # revoking could end the other account's own connections
    return error.value.code


@pytest.mark.parametrize("lapse", [False, True])
def test_a_different_account_cannot_take_over_a_connection(env: Env, lapse: bool) -> None:
    connection = env.connect(scopes=SCOPES)
    env.service.grant(OWNER, connection.id, env.agent())
    if lapse:
        env.service.expire(OWNER, connection.id)
    env.account("intruder@example.com")
    assert refused(env, connection.id) == "account_mismatch"
    env.account("Owner@Example.com")  # the provider's own answer, compared without regard to case
    env.tokens(SCOPES, access="ya29.SAME")
    assert finish(env, start(env, connection_id=connection.id)).id == connection.id


def test_a_failed_account_lookup_refuses_the_reconnect(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    env.google.responses[PROFILE] = Response(503)
    assert refused(env, connection.id) == "account_unavailable"


def test_a_connection_made_without_an_identity(env: Env) -> None:
    """An older connection: still active, it is asked who it is now; lapsed, nothing can say."""
    env.google.responses[PROFILE] = Response(503)
    old = env.connect(scopes=SCOPES)  # connects, with no identity recorded
    assert env.repo.connected_account(OWNER, old.id) is None
    env.account("owner@example.com")
    env.tokens(SCOPES, access="ya29.SAME")
    assert finish(env, start(env, connection_id=old.id)).id == old.id
    env.service.expire(OWNER, old.id)
    assert refused(env, old.id) == "account_unknown"


def test_the_account_is_stored_only_as_a_fingerprint(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    recorded = env.repo.connected_account(OWNER, connection.id)
    assert recorded is not None and len(recorded) == 64
    assert "owner@example.com" not in str(env.service.events(OWNER, connection.id))


def test_the_refusal_reaches_the_caller_as_a_fixed_code(env: Env) -> None:
    connection = env.connect(scopes=SCOPES)
    state = start(env, connection_id=connection.id)
    env.account("intruder@example.com")
    answer = env.send(
        "POST", TENANT_A, "/connections/oauth/complete", "owner_a",
        {"state": state, "code": "c"},
    )  # fmt: skip
    if answer.status_code != 409 or answer.json() != {"detail": "account_mismatch"}:
        raise AssertionError(answer.status_code)


# ---------------------------------------------------------------- shared accounts


def test_disconnecting_one_of_two_connections_on_an_account_revokes_nothing_at_google(
    env: Env,
) -> None:
    first, second = env.connect(scopes=SCOPES), env.connect(scopes=SCOPES)
    env.service.revoke(OWNER, first.id)
    assert revocations_sent(env) == 0 and revocation(env, first.id) == "shared"
    assert env.service.get(OWNER, second.id).status is ConnectionStatus.ACTIVE
    env.service.revoke(OWNER, second.id)  # the last one on the account: now it is ended there
    assert revocations_sent(env) == 1 and revocation(env, second.id) == "confirmed"


def test_connections_on_different_accounts_are_revoked_as_usual(env: Env) -> None:
    first = env.connect(scopes=SCOPES)
    env.account("second@example.com")
    env.connect(scopes=SCOPES)
    env.service.revoke(OWNER, first.id)
    assert revocations_sent(env) == 1 and revocation(env, first.id) == "confirmed"


def test_an_unidentified_sibling_counts_as_shared(env: Env) -> None:
    first = env.connect(scopes=SCOPES)
    env.google.responses[PROFILE] = Response(503)
    env.connect(scopes=SCOPES)
    env.service.revoke(OWNER, first.id)
    assert revocations_sent(env) == 0 and revocation(env, first.id) == "shared"


def test_giving_up_a_sign_in_does_not_end_a_live_connection(env: Env) -> None:
    live = env.connect(scopes=SCOPES)
    env.tokens([READONLY])  # a permission was unticked
    with pytest.raises(InvalidReferenceError):
        finish(env, start(env, connection_id=live.id))
    assert revocations_sent(env) == 0
