# ruff: noqa: E501
"""The Gmail integration over the existing connection, channel, inbound and approved-reply
infrastructure, with Google mocked at the HTTP boundary only (OAuth endpoints, Gmail REST, and the
Pub/Sub OIDC token signed with a locally generated key). Nothing here touches a network, so nothing
here proves Google behaves this way (see tests/live/test_gmail_live.py, gated)."""

import base64
import json
import time
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import Response

from app.comms import pubsub
from app.comms.gmail_sync import META_HISTORY, META_WATCH_UNTIL, GmailSync, SyncFailed
from app.comms.inbound import InboundRouter
from app.comms.models import ChannelStatus
from app.comms.replies import SEND_TOOLS, ReplyStatus
from app.connectors import gmail
from app.connectors.gmail import READONLY, SEND
from app.connectors.models import ConnectionStatus, ExecutionStatus, OAuthComplete, OAuthStart
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.db.errors import DatabaseConfigError
from app.execution.runner import TaskRunner
from app.skills.errors import ConflictError, InvalidReferenceError
from tests.rbac_support import TENANT_B
from tests.sandbox_support import build_manager
from tests.test_agentmail import Mail
from tests.test_channels_identity import Http
from tests.test_connectors import MEMBER, OWNER, OWNER_B
from tests.test_gmail import NOW, Google
from tests.test_reply_workflow import ALIASES, PROPOSAL, reply_model

TOPIC = "projects/nexoro-test/topics/gmail"
MAILBOX = "desk@example.com"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class FakeGmail(Google):
    """A scripted Gmail: OAuth token endpoint, profile, watch, history pages, messages, send."""

    def __init__(self) -> None:
        super().__init__()
        self.history: dict[tuple[str, str], Response] = {}  # (startHistoryId, pageToken) -> page
        self.messages: dict[str, Response] = {}
        self.fail_messages = False
        self.listing: list[list[str]] = []  # messages.list pages (ids), for catch-up
        self.fail_listing = False
        self.send_error = False  # a network failure on send
        self.send_status = 200
        self.send_body = '{"id": "sent-1", "threadId": "th-1"}'
        self.token = {
            "access_token": "ya29.ONE",
            "refresh_token": "1//REFRESH",
            "expires_in": 3600,
            "scope": f"{READONLY} {SEND}",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url, path = str(request.url), request.url.path
        if url.startswith(gmail.TOKEN_URL):
            return httpx.Response(200, json=self.token)
        if path.endswith("/profile"):
            return httpx.Response(
                200, json={"emailAddress": "Desk@Example.com", "historyId": "9500"}
            )
        if path.endswith("/watch"):
            return httpx.Response(
                200,
                json={
                    "historyId": "100",
                    "expiration": str(int((NOW + timedelta(days=7)).timestamp() * 1000)),
                },
            )
        if path.endswith("/history"):
            q = request.url.params
            return self.history.get(
                (q["startHistoryId"], q.get("pageToken", "")), httpx.Response(404, json={})
            )
        if path.endswith("/messages/send"):
            if self.send_error:
                raise httpx.ConnectTimeout("timeout")
            return httpx.Response(self.send_status, content=self.send_body)
        if path.endswith("/messages"):
            if self.fail_listing:
                return httpx.Response(500, json={})
            token = request.url.params.get("pageToken", "")
            index = int(token[1:]) if token else 0
            ids = self.listing[index] if index < len(self.listing) else []
            data: dict[str, Any] = {"messages": [{"id": i} for i in ids]}
            if index + 1 < len(self.listing):
                data["nextPageToken"] = f"p{index + 1}"
            return httpx.Response(200, json=data)
        if "/messages/" in path:
            if self.fail_messages:
                return httpx.Response(500, json={})
            return self.messages.get(path.rsplit("/", 1)[1], httpx.Response(404, json={}))
        return httpx.Response(404, json={})

    def message(
        self,
        mid: str,
        sender: str = "Jane <jane@example.com>",
        text: str = "Please call me",
        labels: tuple[str, ...] = ("INBOX",),
        rfc: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "id": mid,
            "threadId": f"t-{mid}",
            "labelIds": list(labels),
            "internalDate": "1763380800000",
            "snippet": text[:20],
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": sender},
                    {"name": "Subject", "value": "Hello"},
                    *([{"name": "Message-ID", "value": rfc}] if rfc else []),
                ],
                "body": {"data": b64(text)},
            },
        }
        self.messages[mid] = httpx.Response(200, json=body)
        return {"message": {"id": mid, "labelIds": list(labels)}}

    def page(
        self,
        start: str,
        added: list[dict[str, Any]],
        newest: str,
        record: str,
        token: str = "",
        next_token: str | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "history": [{"id": record, "messagesAdded": added}],
            "historyId": newest,
        }
        if next_token:
            data["nextPageToken"] = next_token
        self.history[(start, token)] = httpx.Response(200, json=data)


