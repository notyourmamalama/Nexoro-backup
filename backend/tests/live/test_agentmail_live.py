# ruff: noqa: E501, S101
"""LIVE AgentMail end-to-end verification. SKIPPED by default: it runs only when you export, in your
own shell, the variables below. It prints no secret.

    NEXORO_LIVE_AGENTMAIL_KEY   an API key of a DEDICATED AgentMail test organization (free tier is enough)
    NEXORO_LIVE_ALLOW_WRITE=1   allow creating the two test inboxes (an external write, free)
    NEXORO_LIVE_PUBLIC_BASE_URL an https origin that reaches THIS deployment's webhook route; only the
                                optional registration test uses it (it creates ONE real webhook)
    NEXORO_LIVE_ALLOW_SEND=1    allow sending: fixture mail sender-inbox -> desk-inbox, then the approved
                                reply desk-inbox -> sender-inbox. BOTH ends are inboxes this test creates
                                in that test organization: no third-party recipient can exist.

What is live: inbox provisioning, key validation, sending, receiving (polling), the provider's real
response shapes and the provider message id. What is NOT live and says so: the inbound WEBHOOK (a local
machine has no public HTTPS endpoint, so the delivery is signed locally with a locally generated
secret over the REAL message fetched from AgentMail; AgentMail's own signature is untested) and the
MODEL (scripted: no model key is configured).

Run: pytest tests/live/test_agentmail_live.py -s"""

import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.comms.inbound import InboundRouter
from app.comms.replies import SEND_TOOL, ReplyStatus
from app.connectors.agentmail import AgentMailProvider
from app.connectors.http import UrllibTransport
from app.core.security.contracts import PermissionDeniedError
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelResponse, Usage
from app.llm.fake import ScriptedProvider
from app.skills.errors import ConflictError
from tests.rbac_support import TENANT_A
from tests.sandbox_support import build_manager
from tests.test_agentmail import Mail
from tests.test_connectors import MEMBER, OWNER, VIEWER

KEY = os.environ.get("NEXORO_LIVE_AGENTMAIL_KEY", "")
WRITE = os.environ.get("NEXORO_LIVE_ALLOW_WRITE") == "1"
SEND = os.environ.get("NEXORO_LIVE_ALLOW_SEND") == "1"
LOCAL_SECRET = (
    "whsec_" + "bG9jYWwtbGl2ZS10ZXN0LW9ubHktc2VjcmV0LTAwMDA="
)  # generated for this test only
ALIASES = {"nano": "m", "worker": "m", "boss": "m"}

pytestmark = pytest.mark.skipif(not KEY, reason="no NEXORO_LIVE_AGENTMAIL_KEY: live test not run")


def wait_for(fetch: Any, what: str, seconds: int = 90) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = fetch()
        if found:
            return found
        time.sleep(4)
    raise AssertionError(f"timed out waiting for {what}")


