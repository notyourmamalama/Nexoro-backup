# ruff: noqa: E501, S101
"""S4-T13 live driver, offline. A fake platform store, a fake "stack" that issues provider requests only through the
REAL guard transport, and simulated humans who act from inside the driver's wait loop. No database, no network, no
model, no mailbox, no worker."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.connectors.provider import ProviderError
from tests.test_s4_t13_guard import HOST, Inner
from tools import s4_t12_live as t12live
from tools import s4_t13_guard as g13
from tools import s4_t13_live as live

OWNER = next(iter(g13.HUMAN_APPROVERS))
SERVICE = "00000000-0000-4000-8000-0000000005a1"
AGENT = "c2e877bf-8455-46b9-b726-22dd1219c7ae"
EA, EB = "evt-a", "evt-b"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


class World:
    """The platform's records and the stack that writes them. Everything the real worker would do is explicit."""

    def __init__(self, log: Path) -> None:
        self.log, self.clock = log, Clock()
        self.can_send = False
        self.proposals: dict[str, dict[str, Any]] = {}
        self.executions: dict[str, list[dict[str, Any]]] = {}
        self.assigned: set[str] = set()
        self.skill, self.events_ok = True, True
        self.guard = g13.Guard13(log, self, now=self.clock.now)
        self.guard.record(kind="installed", rail="s4t13")
        self.inner = Inner()
        self.transport = g13.GuardedTransport(self.inner, self.guard)
        self.hooks: list[Any] = []  # actions a person takes, each run once from the driver's sleeps

    # ---- evidence source for the guard
    def find(self, content_hash: str) -> list[g13.Evidence]:
        out = []
        for p in self.proposals.values():
            ev = g13.Evidence(
                proposal_id=p["id"], tenant_id=g13.TENANT, channel_address=p["inbox_address"], proposal_status=p["status"], message_id=p["message_id"],
                approval_status=p["approval_status"], approved_by=p["approved_by"], requested_by=SERVICE, approver_role="owner" if p["approved_by"] in g13.HUMAN_APPROVERS else "member",
                decided_at=p["decided_at"], consumed_at=p["consumed_at"], expires_at=p["expires_at"], payload_digest=p["payload_digest"],
                proposal_to=(p["recipient"],), proposal_subject=p["subject"], proposal_text=p["body"],
                approved_to=(p["recipient"],), approved_subject=p["approved_subject"], approved_text=p["approved_body"],
            )  # fmt: skip
            if (
                g13.content_hash(ev.approved_to, ev.approved_subject, ev.approved_text)
                == content_hash
            ):
                out.append(ev)
        return out

    # ---- Store
    def channels(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "ch1",
                "provider": "agentidentity",
                "address": g13.CHANNEL_ADDRESS,
                "external_id": g13.CHANNEL_ID,
                "status": "active",
                "tenant_id": g13.TENANT,
            }
        ]

    def assignments(self, channel_id: str) -> list[dict[str, Any]]:
        return [{"agent_id": AGENT, "can_send": self.can_send}]

    def event(self, event_id: str) -> dict[str, Any] | None:
        return {
            "id": event_id,
            "sender": f"Owner <{g13.RECIPIENT}>",
            "status": "routed",
            "tenant_id": g13.TENANT,
            "thread_id": f"th-{event_id}",
        }

    def draft_task(self, event_id: str) -> dict[str, Any] | None:
        return {
            "id": f"task-{event_id}",
            "status": "pending",
            "agent_id": AGENT if event_id in self.assigned else None,
        }

    def ledger_rows(self, event_id: str) -> int:
        return 0

    def proposal(self, event_id: str) -> dict[str, Any] | None:
        return self.proposals.get(event_id)

    def baseline(self) -> dict[str, int]:
        return {
            "proposals": len(self.proposals),
            "approvals": len(self.proposals),
            "sends": sum(len(v) for v in self.executions.values()),
        }

    def executions_of(self, task_id: str) -> list[dict[str, Any]]:
        return self.executions.get(task_id, [])

    def owner_role(self, user_id: str) -> str | None:
        return "owner" if user_id == OWNER else "member"

    def research_agent(self) -> str | None:
        return AGENT

    def send_skill_assigned(self, agent_id: str) -> bool:
        return self.skill

    # ---- the stack
    def assign(self, event_id: str) -> None:
        self.assigned.add(event_id)
        body, subject = f"Thank you for {event_id}. We will reply soon.\n", f"Re: {event_id}"
        self.transport.request(
            "POST",
            f"{HOST}/identities/{g13.CHANNEL_ID}/mail/drafts",
            body=json.dumps({"to": [g13.RECIPIENT], "subject": subject, "text": body}).encode(),
        )
        self.proposals[event_id] = {
            "id": f"prop-{event_id}", "tenant_id": g13.TENANT, "recipient": g13.RECIPIENT, "inbox_address": g13.CHANNEL_ADDRESS, "subject": subject, "body": body.strip(),
            "approved_subject": subject, "approved_body": body.strip(), "status": "pending", "blocked_reason": None, "approval_id": f"ap-{event_id}", "approval_status": "pending",
            "payload_digest": (event_id[-1] * 64), "send_task_id": f"send-{event_id}", "origin_task_id": f"task-{event_id}", "reviewer_id": None, "decided_at": None,
            "approved_by": None, "requested_by": SERVICE, "consumed_at": None, "expires_at": T0 + timedelta(hours=24), "message_id": None, "error_code": None,
        }  # fmt: skip

    # ---- the people
    def reject(self, event_id: str, by: str = OWNER) -> None:
        p = self.proposals[event_id]
        p.update(
            status="rejected",
            approval_status="rejected",
            reviewer_id=by,
            decided_at=self.clock.now(),
        )

    def approve(self, event_id: str, by: str = OWNER) -> None:
        p = self.proposals[event_id]
        p.update(
            status="approved",
            approval_status="approved",
            reviewer_id=by,
            approved_by=by,
            decided_at=self.clock.now(),
        )

    def worker_send(self, event_id: str) -> None:
        p = self.proposals[event_id]
        p["approval_status"], p["consumed_at"] = "consumed", self.clock.now()
        self.executions.setdefault(p["send_task_id"], [])
        try:
            r = self.transport.request(
                "POST",
                f"{HOST}/identities/{g13.CHANNEL_ID}/mail/send",
                headers={"idempotency-key": "nx-1"},
                body=json.dumps(
                    {
                        "to": [g13.RECIPIENT],
                        "subject": p["approved_subject"],
                        "text": p["approved_body"],
                    }
                ).encode(),
            )
        except ProviderError as error:
            self.executions[p["send_task_id"]].append(
                {
                    "tool_id": live.SEND_TOOL,
                    "status": "failed",
                    "error_code": error.reason if hasattr(error, "reason") else "x",
                }
            )
            p.update(
                status="failed",
                error_code="outcome_unknown" if self.guard.claim_path.exists() else "forbidden",
            )
            return
        self.executions[p["send_task_id"]].append(
            {"tool_id": live.SEND_TOOL, "status": "succeeded", "error_code": None}
        )
        p.update(status="sent", message_id=json.loads(r.body)["id"])