class G:
    """A tenant with a Gmail OAuth connection, an adopted mailbox channel and a sync service."""

    def __init__(
        self, scopes: tuple[str, ...] = (READONLY, SEND), agent: bool = True, adopt: bool = True
    ) -> None:
        self.api = FakeGmail()
        self.api.token["scope"] = " ".join(scopes)
        self.m = Mail(self.api)
        self.connection = self.oauth(scopes)
        self.agent = self.m.agent(name="desk")
        self.service = self.m.service()
        self.sync = GmailSync(
            self.m.chan_repo, self.m.repo, self.m.connections, self.m.gmail, TOPIC, self.m.clock.now
        )
        if not adopt:
            return
        self.channel = self.m.channels.adopt(
            OWNER,
            self.connection.id,
            agent_id=self.agent if agent else None,
            can_send=agent and SEND in scopes,
            send_scope=SEND,
            read_scope=READONLY,
        )
        self.m.repo.add_grant(OWNER, self.connection.id, self.agent)
        self.sync.watch(OWNER, self.connection.id)

    def oauth(self, scopes: tuple[str, ...]) -> Any:
        started = self.m.connections.start_oauth(
            OWNER, OAuthStart(connector_id="gmail", scopes=list(scopes), label="Desk")
        )
        state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
        return self.m.connections.complete_oauth(
            OWNER, OAuthComplete(state=state, code="auth-code")
        )

    def meta(self) -> dict[str, str]:
        found = self.m.repo.get_connection(OWNER, self.connection.id)
        assert found is not None
        return dict(found.metadata)

    def set_meta(self, meta: dict[str, str]) -> None:
        self.m.repo.update_connection(OWNER, self.connection.id, {"metadata": meta})

    def calls(self, suffix: str) -> list[Any]:
        return [r for r in self.api.requests if r.url.path.endswith(suffix)]

    def cursor(self) -> str | None:
        found = self.m.repo.get_connection(OWNER, self.connection.id)
        return found.metadata.get(META_HISTORY) if found else None

    def events(self) -> list[Any]:
        return self.m.chan_repo.list_events(self.service.principal, self.channel.id, 50)

    def push(self, history: str, address: str = MAILBOX) -> Any:
        return self.sync.handle(self.service, self.connection.id, address, history)


@pytest.fixture
def g() -> G:
    return G()


# ------------------------------------------------------------------ OAuth and token handling


def test_oauth_state_is_single_use_and_a_connection_keeps_only_granted_scopes() -> None:
    api = FakeGmail()
    m = Mail(api)
    started = m.connections.start_oauth(
        OWNER, OAuthStart(connector_id="gmail", scopes=[READONLY, SEND], label="Desk")
    )
    state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
    query = parse_qs(urlparse(started.authorization_url).query)
    assert query["code_challenge_method"] == ["S256"] and query["access_type"] == ["offline"]
    assert set(query["scope"][0].split()) == {READONLY, SEND}
    connection = m.connections.complete_oauth(OWNER, OAuthComplete(state=state, code="c"))
    assert (
        connection.scopes == sorted([READONLY, SEND])
        and connection.status is ConnectionStatus.ACTIVE
    )
    with pytest.raises(ConflictError):  # the same state again
        m.connections.complete_oauth(OWNER, OAuthComplete(state=state, code="c"))
    with pytest.raises(ConflictError):  # a forged state
        m.connections.complete_oauth(OWNER, OAuthComplete(state="x" * 43, code="c"))
    other = m.connections.start_oauth(
        OWNER_B, OAuthStart(connector_id="gmail", scopes=[READONLY], label="B")
    )
    stolen = parse_qs(urlparse(other.authorization_url).query)["state"][0]
    with pytest.raises(ConflictError):  # another tenant's state is not ours to complete
        m.connections.complete_oauth(OWNER, OAuthComplete(state=stolen, code="c"))
    with pytest.raises(InvalidReferenceError):  # a scope the connector never offers
        m.connections.start_oauth(
            OWNER, OAuthStart(connector_id="gmail", scopes=["https://mail.google.com/"], label="x")
        )


