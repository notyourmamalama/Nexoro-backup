# ruff: noqa: E501
"""Connectors, connections, tools, the execution boundary and their API (offline).

Everything runs against the in-memory repositories and the real Gmail provider on a mocked Google
(``tests.test_gmail.Google``). Nothing touches a network or a database."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import Response

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.api.client.agents import get_agent_repository
from app.api.client.skills import get_skill_repository
from app.connectors import gmail
from app.connectors.crypto import CredentialCipher, CredentialKey
from app.connectors.executor import ToolExecutor
from app.connectors.gmail import COMPOSE, READONLY, GmailProvider
from app.connectors.models import (
    ConnectionStatus,
    ExecutionStatus,
    InvokeRequest,
    OAuthComplete,
    OAuthStart,
)
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.repository import InMemoryRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
    TenantScope,
)
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.skills.errors import ConflictError, InvalidReferenceError, UpstreamError
from app.skills.models import SkillCreate
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.models import TaskCancel, TaskCreate
from app.tasks.repository import InMemoryRepository as InMemoryTaskRepository
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A, TENANT_B, USER_ID, World, build_world
from tests.test_gmail import CONFIG, Google, MockTransport

MEMBER_A = UUID("00000000-0000-4000-8000-000000000011")
VIEWER_A = UUID("00000000-0000-4000-8000-000000000012")
ACCESS, REFRESH = "ya29.ACCESS-SECRET-1", "1//REFRESH-SECRET-1"
K1 = CredentialKey("k-1", bytes(range(32)))
K2 = CredentialKey("k-2", bytes(range(32, 64)))
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}


def principal(tenant: UUID, role: TenantRole, user: UUID = USER_ID) -> TenantPrincipal:
    return TenantPrincipal(user_id=user, tenant=TenantScope(tenant, role))


OWNER = principal(TENANT_A, TenantRole.OWNER)
MEMBER = principal(TENANT_A, TenantRole.MEMBER, MEMBER_A)
VIEWER = principal(TENANT_A, TenantRole.VIEWER, VIEWER_A)
OWNER_B = principal(TENANT_B, TenantRole.OWNER, VIEWER_A)  # viewer_a OWNS tenant B


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


class Env:
    def __init__(
        self,
        *,
        provider_cls: type[GmailProvider] = GmailProvider,
        cipher: CredentialCipher | None = None,
    ) -> None:
        self.clock = Clock()
        self.google = Google()
        self.provider = provider_cls(CONFIG, MockTransport(self.google), clock=self.clock.now)
        self.registry = ToolRegistry([self.provider])
        self.cipher = cipher or CredentialCipher(K1)
        self.repo = InMemoryRepository(self.clock.now)
        self.agents = InMemoryAgentRepository(self.clock.now)
        self.skills = InMemorySkillRepository(self.clock.now)
        self.task_repo = InMemoryTaskRepository(self.clock.now)
        self.service = ConnectionService(
            self.repo, self.registry, self.cipher, self.clock.now, agents=self.agents
        )
        self.executor = ToolExecutor(
            self.repo, self.registry, self.service, self.agents, self.skills, self.task_repo
        )
        self.w: World = build_world()
        self._wire()

    def make_executor(self, *, sandboxes: Any = None, usage: Any = None) -> ToolExecutor:
        """An executor over this env's stores. Without ``sandboxes`` it is the unit-test double (it
        does not enforce contexts); the production wiring refuses such an executor."""
        return ToolExecutor(
            self.repo, self.registry, self.service, self.agents, self.skills, self.task_repo,
            sandboxes=sandboxes, usage=usage,
        )  # fmt: skip

    def _wire(self) -> None:
        app = self.w.app
        app.dependency_overrides[get_agent_repository] = lambda: self.agents
        app.dependency_overrides[get_skill_repository] = lambda: self.skills
        app.state.connector_repository = self.repo
        app.state.tool_registry = self.registry
        app.state.credential_cipher = self.cipher
        app.state.task_repository = self.task_repo
        self.w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)
        self.w.memberships.add(VIEWER_A, TENANT_B, TenantRole.OWNER)
        self.google.responses[gmail.REVOKE_URL] = Response(200)
        self.account("owner@example.com")

    # ------------------------------------------------------------------ setup helpers

    def send(
        self, method: str, tenant: UUID | str, path: str, user: str | None, body: object = None
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.w.tokens[user]}"} if user else {}
        url = f"/api/v1/client/tenants/{tenant}{path}"
        response: Response = self.w.client.request(method, url, headers=headers, json=body)
        return response

    def account(self, address: str) -> None:
        """Who the fake Google says every token belongs to."""
        self.google.responses[f"{gmail.API}/profile"] = Response(
            200, json={"emailAddress": address}
        )

    def tokens(
        self, scopes: list[str], access: str = ACCESS, refresh: str | None = REFRESH
    ) -> None:
        body: dict[str, Any] = {
            "access_token": access,
            "expires_in": 3600,
            "scope": " ".join(scopes),
        }
        if refresh:
            body["refresh_token"] = refresh
        self.google.responses[gmail.TOKEN_URL] = Response(200, json=body)

    def connect(
        self,
        who: TenantPrincipal = OWNER,
        scopes: list[str] | None = None,
        granted: list[str] | None = None,
        label: str = "Support inbox",
    ) -> Any:
        scopes = scopes or [READONLY, COMPOSE]
        self.tokens(granted or scopes)
        started = self.service.start_oauth(
            who, OAuthStart(connector_id="gmail", scopes=scopes, label=label)
        )
        state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
        return self.service.complete_oauth(who, OAuthComplete(state=state, code="auth-code"))

    def agent(self, who: TenantPrincipal = OWNER, *, enabled: bool = True) -> UUID:
        made = AgentService(self.agents).create(
            who, AgentCreate(name="a", instructions="x", enabled=enabled)
        )
        return made.id

    def skill(self, agent: UUID, tools: list[str], who: TenantPrincipal = OWNER) -> UUID:
        created = self.skills.create_skill(
            who,
            SkillCreate(
                name="S",
                instructions="Do the thing.",
                required_tools=[{"name": t} for t in tools],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        self.skills.assign(who, agent, created.id, 1)
        return created.id

    def invoke(
        self,
        connection: UUID,
        agent: UUID,
        skill: UUID,
        tool: str = "gmail.search_messages",
        args: dict[str, Any] | None = None,
        who: TenantPrincipal = OWNER,
        task: UUID | None = None,
        granted: bool = True,
        scoped: bool = True,
    ) -> Any:
        """Invoke; by default the agent is first granted the connection (when both are the caller's)
        and given a task declaring just this tool, so tests of other rules need not repeat that.
        ``granted=False`` leaves the grants alone; ``scoped=False`` names no task."""
        if scoped and task is None:
            tasks = TaskService(self.task_repo, self.agents, self.skills, None)  # type: ignore[arg-type]
            task = tasks.create(who, TaskCreate(title="t", agent_id=agent, tool_scope=[tool])).id
        if (
            granted
            and self.repo.get_connection(who, connection)
            and self.agents.get(who, agent)
            and not self.repo.list_grants(who, connection_id=connection, agent_id=agent)
        ):
            self.repo.add_grant(who, connection, agent)
        return self.executor.invoke(
            who,
            InvokeRequest(
                tool_id=tool,
                connection_id=connection,
                agent_id=agent,
                skill_id=skill,
                task_id=task,
                input=args if args is not None else {"query": "is:unread"},
            ),
        )

    def gmail_ok(self) -> None:
        self.google.responses[f"{gmail.API}/messages"] = Response(
            200, json={"messages": [{"id": "m1", "threadId": "t1"}], "resultSizeEstimate": 1}
        )

    def gmail_calls(self) -> list[httpx.Request]:
        """Calls made to use the mailbox: the account lookup at sign-in is not one."""
        return [
            r
            for r in self.google.requests
            if str(r.url).startswith(gmail.API) and not r.url.path.endswith("/profile")
        ]


@pytest.fixture
def env() -> Env:
    return Env()


# ---------------------------------------------------------------------------- catalog


def test_the_catalog_lists_the_registered_connector_with_its_scopes_and_state(env: Env) -> None:
    [connector] = env.send("GET", TENANT_A, "/connectors", "viewer_a").json()  # every member
    assert connector["id"] == "gmail" and connector["auth_type"] == "oauth2"
    assert (
        set(connector["scopes"]) == {READONLY, COMPOSE, gmail.SEND}
        and connector["configured"] is True
    )
    assert "client_secret" not in str(connector) and CONFIG.client_secret not in str(connector)


def test_tools_are_listed_and_inspectable_with_schemas_scopes_and_version(env: Env) -> None:
    tools = env.send("GET", TENANT_A, "/tools", "member_a").json()
    assert [t["id"] for t in tools] == [
        "gmail.create_draft",
        "gmail.get_message",
        "gmail.list_messages",
        "gmail.search_messages",
        "gmail.send_message",
    ]
    one = env.send("GET", TENANT_A, "/tools/gmail.search_messages", "viewer_a").json()
    assert one["version"] == 1 and one["enabled"] is True and one["required_scopes"] == [READONLY]
    assert one["input_schema"]["required"] == ["query"] and one["output_schema"]["type"] == "object"
    assert [
        t["id"] for t in env.send("GET", TENANT_A, "/tools?connector_id=nope", "owner_a").json()
    ] == []
    assert env.send("GET", TENANT_A, "/tools/gmail.delete_message", "owner_a").status_code == 404


# ---------------------------------------------------------------------------- OAuth and scopes


def test_starting_oauth_uses_pkce_a_hashed_single_use_state_and_stores_no_plaintext(
    env: Env,
) -> None:
    started = env.send(
        "POST",
        TENANT_A,
        "/connections/oauth/start",
        "member_a",
        {"connector_id": "gmail", "scopes": [READONLY], "label": "Inbox"},
    )
    assert started.status_code == 200
    query = parse_qs(urlparse(started.json()["authorization_url"]).query)
    state, challenge = query["state"][0], query["code_challenge"][0]
    assert query["code_challenge_method"] == ["S256"] and query["redirect_uri"] == [
        CONFIG.redirect_uri
    ]
    assert query["scope"] == [READONLY] and len(state) >= 40 and len(challenge) == 43
    [(stored, _)] = env.repo._states.values()
    assert state not in stored.state_hash and len(stored.state_hash) == 64  # only a hash
    assert stored.user_id == MEMBER_A and stored.tenant_id == TENANT_A
    assert stored.scopes == [READONLY] and stored.verifier.ciphertext  # the PKCE verifier is sealed


def test_scopes_are_validated_against_what_the_connector_offers(env: Env) -> None:
    for scopes in (
        ["https://mail.google.com/"],  # the full mailbox is never offered
        ["https://www.googleapis.com/auth/gmail.modify"],
        [READONLY, "https://www.googleapis.com/auth/drive"],
    ):
        with pytest.raises(InvalidReferenceError):
            env.service.start_oauth(
                OWNER, OAuthStart(connector_id="gmail", scopes=scopes, label="x")
            )
    for body in (
        {"connector_id": "gmail", "scopes": [], "label": "x"},
        {"connector_id": "gmail", "scopes": [READONLY], "label": ""},
        {"connector_id": "gmail", "scopes": [READONLY], "label": "x", "tenant_id": str(TENANT_B)},
    ):
        assert (
            env.send("POST", TENANT_A, "/connections/oauth/start", "owner_a", body).status_code
            == 422
        )
    with pytest.raises(TenantNotFoundError):
        env.service.start_oauth(
            OWNER, OAuthStart(connector_id="nope", scopes=[READONLY], label="x")
        )
    assert env.repo._states == {}  # nothing was started


def test_connecting_fails_closed_without_a_credential_key_or_oauth_application() -> None:
    keyless = Env()
    keyless.service = ConnectionService(
        keyless.repo, keyless.registry, None, keyless.clock.now, agents=keyless.agents
    )
    with pytest.raises(InfrastructureUnavailableError):
        keyless.service.start_oauth(
            OWNER, OAuthStart(connector_id="gmail", scopes=[READONLY], label="x")
        )
    unconfigured = Env()
    unconfigured.service = ConnectionService(
        unconfigured.repo,
        ToolRegistry([GmailProvider(None)]),
        unconfigured.cipher,
        unconfigured.clock.now,
        agents=unconfigured.agents,
    )
    with pytest.raises(InfrastructureUnavailableError):
        unconfigured.service.start_oauth(
            OWNER, OAuthStart(connector_id="gmail", scopes=[READONLY], label="x")
        )
    over_http = Env()
    over_http.w.app.state.credential_cipher = None
    response = over_http.send(
        "POST",
        TENANT_A,
        "/connections/oauth/start",
        "owner_a",
        {"connector_id": "gmail", "scopes": [READONLY], "label": "x"},
    )
    assert response.status_code == 503 and response.json() == {"detail": "Service unavailable"}


def test_completing_oauth_creates_an_active_connection_with_the_granted_scopes(env: Env) -> None:
    started = env.send(
        "POST",
        TENANT_A,
        "/connections/oauth/start",
        "owner_a",
        {"connector_id": "gmail", "scopes": [READONLY, COMPOSE], "label": "Support"},
    ).json()
    env.tokens([READONLY])  # the user ticked only one box
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    done = env.send(
        "POST", TENANT_A, "/connections/oauth/complete", "owner_a", {"state": state, "code": "c"}
    )
    assert done.status_code == 201
    body = done.json()
    assert (
        body["status"] == "active" and body["scopes"] == [READONLY] and body["label"] == "Support"
    )
    assert body["owner_id"] == str(USER_ID) and body["connector_id"] == "gmail"
    assert body["credential_version"] == 1 and "tenant_id" not in body
    sent = parse_qs(env.google.requests[0].content.decode())
    assert sent["code"] == ["c"] and sent["code_verifier"][0] and "client_secret" in sent


def test_an_oauth_state_is_single_use_user_bound_tenant_bound_and_short_lived(env: Env) -> None:
    def started(who: TenantPrincipal = OWNER) -> str:
        env.tokens([READONLY])
        out = env.service.start_oauth(
            who, OAuthStart(connector_id="gmail", scopes=[READONLY], label="x")
        )
        return parse_qs(urlparse(out.authorization_url).query)["state"][0]

    state = started()
    env.service.complete_oauth(OWNER, OAuthComplete(state=state, code="c"))
    with pytest.raises(ConflictError):  # replay
        env.service.complete_oauth(OWNER, OAuthComplete(state=state, code="c"))
    stolen = started()
    with pytest.raises(ConflictError):  # another user of the SAME tenant
        env.service.complete_oauth(MEMBER, OAuthComplete(state=stolen, code="c"))
    with pytest.raises(ConflictError):  # another tenant's owner
        env.service.complete_oauth(OWNER_B, OAuthComplete(state=stolen, code="c"))
    with pytest.raises(ConflictError):  # never issued
        env.service.complete_oauth(OWNER, OAuthComplete(state="A" * 43, code="c"))
    assert env.service.complete_oauth(
        OWNER, OAuthComplete(state=stolen, code="c")
    )  # still the owner's
    late = started()
    env.clock.advance(seconds=601)
    with pytest.raises(ConflictError):  # expired
        env.service.complete_oauth(OWNER, OAuthComplete(state=late, code="c"))
    assert len(env.repo._connections) == 2


def test_nothing_is_kept_when_google_grants_more_or_less_than_asked_or_refuses(env: Env) -> None:
    def state(scopes: list[str]) -> str:
        out = env.service.start_oauth(
            OWNER, OAuthStart(connector_id="gmail", scopes=scopes, label="x")
        )
        return parse_qs(urlparse(out.authorization_url).query)["state"][0]

    env.tokens([READONLY, COMPOSE])  # more than the one scope requested
    with pytest.raises(InvalidReferenceError):
        env.service.complete_oauth(OWNER, OAuthComplete(state=state([READONLY]), code="c"))
    env.tokens([])  # nothing granted
    with pytest.raises(InvalidReferenceError):
        env.service.complete_oauth(OWNER, OAuthComplete(state=state([READONLY]), code="c"))
    env.tokens([READONLY], refresh=None)  # no refresh token: the account would die within the hour
    with pytest.raises(InvalidReferenceError):
        env.service.complete_oauth(OWNER, OAuthComplete(state=state([READONLY]), code="c"))
    assert any(str(r.url) == gmail.REVOKE_URL for r in env.google.requests)  # the grant was undone
    env.google.responses[gmail.TOKEN_URL] = Response(400, json={"error": "invalid_grant"})
    with pytest.raises(UpstreamError):
        env.service.complete_oauth(OWNER, OAuthComplete(state=state([READONLY]), code="bad"))
    assert env.repo._connections == {}


# ---------------------------------------------------------------------------- secrecy


def test_credentials_are_stored_only_as_ciphertext_and_no_response_or_record_shows_them(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection = env.connect()
    sealed = env.repo._credentials[(TENANT_A, connection.id)]
    assert ACCESS.encode() not in sealed.ciphertext and REFRESH.encode() not in sealed.ciphertext
    assert sealed.key_id == "k-1" and len(sealed.nonce) == 12
    shown = [
        env.send("GET", TENANT_A, "/connections", "owner_a").text,
        env.send("GET", TENANT_A, f"/connections/{connection.id}", "member_a").text,
        repr(connection),
        connection.model_dump_json(),
    ]
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    env.gmail_ok()
    env.invoke(connection.id, agent, skill)
    shown.append(env.send("GET", TENANT_A, "/tool-executions", "owner_a").text)
    shown.append(caplog.text)
    for text in shown:
        assert ACCESS not in text and REFRESH not in text and CONFIG.client_secret not in text
    assert "ciphertext" not in shown[0] and "nonce" not in shown[0] and "key_id" not in shown[0]


def test_a_stored_credential_cannot_be_used_from_another_tenant_or_connection(env: Env) -> None:
    mine, theirs = env.connect(), env.connect()
    stolen = env.repo._credentials[(TENANT_A, mine.id)]
    env.repo._credentials[(TENANT_A, theirs.id)] = stolen  # a copied row
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    result = env.invoke(theirs.id, agent, skill)
    assert result.execution.status is ExecutionStatus.FAILED
    assert result.execution.error_code == "credential_unavailable" and result.output is None
    assert env.gmail_calls() == []  # no call was made with it


# ---------------------------------------------------------------------------- tenants and ownership


def test_connections_are_per_tenant_and_another_tenant_cannot_see_or_use_them(env: Env) -> None:
    mine = env.connect()
    theirs = env.connect(OWNER_B)
    assert [c.id for c in env.service.list_connections(OWNER)] == [mine.id]
    assert [c.id for c in env.service.list_connections(OWNER_B)] == [theirs.id]
    for call in (
        lambda: env.service.get(OWNER_B, mine.id),
        lambda: env.service.revoke(OWNER_B, mine.id),
        lambda: env.service.rotate(OWNER_B, mine.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()  # type: ignore[no-untyped-call]
    assert env.send("GET", TENANT_B, f"/connections/{mine.id}", "viewer_a").status_code == 404
    assert env.service.get(OWNER, mine.id).status is ConnectionStatus.ACTIVE


def test_an_agent_cannot_borrow_another_tenants_connection(env: Env) -> None:
    theirs = env.connect(OWNER_B)
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    with pytest.raises(TenantNotFoundError):
        env.invoke(theirs.id, agent, skill)
    assert env.gmail_calls() == [] and env.repo._executions == []


def test_only_the_creator_or_a_tenant_owner_may_revoke_or_rotate(env: Env) -> None:
    by_member = env.connect(MEMBER)
    other_member = principal(TENANT_A, TenantRole.MEMBER, uuid4())
    for call in (
        lambda: env.service.revoke(other_member, by_member.id),
        lambda: env.service.rotate(other_member, by_member.id),
        lambda: env.service.revoke(VIEWER, by_member.id),
    ):
        with pytest.raises(PermissionDeniedError):
            call()  # type: ignore[no-untyped-call]
    env.tokens([READONLY, COMPOSE], access="ya29.ROTATED")
    assert env.service.rotate(MEMBER, by_member.id).credential_version == 2  # its creator
    assert env.service.revoke(OWNER, by_member.id).status is ConnectionStatus.REVOKED  # an owner


def test_viewers_read_the_catalog_but_nothing_about_connections(env: Env) -> None:
    connection = env.connect()
    for method, path, body in (
        ("GET", "/connections", None),
        ("GET", f"/connections/{connection.id}", None),
        ("POST", f"/connections/{connection.id}/revoke", None),
        ("POST", f"/connections/{connection.id}/rotate", None),
        (
            "POST",
            "/connections/oauth/start",
            {"connector_id": "gmail", "scopes": [READONLY], "label": "x"},
        ),
        ("GET", "/tool-executions", None),
        ("GET", f"/agents/{uuid4()}/tools", None),
    ):
        assert env.send(method, TENANT_A, path, "viewer_a", body).status_code == 403, path
        assert env.send(method, TENANT_A, path, None, body).status_code == 401
    assert env.send("GET", TENANT_A, "/connections", "outsider").status_code == 404


# ---------------------------------------------------------------------------- revoke and rotate


def test_revoking_tells_google_wipes_the_credentials_and_ends_all_use(env: Env) -> None:
    connection = env.connect()
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    revoked = env.send("POST", TENANT_A, f"/connections/{connection.id}/revoke", "owner_a")
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert revoked.json()["revoked_at"] is not None
    sent = [r for r in env.google.requests if str(r.url) == gmail.REVOKE_URL]
    assert parse_qs(sent[0].content.decode()) == {"token": [REFRESH]}
    assert (TENANT_A, connection.id) not in env.repo._credentials  # the ciphertext is gone
    result = env.invoke(connection.id, agent, skill)
    assert (result.execution.status, result.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_unusable",
    )
    assert env.gmail_calls() == []
    assert (
        env.send("POST", TENANT_A, f"/connections/{connection.id}/revoke", "owner_a").status_code
        == 409
    )
    assert (
        env.send("POST", TENANT_A, f"/connections/{connection.id}/rotate", "owner_a").status_code
        == 409
    )
    assert env.send("GET", TENANT_A, "/connections?status=active", "owner_a").json() == []
    assert len(env.send("GET", TENANT_A, "/connections?status=revoked", "owner_a").json()) == 1


def test_a_failing_provider_does_not_stop_the_local_revocation(env: Env) -> None:
    connection = env.connect()
    env.google.responses[gmail.REVOKE_URL] = Response(500)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    env.provider._transport = MockTransport(boom)
    assert env.service.revoke(OWNER, connection.id).status is ConnectionStatus.REVOKED
    assert (TENANT_A, connection.id) not in env.repo._credentials


def test_rotation_refreshes_the_tokens_and_reseals_them_under_the_active_key(env: Env) -> None:
    connection = env.connect()
    assert env.repo._credentials[(TENANT_A, connection.id)].key_id == "k-1"
    env.tokens(
        [READONLY, COMPOSE], access="ya29.ROTATED", refresh=None
    )  # google omits the refresh token
    rotated_key = CredentialCipher(K2, K1)  # K2 now active, K1 retired
    service = ConnectionService(
        env.repo, env.registry, rotated_key, env.clock.now, agents=env.agents
    )
    updated = service.rotate(OWNER, connection.id)
    assert updated.credential_version == 2 and updated.status is ConnectionStatus.ACTIVE
    assert env.repo._credentials[(TENANT_A, connection.id)].key_id == "k-2"
    assert service.access_token(OWNER, updated) == "ya29.ROTATED"
    sent = parse_qs(
        [r for r in env.google.requests if str(r.url) == gmail.TOKEN_URL][-1].content.decode()
    )
    assert sent["refresh_token"] == [REFRESH]  # the kept refresh token was used and kept
    old_key_only = ConnectionService(
        env.repo, env.registry, CredentialCipher(K1), env.clock.now, agents=env.agents
    )
    with pytest.raises(Exception, match="credential unavailable"):
        old_key_only.access_token(OWNER, updated)  # the retired key can no longer read it


def test_a_failed_rotation_changes_nothing(env: Env) -> None:
    connection = env.connect()
    before = env.repo._credentials[(TENANT_A, connection.id)]
    env.google.responses[gmail.TOKEN_URL] = Response(400, json={"error": "invalid_grant"})
    with pytest.raises(UpstreamError):
        env.service.rotate(OWNER, connection.id)
    assert env.repo._credentials[(TENANT_A, connection.id)] == before
    assert env.service.get(OWNER, connection.id).credential_version == 1


def test_an_expiring_access_token_is_refreshed_before_the_call(env: Env) -> None:
    connection = env.connect()
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages"])
    env.gmail_ok()
    env.invoke(connection.id, agent, skill)
    assert env.gmail_calls()[-1].headers["authorization"] == f"Bearer {ACCESS}"
    env.clock.advance(seconds=3600 - 30)  # inside the 60 s margin
    env.tokens([READONLY, COMPOSE], access="ya29.FRESH", refresh=None)
    assert env.invoke(connection.id, agent, skill).execution.status is ExecutionStatus.SUCCEEDED
    assert env.gmail_calls()[-1].headers["authorization"] == "Bearer ya29.FRESH"
    assert env.service.get(OWNER, connection.id).credential_version == 2


# ---------------------------------------------------------------------------- the execution boundary


def ready(env: Env) -> tuple[Any, UUID, UUID]:
    connection = env.connect()
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages", "gmail.create_draft"])
    env.gmail_ok()
    return connection, agent, skill


def test_an_allowed_call_runs_validates_and_records_metadata_only(env: Env) -> None:
    connection, agent, skill = ready(env)
    result = env.invoke(connection.id, agent, skill, args={"query": "from:vip secret-topic"})
    assert result.output == {
        "messages": [{"id": "m1", "thread_id": "t1"}],
        "result_size_estimate": 1,
    }
    record = result.execution
    assert record.status is ExecutionStatus.SUCCEEDED and record.error_code is None
    assert (record.tool_id, record.tool_version, record.agent_id) == (
        "gmail.search_messages",
        1,
        agent,
    )
    assert (record.skill_id, record.skill_version, record.connection_id) == (
        skill,
        1,
        connection.id,
    )
    assert record.tenant_id == TENANT_A and record.created_by == USER_ID
    assert record.duration_ms >= 0 and record.output_bytes and len(record.input_digest) == 64
    text = record.model_dump_json()
    assert "secret-topic" not in text and "m1" not in text and ACCESS not in text  # no payloads
    history = env.send(
        "GET", TENANT_A, "/tool-executions?tool_id=gmail.search_messages", "member_a"
    ).json()
    assert [h["id"] for h in history] == [str(record.id)] and "tenant_id" not in history[0]


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("agent_disabled", "agent_disabled"),
        ("skill_not_assigned", "skill_not_assigned"),
        ("tool_not_required", "tool_not_required_by_skill"),
        ("scope_missing", "insufficient_scopes"),
    ],
)
def test_every_refusal_is_recorded_as_denied_and_never_opens_a_credential(
    env: Env, setup: str, code: str
) -> None:
    connection = env.connect(scopes=[READONLY] if setup == "scope_missing" else None)
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages", "gmail.create_draft"])
    tool, skill_arg = "gmail.search_messages", skill
    if setup == "agent_disabled":
        env.agents.update(OWNER, agent, AgentUpdate(enabled=False))
    elif setup == "skill_not_assigned":
        skill_arg = uuid4()
    elif setup == "tool_not_required":
        other = env.agent()
        skill_arg = env.skill(other, ["gmail.list_messages"])
        env.skills.assign(OWNER, agent, skill_arg, 1)
    else:
        tool = "gmail.create_draft"  # needs COMPOSE; the connection only has READONLY
    args = (
        {"to": ["a@example.com"], "subject": "s", "body": "b"} if tool.endswith("draft") else None
    )
    result = env.invoke(
        connection.id, agent, skill_arg, tool=tool, args=args, scoped=setup != "agent_disabled"
    )
    assert (result.execution.status, result.execution.error_code) == (ExecutionStatus.DENIED, code)
    assert result.output is None and env.gmail_calls() == []
    assert [r for r in env.google.requests if str(r.url) == gmail.TOKEN_URL] == [
        r for r in env.google.requests[:1]
    ]  # only the connect-time exchange; nothing since


def test_a_disabled_tool_is_denied(env: Env) -> None:
    class Disabled(GmailProvider):
        tools = (gmail.TOOLS[0].model_copy(update={"enabled": False}), *gmail.TOOLS[1:])

    local = Env(provider_cls=Disabled)
    connection = local.connect()
    agent = local.agent()
    skill = local.skill(agent, ["gmail.list_messages"])
    result = local.invoke(connection.id, agent, skill, tool="gmail.list_messages", args={})
    assert result.execution.error_code == "tool_disabled" and local.gmail_calls() == []


def test_unknown_things_and_other_tenants_ids_are_not_found_and_leave_no_record(env: Env) -> None:
    connection, agent, skill = ready(env)
    foreign_agent = env.agent(OWNER_B)
    foreign_connection = env.connect(OWNER_B)
    for kwargs in (
        {"tool": "gmail.delete_message"},
        {"agent": uuid4()},
        {"agent": foreign_agent},
        {"connection": uuid4()},
        {"connection": foreign_connection.id},
        {"task": uuid4()},
    ):
        with pytest.raises(TenantNotFoundError):
            env.invoke(
                kwargs.get("connection", connection.id),
                kwargs.get("agent", agent),  # type: ignore[arg-type]
                skill,
                tool=str(kwargs.get("tool", "gmail.search_messages")),
                task=kwargs.get("task"),  # type: ignore[arg-type]
            )
    assert env.repo._executions == []


def test_viewers_cannot_invoke(env: Env) -> None:
    connection, agent, skill = ready(env)
    with pytest.raises(PermissionDeniedError):
        env.invoke(connection.id, agent, skill, who=VIEWER)


def test_invalid_input_is_recorded_as_failed_without_calling_the_provider(env: Env) -> None:
    connection, agent, skill = ready(env)
    for args in ({}, {"query": ""}, {"query": "x", "extra": 1}, {"query": "x", "max_results": 500}):
        result = env.invoke(connection.id, agent, skill, args=args)
        assert (result.execution.status, result.execution.error_code) == (
            ExecutionStatus.FAILED,
            "invalid_input",
        )
    assert env.gmail_calls() == []


def test_output_that_breaks_the_schema_is_withheld(env: Env) -> None:
    class Broken(GmailProvider):
        def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
            return {"messages": [{"id": 1}], "leak": "SENSITIVE-BODY"}

    local = Env(provider_cls=Broken)
    connection = local.connect()
    agent = local.agent()
    skill = local.skill(agent, ["gmail.search_messages"])
    result = local.invoke(connection.id, agent, skill)
    assert (result.execution.status, result.execution.error_code) == (
        ExecutionStatus.FAILED,
        "invalid_output",
    )
    assert result.output is None and "SENSITIVE-BODY" not in result.model_dump_json()


def test_provider_errors_become_fixed_codes_and_an_unexpected_bug_leaks_nothing(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection, agent, skill = ready(env)
    for status, code in (
        (401, "unauthorized"),
        (403, "forbidden"),
        (429, "rate_limited"),
        (500, "provider_unavailable"),
    ):
        env.google.responses[f"{gmail.API}/messages"] = Response(status, text="SENSITIVE-BODY")
        result = env.invoke(connection.id, agent, skill)
        assert (result.execution.status, result.execution.error_code) == (
            ExecutionStatus.FAILED,
            code,
        )

    class Buggy(GmailProvider):
        def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
            raise RuntimeError(f"boom {access_token} SENSITIVE-BODY")

    local = Env(provider_cls=Buggy)
    c2 = local.connect()
    a2 = local.agent()
    s2 = local.skill(a2, ["gmail.search_messages"])
    result = local.invoke(c2.id, a2, s2)
    assert result.execution.error_code == "provider_error"
    assert "SENSITIVE-BODY" not in caplog.text and ACCESS not in caplog.text


def test_a_call_may_name_the_agents_own_live_task_and_the_execution_references_it(env: Env) -> None:
    connection, agent, skill = ready(env)
    tasks = TaskService(env.task_repo, env.agents, env.skills, None)  # type: ignore[arg-type]
    task = tasks.create(
        OWNER,
        TaskCreate(
            title="triage",
            agent_id=agent,
            skill_id=skill,
            skill_version=1,
            tool_scope=["gmail.search_messages"],
        ),
    )
    result = env.invoke(connection.id, agent, skill, task=task.id)
    assert (
        result.execution.task_id == task.id and result.execution.status is ExecutionStatus.SUCCEEDED
    )
    other_agent = env.agent()
    other_skill = env.skill(other_agent, ["gmail.search_messages"])
    mismatch = env.invoke(connection.id, other_agent, other_skill, task=task.id)
    assert mismatch.execution.error_code == "task_mismatch"
    tasks.cancel(OWNER, task.id, TaskCancel())
    ended = env.invoke(connection.id, agent, skill, task=task.id)
    assert ended.execution.error_code == "task_mismatch"
    listed = env.send("GET", TENANT_A, f"/tool-executions?task_id={task.id}", "owner_a").json()
    assert len(listed) == 3 and {e["task_id"] for e in listed} == {str(task.id)}
    assert env.send("GET", TENANT_A, f"/tool-executions?task_id={uuid4()}", "owner_a").json() == []


def test_execution_history_is_tenant_scoped_and_filterable(env: Env) -> None:
    connection, agent, skill = ready(env)
    env.invoke(connection.id, agent, skill)
    env.invoke(connection.id, agent, skill, args={})  # a failed one
    assert len(env.send("GET", TENANT_A, "/tool-executions", "owner_a").json()) == 2
    assert (
        env.send("GET", TENANT_A, f"/tool-executions?agent_id={agent}&limit=1", "owner_a").json()[
            0
        ]["status"]
        == "failed"
    )
    assert (
        env.send(
            "GET", TENANT_A, f"/tool-executions?connection_id={connection.id}", "owner_a"
        ).status_code
        == 200
    )
    assert env.send("GET", TENANT_B, "/tool-executions", "viewer_a").json() == []


# ---------------------------------------------------------------------------- skills and tools


def test_the_system_resolves_which_tools_an_agent_can_actually_use(env: Env) -> None:
    class OneDisabled(GmailProvider):
        tools = (
            *gmail.TOOLS[:2],
            gmail.TOOLS[2].model_copy(update={"enabled": False}),
            gmail.TOOLS[3],
        )

    local = Env(provider_cls=OneDisabled)
    agent = local.agent()
    local.skill(
        agent,
        [
            "gmail.create_draft",  # registered, enabled, but no connection yet
            "gmail.get_message",  # disabled
            "gmail.list_messages",
            "web.search",  # not registered
        ],
    )

    def reasons() -> dict[str, str]:
        found = local.send("GET", TENANT_A, f"/agents/{agent}/tools", "owner_a")
        assert found.status_code == 200
        return {t["tool_id"]: t["reason"] for t in found.json()}

    assert reasons() == {
        "gmail.create_draft": "no_connection",
        "gmail.get_message": "tool_disabled",
        "gmail.list_messages": "no_connection",
        "web.search": "tool_not_registered",
    }
    connection = local.connect(scopes=[READONLY])  # read only
    assert reasons()["gmail.list_messages"] == "connection_not_granted"  # connected, not granted
    local.service.grant(OWNER, connection.id, agent)
    assert reasons()["gmail.list_messages"] == "ok"
    assert reasons()["gmail.create_draft"] == "insufficient_scopes"
    [listed] = [
        t
        for t in local.send("GET", TENANT_A, f"/agents/{agent}/tools", "owner_a").json()
        if t["tool_id"] == "gmail.list_messages"
    ]
    assert listed["available"] is True and listed["connection_ids"] == [str(connection.id)]
    local.service.revoke(OWNER, connection.id)
    assert reasons()["gmail.list_messages"] == "no_connection"
    assert local.send("GET", TENANT_A, f"/agents/{uuid4()}/tools", "owner_a").status_code == 404
    assert local.send("GET", TENANT_B, f"/agents/{agent}/tools", "viewer_a").status_code == 404


def test_a_skill_naming_a_tool_executes_nothing_by_itself(env: Env) -> None:
    agent = env.agent()
    env.skill(agent, ["gmail.create_draft"])
    env.connect()
    assert env.gmail_calls() == [] and env.repo._executions == []  # declaring is not invoking


# ---------------------------------------------------------------------------- refused refreshes


def _refusing(env: Env, status: int = 400) -> None:
    env.google.responses[gmail.TOKEN_URL] = Response(status, json={"error": "invalid_grant"})


def _listed(env: Env, tenant: UUID = TENANT_A, user: str = "owner_a") -> dict[str, Any]:
    return {
        c["id"]: c["needs_reauthorisation"]
        for c in env.send("GET", tenant, "/connections", user).json()
    }


@pytest.mark.parametrize("path", ["access_token", "rotate"])
def test_a_refused_refresh_marks_the_connection_and_changes_nothing_else(
    env: Env, path: str
) -> None:
    connection = env.connect()
    other = env.connect()
    credential = env.repo._credentials[(TENANT_A, connection.id)]
    events = env.service.events(OWNER, connection.id)
    env.clock.advance(seconds=3600)
    _refusing(env)
    for _ in range(2):  # repeating it changes nothing further
        with pytest.raises((ProviderError, UpstreamError)):
            if path == "rotate":
                env.service.rotate(OWNER, connection.id)
            else:
                env.service.access_token(OWNER, connection)
    assert env.service.refused_connections(OWNER) == {connection.id}
    assert env.service.refused_connections(OWNER_B) == set()
    assert _listed(env) == {str(connection.id): True, str(other.id): False}
    assert env.service.get(OWNER, connection.id) == connection
    assert env.repo._credentials[(TENANT_A, connection.id)] == credential
    assert env.service.events(OWNER, connection.id) == events


@pytest.mark.parametrize("status", [429, 500])
def test_an_outage_or_rate_limit_is_not_a_refusal(env: Env, status: int) -> None:
    connection = env.connect()
    _refusing(env, status)
    with pytest.raises(UpstreamError):
        env.service.rotate(OWNER, connection.id)
    assert env.service.refused_connections(OWNER) == set()


def test_a_new_credential_supersedes_the_refusal_and_a_late_old_one_cannot_mark_it(
    env: Env,
) -> None:
    connection = env.connect()
    _refusing(env)
    with pytest.raises(UpstreamError):
        env.service.rotate(OWNER, connection.id)
    env.tokens([READONLY, COMPOSE], access="ya29.NEW")
    env.service.rotate(OWNER, connection.id)  # version 2
    assert env.service.refused_connections(OWNER) == set()
    env.repo.record_refresh_refusal(OWNER, connection.id, 1)  # a slow refusal of the old one
    assert env.service.refused_connections(OWNER) == set()
    env.repo.record_refresh_refusal(OWNER, connection.id, 2)
    env.repo.record_refresh_refusal(OWNER, connection.id, 1)  # never replaces the newer
    assert env.service.refused_connections(OWNER) == {connection.id}


def test_a_refresh_that_loses_to_a_reconnect_marks_nothing(env: Env) -> None:
    """The credential is replaced while the provider is still refusing the old one."""
    connection = env.connect()
    refresh = env.provider.refresh

    def replaced_meanwhile(token: str) -> Any:
        env.repo.replace_credential(
            OWNER, connection.id, env.repo._credentials[(TENANT_A, connection.id)], 1
        )
        _refusing(env)
        return refresh(token)

    env.provider.refresh = replaced_meanwhile  # type: ignore[method-assign]
    with pytest.raises(UpstreamError):
        env.service.rotate(OWNER, connection.id)
    assert env.service.refused_connections(OWNER) == set()


def test_an_unreadable_record_is_unknown_and_never_hides_the_refusal_error(env: Env) -> None:
    connection = env.connect()

    def down(*_: Any) -> Any:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    env.repo.record_refresh_refusal = down  # type: ignore[method-assign]
    env.repo.refused_connections = down  # type: ignore[method-assign]
    _refusing(env)
    with pytest.raises(UpstreamError):
        env.service.rotate(OWNER, connection.id)
    assert _listed(env) == {str(connection.id): None}