class Store:
    """The driver's Store view over the World (executions are keyed by task)."""

    def __init__(self, w: World) -> None:
        self.w = w

    def __getattr__(self, name: str) -> Any:
        return getattr(self.w, name)

    def executions(self, task_id: str) -> list[dict[str, Any]]:
        return self.w.executions_of(task_id)


def build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str
) -> tuple[World, live.Driver, list[str], list[tuple[str, str, Any]]]:
    monkeypatch.setattr(t12live, "EVIDENCE", tmp_path)
    w = World(tmp_path / "guard.jsonl")
    said: list[str] = []
    api_calls: list[tuple[str, str, Any]] = []

    def api(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        api_calls.append((method, path, body))
        if method == "PATCH":
            w.can_send = bool(body and body["can_send"])
            return 200, {}
        if method == "POST" and path.startswith("/tasks/task-"):
            w.assign(path.split("/")[2].removeprefix("task-"))
            return 200, {}
        return 404, None

    def sleep(seconds: float) -> None:
        w.clock.sleep(seconds)
        if w.hooks:
            w.hooks.pop(0)()

    ports = live.Ports(
        store=Store(w), api=api, log=w.log, env={"NEXORO_S4T13_APPROVED": "1", **env}, say=said.append, sleep=sleep, now=w.clock.now,
        wait_seconds=60, poll_seconds=5, provider_reads=lambda thread: {"messages": [{"direction": "outbound", "status": "sent"}]},
    )  # fmt: skip
    return w, live.Driver(ports), said, api_calls


def run_to_authorized(w: World, d: live.Driver) -> None:
    w.hooks = [lambda: w.reject(EA)]
    d.draft(EA, EB, authorize_window=True)
    d.authorize(f"prop-{EB}", (EB[-1] * 64)[:12])


def test_the_whole_sequence_ends_with_exactly_one_human_approved_send_and_a_closed_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, said, api_calls = build(tmp_path, monkeypatch)
    assert all(c.ok for c in d.preflight(EA, EB)) and not w.can_send
    run_to_authorized(w, d)
    assert (
        w.can_send and w.guard.drafts == 2 and not w.inner.sends()
    )  # rejection: zero sends; window open
    assert any("DRAFT B" in line for line in said) and any(g13.RECIPIENT in line for line in said)

    def human_then_worker() -> None:
        w.approve(EB)
        w.worker_send(EB)

    w.hooks = [human_then_worker]
    assert d.finish() == 0
    assert (
        len(w.inner.sends()) == 1
        and w.proposals[EB]["status"] == "sent"
        and w.proposals[EA]["status"] == "rejected"
    )
    assert not w.can_send  # cleanup
    assert w.proposals[f"{EA}"]["message_id"] is None and w.executions.get(f"send-{EA}") in (
        None,
        [],
    )
    evidence = json.loads(next(tmp_path.glob("s4-t13-live-*.json")).read_text(encoding="utf-8"))
    assert (
        evidence["outcome"]["provider_message_id"] == "msg_1"
        and evidence["outcome"]["approver"] == OWNER
    )
    assert (
        "not verified" in evidence["acceptance_is_not_delivery"]
        and "ACCEPTED" in evidence["acceptance_is_not_delivery"]
    )
    assert (
        "token" not in json.dumps(evidence).lower()
        and "authorization" not in json.dumps(evidence).lower()
    )
    assert {(m, p) for m, p, _ in api_calls} <= {
        ("PATCH", "/channels/ch1/assignments/" + AGENT)
    } | {("POST", f"/tasks/task-{e}/assign") for e in (EA, EB)}


def test_the_driver_has_no_code_path_to_approve_reject_resolve_or_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert set(live.ALLOWED_API) == {
        ("PATCH", "/channels/{channel}/assignments/{agent}"),
        ("POST", "/tasks/{task}/assign"),
    }
    source = Path(live.__file__).read_text(encoding="utf-8")
    assert (
        "/approve" not in source
        and "/reject" not in source
        and "/resolve" not in source
        and "/revise" not in source
    )


@pytest.mark.parametrize(
    "name,break_it",
    [
        ("approval variable missing", lambda w: None),
        ("can_send already on", lambda w: setattr(w, "can_send", True)),
        ("earlier test activity", lambda w: w.proposals.__setitem__("x", {"id": "x"})),
        ("send skill missing", lambda w: setattr(w, "skill", False)),
    ],
)
def test_a_failed_preflight_refuses_everything_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, break_it: Any
) -> None:
    w, d, _, api_calls = build(
        tmp_path,
        monkeypatch,
        **({"NEXORO_S4T13_APPROVED": "0"} if name == "approval variable missing" else {}),
    )
    break_it(w)
    with pytest.raises(live.Abort) as stop:
        d.draft(EA, EB, authorize_window=True)
    assert stop.value.code == live.EXIT_REFUSED and api_calls == [] and not w.inner.sent, name