def test_tokens_are_sealed_refreshed_before_expiry_and_never_returned(g: G) -> None:
    assert not any(
        "ya29" in str(x) or "1//REFRESH" in str(x)
        for x in (g.connection.model_dump(), g.channel.model_dump())
    )
    stored = g.m.repo.get_credential(OWNER, g.connection.id)
    assert stored is not None and b"ya29.ONE" not in stored[0].ciphertext
    g.api.token = {**g.api.token, "access_token": "ya29.TWO", "expires_in": 3600}
    g.m.clock.advance(minutes=59, seconds=30)  # inside the refresh margin
    g.api.page("100", [], "101", "101")
    g.push("101")
    refresh = [
        r
        for r in g.api.requests
        if str(r.url).startswith(gmail.TOKEN_URL) and b"refresh_token" in r.content
    ]
    assert len(refresh) == 1 and b"1%2F%2FREFRESH" in refresh[0].content
    assert g.api.requests[-1].headers["authorization"] == "Bearer ya29.TWO"


# ------------------------------------------------------------------ adopting a mailbox


def test_adopting_takes_the_address_from_google_and_needs_scopes_and_the_owner() -> None:
    g = G()
    assert g.channel.address == g.channel.external_id == MAILBOX and g.channel.provider == "gmail"
    with pytest.raises(ConflictError):  # one channel per mailbox; a dedicated one has its agent
        g.m.channels.adopt(
            OWNER, g.connection.id, agent_id=g.agent, send_scope=SEND, read_scope=READONLY
        )
    with pytest.raises(PermissionDeniedError):
        g.m.channels.adopt(MEMBER, g.connection.id, send_scope=SEND, read_scope=READONLY)
    with pytest.raises(TenantNotFoundError):  # another tenant's connection looks absent
        g.m.channels.adopt(OWNER_B, g.connection.id, send_scope=SEND, read_scope=READONLY)
    read_only = G(scopes=(READONLY,), agent=False)
    with pytest.raises(ConflictError):  # sending cannot be granted without the send scope
        read_only.m.channels.adopt(
            OWNER,
            read_only.connection.id,
            agent_id=read_only.agent,
            can_send=True,
            send_scope=SEND,
            read_scope=READONLY,
        )
    send_only = G.__new__(G)
    send_only.api = FakeGmail()
    send_only.api.token["scope"] = SEND
    send_only.m = Mail(send_only.api)
    connection = send_only.oauth((SEND,))
    with pytest.raises(ConflictError):  # reading is needed to receive
        send_only.m.channels.adopt(OWNER, connection.id, send_scope=SEND, read_scope=READONLY)


# ------------------------------------------------------------------ the push watch


