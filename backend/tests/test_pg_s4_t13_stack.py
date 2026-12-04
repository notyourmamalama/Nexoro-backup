# ruff: noqa: E501, S101, F811, F401
"""S4-T13 on the REAL local stack, without Agent Identity and without a mailbox: a throwaway PostgreSQL 17, the production
API app (real routes, real JWT authentication), the production worker runtime (real dispatcher, executor, mailbox
automation, planner and reply collection), the REAL S4-T13 guard installed through its own ``install`` and the REAL
S4-T13 driver. The only doubles are the provider (a local object that answers like Agent Identity and records every
request; nothing leaves the process) and the model (the dev stack's scripted brain: no AI, no network, no cost).
Skipped unless NEXORO_IT_PG_BIN is set."""

import base64
import json
import threading
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.agents.models import AgentCreate
from app.comms.models import ChannelKind, NewChannel
from app.comms.postgres import PostgresChannelRepository
from app.connectors import agentidentity, crypto
from app.connectors.http import HttpResponse
from app.connectors.models import AuthType
from app.connectors.provider import ProviderError
from app.connectors.repository import NewConnection
from app.execution.runtime import build_runtime
from app.skills.models import SkillCreate
from app.worker import Worker
from tests.pg_support import Member, principal_of
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    Stack,
    _scripted,
    _worker_env,
    fresh_cluster,
    pg_cluster,
    stack,
)
from tests.test_pg_usage_api import production_client
from tools import s4_t12_live as t12live
from tools import s4_t13_guard as g13
from tools import s4_t13_live as live
from tools.dev_stack import DevBrain

pytestmark = pytest.mark.pgreal

ADDRESS = "research-agent@agent-identity.dev"
IDENTITY = "idn_s4t13"
HOST = g13.HOST
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}
DRAFT, SEND = "agentidentity.create_draft", "agentidentity.send_message"


class Provider:
    """A local Agent Identity: answers the mailbox list, creates drafts and 'sends', and records EVERYTHING."""

    def __init__(self, recipient: str) -> None:
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.draft_bodies: list[dict[str, Any]] = []
        self.send_bodies: list[dict[str, Any]] = []
        self.send_error: str | None = None
        self.inbox = [
            {
                "id": f"msg_{label}", "thread_id": f"th_{label}", "direction": "inbound",
                "from": [{"address": recipient, "name": "Owner"}], "to": [{"address": ADDRESS, "name": None}],
                "subject": f"S4T13-{label.upper()} test", "text_body": f"Please confirm reference S4T13-{label.upper()}.",
                "created_at": f"2026-12-01T10:0{n}:00Z",
            }
            for n, label in enumerate(("a", "b"))
        ]  # fmt: skip

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        params: Any = None,
        form: Any = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        path = url[len(HOST) :]
        with self.lock:
            self.requests.append((method, path))
            if method == "GET" and path.endswith("/mail/messages"):
                return HttpResponse(
                    200, json.dumps({"items": self.inbox, "next_cursor": None}).encode()
                )
            if method == "POST" and path.endswith("/mail/drafts"):
                self.draft_bodies.append(json.loads(body or b"{}"))
                n = len(self.draft_bodies)
                return HttpResponse(
                    201,
                    json.dumps(
                        {
                            "id": f"draft_{n}",
                            "thread_id": f"th_{n}",
                            "direction": "outbound",
                            "status": "draft",
                        }
                    ).encode(),
                )
            if method == "POST" and path.endswith("/mail/send"):
                self.send_bodies.append(json.loads(body or b"{}"))
                if self.send_error:
                    raise ProviderError(self.send_error)
                return HttpResponse(
                    202,
                    json.dumps(
                        {"id": "sent_1", "thread_id": "th_b", "status": "sent", "folder": "sent"}
                    ).encode(),
                )
            return HttpResponse(404, b'{"error": {"code": "not_found"}}')

    def sends(self) -> int:
        return len([r for r in self.requests if r[0] == "POST" and r[1].endswith("/mail/send")])

    def drafts(self) -> int:
        return len([r for r in self.requests if r[0] == "POST" and r[1].endswith("/mail/drafts")])