def test_a_wrong_recipient_wrong_channel_or_missing_guard_fails_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    w.event = lambda event_id: {
        "id": event_id,
        "sender": "Other <other@example.com>",
        "status": "routed",
        "tenant_id": g13.TENANT,
        "thread_id": "t",
    }  # type: ignore[method-assign]
    assert not next(c for c in d.preflight(EA, EB) if "authorized recipient" in c.name).ok
    (tmp_path / "2").mkdir()
    w2, d2, _, _ = build(tmp_path / "2", monkeypatch)
    w2.channels = lambda: [
        {
            "id": "ch1",
            "provider": "agentidentity",
            "address": "other@agent-identity.dev",
            "external_id": "x",
            "status": "active",
            "tenant_id": g13.TENANT,
        }
    ]  # type: ignore[method-assign]
    assert not next(c for c in d2.preflight(EA, EB) if "authorized inbox" in c.name).ok
    (tmp_path / "3").mkdir()
    d3 = live.Driver(replace(d.p, log=tmp_path / "3" / "none.jsonl"))
    assert not next(c for c in d3.preflight(EA, EB) if "guard is installed" in c.name).ok


def test_without_authorize_window_nothing_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, api_calls = build(tmp_path, monkeypatch)
    with pytest.raises(live.Abort):
        d.draft(EA, EB, authorize_window=False)
    assert api_calls == [] and not w.can_send


def test_an_authorization_for_another_proposal_or_digest_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    w.hooks = [lambda: w.reject(EA)]
    d.draft(EA, EB, authorize_window=True)
    for pid, dig in (
        (f"prop-{EA}", EA[-1] * 12),
        (f"prop-{EB}", "0" * 12),
        (f"prop-{EB}", "bb"),
        ("nope", EB[-1] * 12),
    ):
        with pytest.raises(live.Abort):
            d.authorize(pid, dig)
    assert not w.guard.auth_path.exists()