def test_a_watch_records_the_baseline_and_a_renewal_keeps_the_cursor_and_runs_only_when_due(
    g: G,
) -> None:
    assert g.cursor() == "100" and META_WATCH_UNTIL in g.meta()
    watch = json.loads([r for r in g.api.requests if r.url.path.endswith("/watch")][0].content)
    assert watch == {"topicName": TOPIC, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
    g.api.page("100", [g.api.message("m1")], "105", "105")
    g.push("105")
    assert (
        g.sync.renew_due(g.service) == 0 and len(g.calls("/watch")) == 1
    )  # the watch has days left
    g.m.clock.advance(days=6)
    assert g.sync.renew_due(g.service) == 1 and len(g.calls("/watch")) == 2
    assert g.cursor() == "105"  # a renewal never moves the cursor back to the watch's own historyId
    with pytest.raises(PermissionDeniedError):
        g.sync.watch(MEMBER, g.connection.id)
    unconfigured = GmailSync(
        g.m.chan_repo, g.m.repo, g.m.connections, g.m.gmail, None, g.m.clock.now
    )
    with pytest.raises(ConflictError):
        unconfigured.watch(OWNER, g.connection.id)


# ------------------------------------------------------------------ notifications


def test_a_notification_stores_the_new_message_as_a_normalised_event_and_duplicates_store_nothing(
    g: G,
) -> None:
    g.api.page(
        "100",
        [
            g.api.message("m1", text="Can we meet?"),
            g.api.message("m2", sender=MAILBOX),
            g.api.message("m3", labels=("SENT",)),
        ],
        "110",
        "110",
    )
    first = g.push("110")
    assert (
        first.status == "synced" and len(first.event_ids) == 1
    )  # own and sent mail are not inbound
    [event] = g.events()
    assert (event.event_id, event.message_id, event.sender, event.subject, event.text) == (
        "gmail:m1",
        "m1",
        "jane@example.com",
        "Hello",
        "Can we meet?",
    )
    assert event.tenant_id == g.service.tenant_id and event.channel_id == g.channel.id
    assert g.cursor() == "110"
    again = g.push("110")  # Pub/Sub delivers at least once
    assert again.status == "stale" and again.event_ids == [] and len(g.events()) == 1
    older = g.push("105")  # and out of order
    assert older.status == "stale"
    g.set_meta({**g.meta(), META_HISTORY: "100"})
    overlap = g.push("110")  # an overlapping sync of the same window: the event id dedupes
    assert overlap.event_ids == [] and len(g.events()) == 1


def test_the_first_notification_without_a_cursor_only_sets_a_baseline() -> None:
    g = G()
    g.set_meta({k: v for k, v in g.meta().items() if k != META_HISTORY})
    assert g.push("500").status == "baselined" and g.cursor() == "500" and g.events() == []
    assert not [r for r in g.api.requests if r.url.path.endswith("/history")]


def test_history_pages_are_followed_and_the_cursor_moves_only_after_each_page_is_stored(
    g: G,
) -> None:
    g.api.page("100", [g.api.message("a")], "130", "111", next_token="p2")
    g.api.page("111", [g.api.message("b")], "130", "120", token="p2")
    result = g.push("130")
    assert len(result.event_ids) == 2 and g.cursor() == "130"


def test_an_expired_history_id_resyncs_from_the_notification_and_records_the_gap(g: G) -> None:
    result = g.push("9000")  # no page scripted for start 100: Gmail answers 404
    assert result.status == "resynced" and g.cursor() == "9000" and g.events() == []
    g.api.page("9000", [g.api.message("n1")], "9010", "9005")
    assert len(g.push("9010").event_ids) == 1  # sync continues normally afterwards


def test_a_failing_fetch_is_retried_without_moving_the_cursor_or_storing_twice(g: G) -> None:
    g.api.page("100", [g.api.message("r1")], "120", "120")
    g.api.fail_messages = True
    with pytest.raises(SyncFailed):
        g.push("120")
    assert g.cursor() == "100" and g.events() == []
    g.api.fail_messages = False
    assert len(g.push("120").event_ids) == 1 and g.cursor() == "120"
    assert len(g.events()) == 1


def test_a_notification_for_another_mailbox_a_revoked_or_expired_connection_imports_nothing(
    g: G,
) -> None:
    g.api.page("100", [g.api.message("x1")], "120", "120")
    before = len(g.api.requests)
    assert (
        g.push("120", address="someone.else@example.com").status == "ignored"
    )  # not the stored mailbox
    other = g.m.service(TENANT_B)
    assert (
        g.sync.handle(other, g.connection.id, MAILBOX, "120").status == "ignored"
    )  # not this tenant's
    assert g.sync.handle(g.service, uuid4(), MAILBOX, "120").status == "ignored"
    assert len(g.api.requests) == before and g.events() == []
    g.m.connections.revoke(OWNER, g.connection.id)
    revoked_at = len(g.api.requests)
    assert g.push("120").status == "ignored" and g.events() == []
    assert not [
        r
        for r in g.api.requests[revoked_at:]
        if "/history" in str(r.url) or "/messages/" in str(r.url)
    ]
    kept = g.m.chan_repo.get_channel(g.service.principal, g.channel.id)
    assert kept is not None and kept.status is ChannelStatus.ACTIVE
    expiring = G()
    expiring.m.connections.expire(OWNER, expiring.connection.id)
    expiring.api.page("100", [expiring.api.message("e1")], "120", "120")
    assert expiring.push("120").status == "ignored" and expiring.events() == []


# ------------------------------------------------------------------ Pub/Sub authentication


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CONFIG = pubsub.PushConfig(
    "https://api.example.com/gmail", "push@proj.iam.gserviceaccount.com", TOPIC
)


class Keys:
    def signing_key(self, token: str) -> Any:
        return KEY.public_key()


def token(**over: Any) -> str:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CONFIG.audience,
        "email": CONFIG.service_account,
        "email_verified": True,
        "exp": int(time.time()) + 300,
        **over,
    }
    return jwt.encode(
        {k: v for k, v in claims.items() if v is not None},
        OTHER_KEY if over.get("forged") else KEY,
        algorithm="RS256",
    )