class Rig:
    """The whole local stack for one tenant, plus the people (who act only through the real API) and the worker."""

    def __init__(self, stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.stack, self.tmp = stack, tmp_path
        monkeypatch.setattr(t12live, "EVIDENCE", tmp_path)
        self.owner = stack.member()
        self.dispatcher = stack.member(self.owner.tenant, role="member")
        self.viewer = stack.member(self.owner.tenant, role="viewer")
        self.po = principal_of(self.owner)
        self.provider = Provider(g13.RECIPIENT)
        # the guard's fixed boundary points at THIS throwaway tenant, mailbox and owner (this test only)
        monkeypatch.setattr(g13, "TENANT", str(self.owner.tenant))
        monkeypatch.setattr(g13, "CHANNEL_ADDRESS", ADDRESS)
        monkeypatch.setattr(g13, "CHANNEL_ID", IDENTITY)
        monkeypatch.setattr(g13, "HUMAN_APPROVERS", frozenset({str(self.owner.user)}))
        monkeypatch.setattr(
            g13, "UrllibTransport", lambda: self.provider
        )  # the guard's inner transport: no network
        self.log = tmp_path / "guard.jsonl"
        self.guard = g13.install(self.log, g13.DbEvidence(stack.cluster.port), models=False)
        # a deployment's environment for this disposable cluster
        key = base64.urlsafe_b64encode(bytes(range(32))).decode()
        self.env = {
            **_worker_env(stack.cluster, [self.dispatcher], [self.dispatcher], {}),
            "NEXORO_CREDENTIAL_KEY_ID": "it-cred-1",
            "NEXORO_CREDENTIAL_KEY": key,
            "NEXORO_WEBHOOK_TARGETS": f"{self.owner.tenant}:{self.viewer.user}",
            "NEXORO_MAILBOX_PULL_SECONDS": "5",
        }
        cipher = crypto.load_cipher(self.env)
        assert cipher is not None
        _scripted(monkeypatch, DevBrain(0))
        # the tenant's data: an Agent Identity connection (sealed), its mailbox, a Research Agent with the draft AND send
        # skills, the grant, and sending OFF
        connection = uuid4()
        sealed = cipher.seal(
            b'{"access_token": "aid_local_double_key"}',
            purpose="connection",
            tenant_id=self.owner.tenant,
            record_id=str(connection),
        )
        stack.connectors.insert_connection(
            self.po,
            NewConnection(
                connection, "agentidentity", "mail", AuthType.API_KEY, ["agentidentity.mailbox"]
            ),
            sealed,
        )
        self.channels = PostgresChannelRepository(stack.engine, stack.signer)
        self.channel = self.channels.insert_channel(
            self.po,
            NewChannel(
                uuid4(), connection, ChannelKind.EMAIL, "agentidentity", IDENTITY, ADDRESS, False
            ),
        )
        self.agent = stack.agents.create(
            self.po, AgentCreate(name="Research Agent", instructions="work")
        ).id
        for tool in (DRAFT, SEND):
            skill = stack.skills.create_skill(
                self.po,
                SkillCreate(
                    name=tool,
                    instructions="Mail.",
                    required_tools=[{"name": tool}],
                    input_schema=CONTRACT,
                    output_schema=CONTRACT,
                ),
            )
            stack.skills.assign(self.po, self.agent, skill.id, 1)
        stack.connectors.add_grant(self.po, connection, self.agent)
        self.channels.assign(self.po, self.channel.id, self.agent, can_send=False)
        # the production API and worker, built AFTER the guard so their providers carry the guarded transport
        self.client, self.token, _ = production_client(stack, monkeypatch)
        self.runtime = build_runtime(self.env, stack.cluster.app_engine(), worker="s4t13-it")
        self.worker = Worker(self.runtime.dispatcher, 0.1, inbound=self.runtime.inbound)
        self.said: list[str] = []
        self.todo: list[Any] = []
        self.reject_a = self.approve_b = False
        self.events: dict[str, str] = {}

    # ---- the people, through the real API
    def api(
        self, method: str, path: str, body: dict[str, Any] | None = None, who: Member | None = None
    ) -> tuple[int, Any]:
        r = self.client.request(
            method,
            f"/api/v1/client/tenants/{self.owner.tenant}{path}",
            headers=self.token(who or self.owner),
            json=body,
        )
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def say(self, line: str) -> None:
        self.said.append(line)
        if "ready for REJECTION" in line:
            self.reject_a = True

    def tick(self) -> None:
        """What happens between two polls of the driver: a worker pass, then what the humans do."""
        self.worker.run_once()
        if self.reject_a:
            self.reject_a = False
            prop = self.row(
                "select id from nexoro.reply_proposals where event_id = %s", self.events["a"]
            )
            assert (
                self.api("POST", f"/replies/{prop[0][0]}/reject", {"reason": "not this one"})[0]
                == 200
            )
        if self.approve_b:
            self.approve_b = False
            prop = self.row(
                "select id, payload_digest from nexoro.reply_proposals where event_id = %s",
                self.events["b"],
            )
            self.last_approve = self.api(
                "POST", f"/replies/{prop[0][0]}/approve", {"payload_digest": prop[0][1]}
            )

    def row(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        return self.stack.read(self.owner, sql, tuple(params))

    def pull_and_plan(self) -> None:
        self.worker.run_once()  # ONE scheduled pass: pull the mailbox, store the two emails, plan their pending tasks
        for label in ("a", "b"):
            [(event_id,)] = self.row(
                "select id from nexoro.channel_events where subject like %s",
                f"S4T13-{label.upper()}%",
            )
            self.events[label] = str(event_id)

    def driver(self, sleep: Any = None) -> live.Driver:
        ports = live.Ports(
            store=live.PgStore(self.stack.cluster.port), api=lambda m, p, b: self.api(m, p, b), log=self.log,
            env={"NEXORO_S4T13_APPROVED": "1"}, say=self.say, sleep=sleep or (lambda s: self.tick()), wait_seconds=120, poll_seconds=0,
        )  # fmt: skip
        return live.Driver(ports)

    def can_send(self) -> bool:
        return bool(
            self.row(
                "select can_send from nexoro.channel_agents where channel_id = %s", self.channel.id
            )[0][0]
        )

    def to_authorized(self) -> live.Driver:
        self.pull_and_plan()
        d = self.driver()
        d.draft(self.events["a"], self.events["b"], authorize_window=True)
        state = json.loads(
            self.log.with_name(self.log.name + ".state.json").read_text(encoding="utf-8")
        )
        d.authorize(state["b"]["proposal_id"], state["b"]["payload_digest"][:12])
        return d

    def close(self) -> None:
        self.runtime.close()
        g13.uninstall()


@pytest.fixture
def rig(stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    r = Rig(stack, monkeypatch, tmp_path)
    yield r
    r.close()


def test_the_guard_installs_and_the_stack_pulls_and_plans_two_pending_drafts_through_it(
    rig: Rig,
) -> None:
    summary = g13.summarize(rig.log)
    assert summary["installed"] and summary["rail"] == "s4t13" and not summary["trips"]
    rig.pull_and_plan()
    assert rig.provider.drafts() == 0 and rig.provider.sends() == 0
    assert (
        g13.summarize(rig.log)["gets"] >= 1
    )  # the scheduled pull went through the guard (reads only)
    pending = rig.row(
        "select status, agent_id from nexoro.tasks where idempotency_key like 'email-draft:%%'"
    )
    assert sorted(pending) == [("pending", None), ("pending", None)]
    assert all(c.ok for c in rig.driver().preflight(rig.events["a"], rig.events["b"]))
    assert rig.can_send() is False


def test_the_whole_sequence_on_the_real_stack_rejects_a_sends_nothing_then_sends_b_exactly_once(
    rig: Rig,
) -> None:
    d = rig.to_authorized()
    # both drafts exist as separate proposals with their own approvals; A is rejected; sending is open only now
    props = {
        r[0]: r
        for r in rig.row(
            "select event_id, status, recipient, payload_digest, body, id from nexoro.reply_proposals"
        )
    }
    a, b = props[UUID(rig.events["a"])], props[UUID(rig.events["b"])]
    assert (a[1], b[1], a[2], b[2]) == ("rejected", "pending", g13.RECIPIENT, g13.RECIPIENT) and a[
        3
    ] != b[3]
    assert rig.provider.drafts() == 2 and rig.provider.sends() == 0  # rejecting A made zero sends
    assert rig.can_send() is True and g13.summarize(rig.log)["send_authorized"]
    body_before = b[4]
    rig.approve_b = (
        True  # the human decision, through the real API, with the digest the owner was shown
    )
    assert d.finish() == 0
    assert rig.last_approve[0] == 200
    assert rig.provider.sends() == 1 and rig.provider.send_bodies[0]["to"] == [g13.RECIPIENT]
    assert (
        rig.provider.send_bodies[0]["text"] == body_before
    )  # B's content never changed between display and send
    final = {
        r[0]: r
        for r in rig.row(
            "select event_id, status, message_id, payload_digest from nexoro.reply_proposals"
        )
    }
    assert (
        final[UUID(rig.events["b"])][1:3] == ("sent", "sent_1")
        and final[UUID(rig.events["b"])][3] == b[3]
    )
    assert final[UUID(rig.events["a"])][1] == "rejected"
    statuses = [
        r[0] for r in rig.row("select status from nexoro.tool_executions where tool_id = %s", SEND)
    ]
    assert statuses.count("succeeded") == 1 and set(statuses) <= {
        "succeeded",
        "denied",
    }  # one send; the rest are gate refusals
    assert rig.can_send() is False  # cleanup closed the window
    summary = g13.summarize(rig.log)
    assert (summary["drafts"], summary["sends"], summary["send_outcome"], summary["trips"]) == (
        2,
        1,
        "accepted",
        [],
    )
    evidence = json.loads(next(rig.tmp.glob("s4-t13-live-*.json")).read_text(encoding="utf-8"))
    assert evidence["outcome"][
        "provider_message_id"
    ] == "sent_1" and "aid_local_double_key" not in json.dumps(evidence)


def test_duplicate_and_concurrent_send_attempts_after_the_send_are_blocked_at_the_real_transport(
    rig: Rig,
) -> None:
    d = rig.to_authorized()
    rig.approve_b = True
    assert d.finish() == 0 and rig.provider.sends() == 1
    results: list[Any] = []

    def again() -> None:
        transport = (
            agentidentity.UrllibTransport()
        )  # what any provider instance in this process now holds: the guarded one
        try:
            transport.request(
                "POST",
                f"{HOST}/identities/{IDENTITY}/mail/send",
                body=json.dumps({"to": [g13.RECIPIENT], "subject": "x", "text": "y"}).encode(),
            )
            results.append("sent")
        except ProviderError:
            results.append("refused")

    threads = [threading.Thread(target=again) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["refused"] * 8 and rig.provider.sends() == 1


def test_no_send_happens_without_the_explicit_authorization_even_with_a_human_approval(
    rig: Rig,
) -> None:
    rig.pull_and_plan()
    d = rig.driver()
    d.draft(
        rig.events["a"], rig.events["b"], authorize_window=True
    )  # window open, B waiting; authorize NOT called
    rig.approve_b = True
    for _ in range(6):
        rig.tick()  # the worker runs the approved send task: the guard must refuse it
    assert rig.provider.sends() == 0
    summary = g13.summarize(rig.log)
    assert (
        any("live_send_not_authorized" in t for t in summary["trips"])
        and not summary["send_claimed"]
    )
    [(status, code)] = rig.row(
        "select status, error_code from nexoro.reply_proposals where event_id = %s", rig.events["b"]
    )
    assert status in (
        "approved",
        "pending",
        "failed",
    )  # whatever the sync recorded, nothing was sent
    assert d.finish() == live.EXIT_REFUSED and rig.can_send() is False and rig.provider.sends() == 0


def test_an_uncertain_provider_outcome_stops_for_manual_reconciliation_and_is_never_retried(
    rig: Rig,
) -> None:
    d = rig.to_authorized()
    rig.provider.send_error = "timeout"
    rig.approve_b = True
    assert d.finish() == live.EXIT_UNCERTAIN
    assert rig.provider.sends() == 1  # the one attempt
    for _ in range(8):
        rig.tick()  # more worker passes, executor retries, recovery: nothing may resend
    assert rig.provider.sends() == 1 and rig.guard.claim_path.exists()
    summary = g13.summarize(rig.log)
    assert summary["send_outcome"] == "unknown" and summary["sends"] == 1
    [(status, code)] = rig.row(
        "select status, error_code from nexoro.reply_proposals where event_id = %s", rig.events["b"]
    )
    assert (
        status in ("approved", "failed") and rig.can_send() is False
    )  # the window is closed; a person must reconcile


def test_cleanup_after_a_mid_run_stop_closes_the_window(rig: Rig) -> None:
    rig.pull_and_plan()
    d = rig.driver(
        sleep=lambda s: rig.worker.run_once()
    )  # nobody rejects draft A: the wait times out
    d.p.wait_seconds = 1.0
    with pytest.raises(live.Abort) as stop:
        d.draft(rig.events["a"], rig.events["b"], authorize_window=True)
    assert stop.value.code == live.EXIT_TIMEOUT
    assert rig.can_send() is False and rig.provider.sends() == 0