def shape(value: Any) -> Any:
    """Field NAMES only (never values), to record the provider's real response shapes."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return type(value).__name__


def test_key_is_valid_and_response_shapes_match_the_adapter() -> None:
    provider = AgentMailProvider(UrllibTransport())
    provider.validate_key(KEY)  # a real GET /v0/inboxes?limit=1, read only
    raw = provider._send("GET", "/inboxes", KEY, params={"limit": 1})
    print("\nGET /inboxes response shape:", shape(raw))  # noqa: T201


@pytest.mark.skipif(
    not (WRITE and SEND), reason="NEXORO_LIVE_ALLOW_WRITE=1 and NEXORO_LIVE_ALLOW_SEND=1 required"
)
def test_full_workflow_against_real_agentmail() -> None:
    nonce = uuid.uuid4().hex[:8]
    m = Mail()
    m.clock.current = datetime.now(UTC)
    m.provider._transport = (
        UrllibTransport()
    )  # the rig's own provider now talks to the real service
    m.provider.register_webhook = lambda api_key, url: LOCAL_SECRET  # type: ignore[method-assign]  # no external webhook is created
    connection = m.connections.connect_api_key(
        OWNER, "agentmail", "live", KEY, "https://example.invalid"
    )
    agent = m.agent(name="live-desk")
    desk = m.channels.provision(
        OWNER,
        connection.id,
        f"nexoro-live-desk-{nonce}",
        "Nexoro Live Desk",
        agent_id=agent,
        can_send=True,
    )
    sender = m.provider.create_inbox(
        KEY, f"nexoro-live-sender-{nonce}", "Nexoro Live Sender", f"nx-live-sender-{nonce}"
    )
    assert desk.address.endswith("@agentmail.to") and sender.address.endswith(
        "@agentmail.to"
    )  # both ends are ours
    m.repo.add_grant(OWNER, connection.id, agent)
    m.skill(agent, [SEND_TOOL, "agentmail.list_messages", "agentmail.get_message"])
    print(f"\ndesk inbox   : {desk.address}\nsender inbox : {sender.address}")  # noqa: T201

    # 1) real inbound email: sender inbox -> desk inbox (fixture traffic between our own two inboxes)
    subject = f"Live check {nonce}"
    m.provider.execute(
        "agentmail.send_message",
        {
            "inbox_id": sender.external_id,
            "to": [desk.address],
            "subject": subject,
            "text": f"Please confirm receipt {nonce}.",
        },
        KEY,
    )

    def arrived() -> Any:
        listing = m.provider.execute(
            "agentmail.list_messages", {"inbox_id": desk.external_id, "limit": 20}, KEY
        )
        return next((x for x in listing["messages"] if subject in x.get("subject", "")), None)

    summary = wait_for(arrived, "the inbound email in the desk inbox")
    full = m.provider.execute(
        "agentmail.get_message",
        {"inbox_id": desk.external_id, "message_id": summary["message_id"]},
        KEY,
    )
    print("inbound message fields:", sorted(full))  # noqa: T201

    # 2) the real message, delivered as a signed webhook (signed locally), stored, routed, proposed
    service = m.service()
    body = {
        "inbox_id": desk.external_id,
        "message_id": full["message_id"],
        "thread_id": full.get("thread_id", ""),
        "from": full.get("from", sender.address),
        "to": [desk.address],
        "subject": full.get("subject", subject),
        "text": full.get("text", ""),
        "timestamp": datetime.now(UTC).isoformat(),
    }
    headers, raw = m.delivery(
        connection.id, desk.external_id, event_id=f"live-{nonce}", secret=LOCAL_SECRET, message=body
    )
    stored = m.inbound.ingest(service, connection.id, headers, raw)
    assert (
        stored.status == "stored"
        and m.inbound.ingest(service, connection.id, headers, raw).status == "duplicate"
    )  # duplicate delivery stored once
    router = InboundRouter(m.chan_repo, m.agents, m.tasks, ALIASES)
    assert router.process(service, stored.event_id).status.value == "routed"  # type: ignore[arg-type]
    proposal_text = f"Receipt confirmed ({nonce}). Thank you."
    model = ScriptedProvider(
        ModelResponse(
            text=proposal_text,
            stop_reason="end_turn",
            usage=Usage(input_tokens=1, output_tokens=1),
            model="m",
        )
    )
    sandbox, executor = build_manager(m)
    runner = TaskRunner(m.tasks, executor, sandbox, model=model)
    for _ in range(6):
        if runner.run_once(MEMBER, "dispatcher").outcome == "idle":
            break
    [proposal] = m.replies.collect(service)
    assert (proposal.tenant_id, proposal.agent_id, proposal.inbox_address, proposal.body) == (
        m.tasks.get(MEMBER, proposal.origin_task_id).tenant_id,
        agent,
        desk.address,
        proposal_text,
    )
    assert (
        proposal.recipient == sender.address and proposal.status is ReplyStatus.PENDING
    )  # the reply goes to the sender inbox, ours

    # 3) unauthorized approvals stay blocked; nothing has been sent by the workflow yet
    for who in (MEMBER, VIEWER, service.principal):
        with pytest.raises(PermissionDeniedError):
            m.replies.approve(who, proposal.id, proposal.payload_digest or "")
    for _ in range(3):
        runner.run_once(MEMBER, "dispatcher")
    sent_before = [
        x
        for x in m.provider.execute(
            "agentmail.list_messages", {"inbox_id": sender.external_id, "limit": 20}, KEY
        )["messages"]
        if f"Re: {subject}" in x.get("subject", "")
    ]
    assert sent_before == []

    # 4) the owner approves THIS message; the send task runs through the existing gate; one real email
    approved = m.replies.approve(OWNER, proposal.id, proposal.payload_digest or "")
    assert approved.status is ReplyStatus.APPROVED
    for _ in range(6):
        runner.run_once(MEMBER, "dispatcher")
    assert m.replies.sync(service) == 1
    done = m.replies.get_proposal(OWNER, proposal.id)
    assert done.status is ReplyStatus.SENT and done.message_id, (
        "the provider message id must be recorded"
    )
    print("recorded provider message id:", done.message_id)  # noqa: T201

    # 5) the reply really arrived, exactly once, and a re-run / re-approval sends nothing more
    got = wait_for(
        lambda: [
            x
            for x in m.provider.execute(
                "agentmail.list_messages", {"inbox_id": sender.external_id, "limit": 20}, KEY
            )["messages"]
            if f"Re: {subject}" in x.get("subject", "")
        ],
        "the reply in the sender inbox",
    )
    for _ in range(4):
        runner.run_once(MEMBER, "dispatcher")
    assert (
        m.replies.approve(OWNER, proposal.id, proposal.payload_digest or "").status
        is ReplyStatus.SENT
    )
    again = [
        x
        for x in m.provider.execute(
            "agentmail.list_messages", {"inbox_id": sender.external_id, "limit": 20}, KEY
        )["messages"]
        if f"Re: {subject}" in x.get("subject", "")
    ]
    assert len(got) == 1 and len(again) == 1

    # 6) rejection: a second email is proposed, rejected, and never sent
    headers2, raw2 = m.delivery(
        connection.id,
        desk.external_id,
        event_id=f"live-{nonce}-2",
        secret=LOCAL_SECRET,
        message={**body, "message_id": body["message_id"] + "-2", "subject": subject + " two"},
    )
    second = m.inbound.ingest(service, connection.id, headers2, raw2)
    router.process(service, second.event_id)  # type: ignore[arg-type]
    model2 = ScriptedProvider(
        ModelResponse(
            text="Second reply",
            stop_reason="end_turn",
            usage=Usage(input_tokens=1, output_tokens=1),
            model="m",
        )
    )
    runner2 = TaskRunner(m.tasks, executor, sandbox, model=model2)
    for _ in range(6):
        runner2.run_once(MEMBER, "dispatcher")
    [second_proposal] = m.replies.collect(service)
    assert (
        m.replies.reject(OWNER, second_proposal.id, "live rejection check").status
        is ReplyStatus.REJECTED
    )
    for _ in range(4):
        runner2.run_once(MEMBER, "dispatcher")
    with pytest.raises(ConflictError):
        m.replies.approve(OWNER, second_proposal.id, second_proposal.payload_digest or "")
    time.sleep(8)
    rejected_sent = [
        x
        for x in m.provider.execute(
            "agentmail.list_messages", {"inbox_id": sender.external_id, "limit": 20}, KEY
        )["messages"]
        if "two" in x.get("subject", "") and x.get("subject", "").startswith("Re:")
    ]
    assert rejected_sent == []


@pytest.mark.skipif(
    not (WRITE and os.environ.get("NEXORO_LIVE_PUBLIC_BASE_URL", "").startswith("https://")),
    reason="NEXORO_LIVE_ALLOW_WRITE=1 and NEXORO_LIVE_PUBLIC_BASE_URL (https) required",
)
def test_webhook_registration_against_real_agentmail() -> None:
    """The ONE external write of this test: a real webhook subscription (message.received) whose URL
    carries the tenant and connection ids. It checks the documented response gives a signing secret
    and seals it; a real signed DELIVERY needs the deployment behind that URL and is a manual step."""
    m = Mail()
    m.provider._transport = UrllibTransport()
    base = os.environ["NEXORO_LIVE_PUBLIC_BASE_URL"]
    connection = m.connections.connect_api_key(OWNER, "agentmail", "live-webhook", KEY, base)
    secret = m.connections.webhook_secret(OWNER, connection)
    assert secret.startswith("whsec_")  # the documented Svix secret format
    print(
        "registered delivery URL:",
        f"{base.rstrip('/')}/api/v1/webhooks/mail/{TENANT_A}/{connection.id}",
    )  # noqa: T201