def test_only_google_signed_tokens_for_this_subscription_are_accepted() -> None:
    pubsub.verify_push(f"Bearer {token()}", CONFIG, Keys())
    pubsub.verify_push(f"bearer {token(iss='accounts.google.com')}", CONFIG, Keys())
    bad = [
        None,
        "",
        "Bearer",
        "Basic abc",
        f"Bearer {token(aud='https://other.example.com')}",
        f"Bearer {token(email='attacker@proj.iam.gserviceaccount.com')}",
        f"Bearer {token(email_verified=False)}",
        f"Bearer {token(email_verified=None)}",
        f"Bearer {token(iss='https://evil.example.com')}",
        f"Bearer {token(exp=int(time.time()) - 10)}",
        f"Bearer {token(exp=None)}",
        f"Bearer {token(aud=None)}",
        f"Bearer {token(forged=True)}",
        "Bearer not-a-jwt",
        "Bearer "
        + jwt.encode(
            {"iss": "accounts.google.com", "aud": CONFIG.audience, "exp": int(time.time()) + 99},
            "secret",
            algorithm="HS256",
        ),  # algorithm confusion
    ]
    for header in bad:
        with pytest.raises(pubsub.PushRejected):
            pubsub.verify_push(header, CONFIG, Keys())

    class Down:
        def signing_key(self, token: str) -> Any:
            raise OSError("jwks unreachable")

    with pytest.raises(pubsub.PushRejected):  # fail closed when Google's keys cannot be fetched
        pubsub.verify_push(f"Bearer {token()}", CONFIG, Down())


def envelope(data: Any, raw: bool = False) -> bytes:
    encoded = data if raw else base64.b64encode(json.dumps(data).encode()).decode()
    return json.dumps(
        {"message": {"data": encoded, "messageId": "1"}, "subscription": "s"}
    ).encode()


def test_notifications_parse_to_an_address_and_history_id_and_nothing_else() -> None:
    assert pubsub.parse_notification(
        envelope({"emailAddress": "Desk@Example.com", "historyId": 12345})
    ) == (MAILBOX, "12345")
    assert pubsub.parse_notification(
        envelope({"emailAddress": MAILBOX, "historyId": "7", "tenant_id": "x", "agent_id": "y"})
    ) == (MAILBOX, "7")
    for body in (
        b"",
        b"{}",
        b"[]",
        envelope("!!not-base64!!", raw=True),
        envelope({"emailAddress": MAILBOX}),
        envelope({"emailAddress": "nope", "historyId": "1"}),
        envelope({"emailAddress": MAILBOX, "historyId": "abc"}),
        b"x" * 70_000,
    ):
        with pytest.raises(pubsub.PushMalformed):
            pubsub.parse_notification(body)