def test_the_rejection_must_be_by_the_authorized_human_and_without_any_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    w.hooks = [
        lambda: w.reject(EA, by="11111111-1111-4111-8111-111111111111")
    ]  # someone who is not the authorized owner
    with pytest.raises(live.Abort):
        d.draft(EA, EB, authorize_window=True)
    assert not w.can_send  # a stop closes the window
    assert w.inner.sends() == []


def test_a_rejected_proposal_can_never_reach_the_provider_even_if_a_send_is_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)
    with pytest.raises(ProviderError):
        w.transport.request(
            "POST",
            f"{HOST}/identities/{g13.CHANNEL_ID}/mail/send",
            body=json.dumps(
                {
                    "to": [g13.RECIPIENT],
                    "subject": w.proposals[EA]["subject"],
                    "text": w.proposals[EA]["body"],
                }
            ).encode(),
        )
    assert w.inner.sends() == [] and g13.summarize(w.log)["trips"]


def test_finish_without_the_send_authorization_is_refused_and_still_closes_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    w.hooks = [lambda: w.reject(EA)]
    d.draft(EA, EB, authorize_window=True)  # authorize NOT called
    assert w.can_send
    assert d.finish() == live.EXIT_REFUSED and not w.can_send and not w.inner.sends()


def test_no_human_approval_times_out_without_a_send_and_closes_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)
    assert d.finish() == live.EXIT_TIMEOUT and not w.can_send and w.inner.sends() == []


def test_a_model_or_service_decision_never_counts_as_human_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)

    def not_a_human() -> None:
        w.approve(EB, by=SERVICE)
        w.worker_send(EB)

    w.hooks = [not_a_human]
    assert d.finish() != 0 and w.inner.sends() == [] and not w.can_send


def test_content_changed_after_it_was_shown_is_not_sent_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)

    def edited_then_approved() -> None:
        w.proposals[EB]["body"] = (
            "Edited after it was shown."  # the stored proposal no longer matches what was displayed
        )
        w.approve(EB)
        w.worker_send(EB)

    w.hooks = [edited_then_approved]
    assert d.finish() != 0 and w.inner.sends() == []


def test_an_uncertain_send_stops_for_manual_reconciliation_and_is_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)
    w.inner.error = ProviderError("timeout")  # the provider stops answering during the send

    def approved() -> None:
        w.approve(EB)
        w.worker_send(EB)
        w.worker_send(EB)  # an executor retry: refused by the claim
        w.worker_send(EB)

    w.hooks = [approved]
    assert d.finish() == live.EXIT_UNCERTAIN
    assert len(w.inner.sends()) == 1 and w.guard.claim_path.exists() and not w.can_send
    evidence = json.loads(next(tmp_path.glob("s4-t13-live-*.json")).read_text(encoding="utf-8"))
    assert evidence["outcome"]["guard_outcome"] == "unknown"
    assert any(
        "UNCERTAIN" in c
        for c in Path(next(tmp_path.glob("s4-t13-live-*.md")))
        .read_text(encoding="utf-8")
        .splitlines()
    )


def test_a_duplicate_second_send_is_blocked_after_a_successful_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)
    w.hooks = [lambda: (w.approve(EB), w.worker_send(EB))]
    assert d.finish() == 0
    w.proposals[EB]["status"], w.proposals[EB]["approval_status"] = "approved", "approved"
    w.guard.tripped = None
    w.worker_send(EB)  # a second attempt for the very same message
    assert len(w.inner.sends()) == 1


def test_a_mid_run_failure_releases_the_window_and_the_next_cleanup_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    w.assign = lambda event_id: (_ for _ in ()).throw(RuntimeError("stack died"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        d.draft(EA, EB, authorize_window=True)
    assert w.can_send  # an unexpected crash leaves it to cleanup ...
    assert all(c.ok for c in d.cleanup()) and not w.can_send
    assert all(c.ok for c in d.cleanup())  # ... which is safe to repeat


def test_the_evidence_lists_the_guard_decisions_and_never_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, d, _, _ = build(tmp_path, monkeypatch)
    run_to_authorized(w, d)
    w.hooks = [lambda: (w.approve(EB), w.worker_send(EB))]
    d.finish()
    data = json.loads(next(tmp_path.glob("s4-t13-live-*.json")).read_text(encoding="utf-8"))
    assert (
        data["guard"]["drafts"] == 2
        and data["guard"]["sends"] == 1
        and data["guard"]["send_outcome"] == "accepted"
    )
    assert (
        data["preflight_state"]["b"]["proposal_id"] == f"prop-{EB}"
        and data["outcome"]["approved_content_hash"]
    )
    assert all("Authorization" not in json.dumps(r) for r in data["guard_http"])