def test_push_settings_come_together_or_not_at_all() -> None:
    assert pubsub.load_push_config({}) is None
    ok = {
        pubsub.AUDIENCE_VARIABLE: "https://a.example",
        pubsub.SERVICE_ACCOUNT_VARIABLE: "s@p.iam.gserviceaccount.com",
        pubsub.TOPIC_VARIABLE: "projects/p/topics/t",
    }
    assert pubsub.load_push_config(ok) == pubsub.PushConfig(
        "https://a.example", "s@p.iam.gserviceaccount.com", "projects/p/topics/t"
    )
    for broken in (
        {pubsub.AUDIENCE_VARIABLE: "https://a.example"},
        {**ok, pubsub.AUDIENCE_VARIABLE: "http://a.example"},
        {**ok, pubsub.TOPIC_VARIABLE: "topics/t"},
    ):
        with pytest.raises(DatabaseConfigError):
            pubsub.load_push_config(broken)
    assert (
        pubsub.push_url("https://api.example.com/", "t", "c")
        == "https://api.example.com/api/v1/webhooks/gmail/t/c"
    )


# ------------------------------------------------------------------ inbound -> approved reply -> send


def run_reply(g: G, text: str = PROPOSAL) -> TaskRunner:
    sandbox, executor = build_manager(g.m)
    return TaskRunner(g.m.tasks, executor, sandbox, model=reply_model(text))


def drain(runner: TaskRunner) -> None:
    for _ in range(10):
        if runner.run_once(MEMBER, "dispatcher").outcome == "idle":
            break


def arrive(g: G, mid: str = "in1") -> None:
    g.api.page(g.cursor() or "100", [g.api.message(mid)], "200", "200")
    router = InboundRouter(g.m.chan_repo, g.m.agents, g.m.tasks, ALIASES)
    for event_id in g.push("200").event_ids:
        router.process(g.service, event_id)


def test_the_gmail_workflow_from_push_to_one_approved_send_with_the_recorded_message_id() -> None:
    g = G()
    g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    arrive(g)
    drain(run_reply(g))
    [proposal] = g.m.replies.collect(g.service)
    assert (
        proposal.recipient,
        proposal.inbox_address,
        proposal.blocked_reason,
        proposal.status,
    ) == ("jane@example.com", MAILBOX, None, ReplyStatus.PENDING)
    assert proposal.send_task_id is not None
    send_task = g.m.tasks.get(MEMBER, proposal.send_task_id)
    assert send_task.tool_scope == ["gmail.send_message"]
    drain(run_reply(g))  # without approval the send task cannot run
    assert g.calls("/messages/send") == []
    with pytest.raises(PermissionDeniedError):  # only the owner decides
        g.m.replies.approve(MEMBER, proposal.id, proposal.payload_digest or "")
    g.m.replies.approve(OWNER, proposal.id, proposal.payload_digest or "")
    drain(run_reply(g))
    g.m.replies.sync(g.service)
    done = g.m.replies.get_proposal(OWNER, proposal.id)
    assert (done.status, done.message_id) == (ReplyStatus.SENT, "sent-1") and len(
        g.calls("/messages/send")
    ) == 1
    raw = json.loads(g.calls("/messages/send")[0].content)["raw"]
    mime = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    assert "To: jane@example.com" in mime and "Subject: Re: Hello" in mime and PROPOSAL in mime
    assert g.calls("/messages/send")[0].headers["authorization"].startswith("Bearer ya29.")
    drain(run_reply(g))
    assert len(g.calls("/messages/send")) == 1  # approval is single use: nothing sends twice


def test_revocation_before_the_send_stops_it_and_the_gate_rechecks_at_execution() -> None:
    g = G()
    g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    arrive(g)
    drain(run_reply(g))
    [proposal] = g.m.replies.collect(g.service)
    g.m.replies.approve(OWNER, proposal.id, proposal.payload_digest or "")
    g.m.connections.revoke(OWNER, g.connection.id)  # the owner disconnects Gmail after approving
    drain(run_reply(g))
    g.m.replies.sync(g.service)
    done = g.m.replies.get_proposal(OWNER, proposal.id)
    assert done.status is ReplyStatus.FAILED and done.message_id is None
    assert not [r for r in g.api.requests if r.url.path.endswith("/messages/send")]


def test_proposals_are_blocked_without_send_permission_or_scope_and_reads_need_no_channel() -> None:
    g = G()
    g.m.skill(g.agent, [SEND_TOOLS["gmail"]])
    g.m.channels.set_send_permission(OWNER, g.channel.id, g.agent, False)
    arrive(g)
    drain(run_reply(g))
    [proposal] = g.m.replies.collect(g.service)
    assert proposal.blocked_reason == "send_not_permitted" and proposal.send_task_id is None
    # read tools stay governed by the connection grant alone: the send guard does not apply to them
    reader = g.m.agent(name="reader")
    g.m.repo.add_grant(OWNER, g.connection.id, reader)
    reader_skill = g.m.skill(reader, ["gmail.list_messages"])
    result = g.m.invoke(g.connection, reader, reader_skill, "gmail.list_messages", {})
    assert result.execution.status is ExecutionStatus.SUCCEEDED
    assert [r for r in g.api.requests if r.url.path.endswith("/messages")]
    # a send by an agent that holds no assignment on the mailbox is refused by the channel guard
    stranger = g.m.agent(name="stranger")
    g.m.repo.add_grant(OWNER, g.connection.id, stranger)
    stranger_skill = g.m.skill(stranger, [SEND_TOOLS["gmail"]])
    denied = g.m.invoke(
        g.connection,
        stranger,
        stranger_skill,
        SEND_TOOLS["gmail"],
        {"to": ["a@b.co"], "subject": "s", "text": "t"},
    )
    assert (
        denied.execution.status is ExecutionStatus.DENIED
        and denied.execution.error_code == "no_channel"
    )


def test_the_send_tool_is_registered_sensitive_and_needs_only_the_send_scope() -> None:
    tool = next(t for t in gmail.TOOLS if t.id == "gmail.send_message")
    assert tool.risk.value == "sensitive" and tool.required_scopes == (SEND,)


# ------------------------------------------------------------------ HTTP: the public push route and the owner routes


def push_http(g: G) -> Any:
    h = Http(g.m)
    h.w.app.state.tier_aliases = ALIASES
    return h


def test_http_push_route_authenticates_google_first_then_stores_once_and_routes() -> None:
    from tests.test_channels_identity import Http  # noqa: F401

    g = G()
    h = push_http(g)
    url = f"/api/v1/webhooks/gmail/{g.service.tenant_id}/{g.connection.id}"
    g.api.page("100", [g.api.message("h1")], "150", "150")
    body = envelope({"emailAddress": MAILBOX, "historyId": "150", "tenant_id": str(TENANT_B)})
    good = {"Authorization": f"Bearer {token()}"}

    def post(headers: dict[str, str] | None = None, content: bytes = body, path: str = url) -> Any:
        return h.w.client.post(path, headers=headers or {}, content=content)

    assert post(good).status_code == 503  # Gmail push is not configured: nothing is accepted
    h.w.app.state.gmail_push = (CONFIG, Keys())
    assert post(good).status_code == 503  # no service identity configured
    h.w.app.state.webhook_identities = lambda tenant: (
        g.m.service(tenant) if tenant == g.service.tenant_id else None
    )
    for headers in (
        None,
        {"Authorization": "Bearer nope"},
        {"Authorization": f"Bearer {token(forged=True)}"},
        {"Authorization": f"Bearer {token(aud='https://x.example')}"},
    ):
        assert post(headers).status_code == 401
    assert g.events() == [] and not [r for r in g.api.requests if "/history" in str(r.url)]
    assert post(good).status_code == 204
    assert post(good).status_code == 204  # Pub/Sub redelivers: acknowledged, stored once
    [event] = g.events()
    assert (
        event.status.value == "routed" and event.tenant_id == g.service.tenant_id
    )  # the URL and mailbox decide, not the payload
    [task] = g.m.tasks.list_tasks(OWNER, limit=10)
    assert (
        task.agent_id == g.agent and task.tool_scope == [] and task.tenant_id == g.service.tenant_id
    )
    assert (
        post(good, content=b"garbage").status_code == 204
    )  # authentic but unusable: never retried
    assert (
        post(good, path=f"/api/v1/webhooks/gmail/{TENANT_B}/{g.connection.id}").status_code == 401
    )
    assert (
        post(good, path=f"/api/v1/webhooks/gmail/not-a-uuid/{g.connection.id}").status_code == 401
    )
    g.api.page("150", [g.api.message("h2")], "160", "160")
    g.api.fail_messages = True
    assert (
        post(good, content=envelope({"emailAddress": MAILBOX, "historyId": "160"})).status_code
        == 503
    )  # Pub/Sub retries
    g.api.fail_messages = False
    assert (
        post(good, content=envelope({"emailAddress": MAILBOX, "historyId": "160"})).status_code
        == 204
    )
    assert len(g.events()) == 2


def test_http_owner_adopts_a_mailbox_and_members_cannot() -> None:
    g = G(adopt=False)
    h = push_http(g)
    h.w.app.state.gmail_push = (CONFIG, Keys())
    second = g.connection
    body = {"connection_id": str(second.id), "agent_id": None, "can_send": False}
    assert h.send("POST", "/gmail/mailboxes", "member_a", body).status_code == 403
    assert h.send("POST", "/gmail/mailboxes", "viewer_a", body).status_code == 403
    assert (
        h.send(
            "POST", "/gmail/mailboxes", "owner_a", {**body, "address": "evil@example.com"}
        ).status_code
        == 422
    )  # the address is never an input
    made = h.send("POST", "/gmail/mailboxes", "owner_a", body)
    assert (
        made.status_code == 201
        and made.json()["address"] == MAILBOX
        and made.json()["shared"] is True
    )
    assert "ya29" not in made.text and "REFRESH" not in made.text
    watched = h.send("POST", f"/gmail/connections/{second.id}/watch", "owner_a")
    assert watched.status_code == 200 and "ya29" not in watched.text
    assert h.send("POST", f"/gmail/connections/{second.id}/watch", "member_a").status_code == 403


def test_a_mailbox_belongs_to_one_connection_of_the_tenant() -> None:
    g = G()
    again = g.oauth((READONLY, SEND))  # the same Google account connected a second time
    with pytest.raises(ConflictError):
        g.m.channels.adopt(OWNER, again.id, send_scope=SEND, read_scope=READONLY)
    with pytest.raises(ConflictError):  # and a watch needs an adopted mailbox
        g.sync.watch(OWNER, again.id)


def test_a_disconnected_mailbox_moves_to_the_new_connection_without_old_agent_access() -> None:
    g = G()
    other = g.m.agent(name="other")
    g.m.connections.revoke(OWNER, g.connection.id)
    again = g.oauth((READONLY, SEND))

    def adopt(agent_id: Any = None) -> Any:
        return g.m.channels.adopt(
            OWNER, again.id, agent_id=agent_id, send_scope=SEND, read_scope=READONLY
        )

    with pytest.raises(ConflictError):  # a dedicated mailbox needs an agent to go to
        adopt()
    moved = adopt(other)
    assert (moved.id, moved.connection_id) == (g.channel.id, again.id)
    [only] = g.m.chan_repo.list_assignments(OWNER, channel_id=moved.id)
    assert (only.agent_id, only.can_send) == (other, False)  # nothing carried over


def test_a_deactivated_mailbox_does_not_move() -> None:
    g = G()
    g.m.channels.deactivate(OWNER, g.channel.id)
    g.m.connections.revoke(OWNER, g.connection.id)
    again = g.oauth((READONLY, SEND))
    with pytest.raises(ConflictError):
        g.m.channels.adopt(OWNER, again.id, agent_id=g.agent, send_scope=SEND, read_scope=READONLY)
