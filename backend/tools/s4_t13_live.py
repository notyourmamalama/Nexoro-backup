# ruff: noqa: E501, S101
"""S4-T13: the controlled live verification of a HUMAN-APPROVED send, on the LOCAL dev stack (nothing hosted).

Stages (each re-reads its state from the platform's records; none is repeated blindly):

    preflight   read-only: environment, guard, channel, recipient, events, baseline. Nothing is changed.
    draft       needs --authorize-window. Opens the send window (``can_send`` true for the one channel and the one
                agent: a proposal only gets a send task and an approval while it is true, and nothing can send
                without a human approval AND the guard), assigns the two draft tasks one at a time (the human
                decision), waits for each proposal, checks its exact content, then WAITS for a person to REJECT draft A
                (zero provider sends) and stops with draft B shown in full.
    authorize   needs the proposal id and the first 12 characters of its digest, typed by the person. Writes the
                guard's one-send authorization for exactly that proposal and digest.
    finish      WAITS for a person to APPROVE draft B, then for the worker's single send, verifies everything, writes the
                evidence and ALWAYS closes the window (``can_send`` false). An uncertain outcome stops here for a
                person to reconcile; nothing is ever retried.
    cleanup     closes the window (``can_send`` false) and verifies it.

This driver NEVER approves, rejects, resolves or sends: it has no code path to the approve, reject, resolve or send
calls (the API calls it may make are a closed set), and the provider send is made only by the stack's own worker through
``tools/s4_t13_guard.py``. It uses fixed values (channel, recipient, tenant, approver) from the guard module. The provider
key is opened in memory only for the verification reads and is never printed or stored."""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # `app` and `tools` when run as a script

from tools import s4_t13_guard as guard  # noqa: E402
from tools.s4_t12_live import Check, write  # noqa: E402

SEND_TOOL = "agentidentity.send_message"
ALLOWED_API = (  # the closed set of calls this driver may ever make: no approve, reject, resolve or send
    ("PATCH", "/channels/{channel}/assignments/{agent}"),
    ("POST", "/tasks/{task}/assign"),
)
EXIT_REFUSED, EXIT_ABORT, EXIT_TIMEOUT, EXIT_UNCERTAIN = 2, 3, 4, 5


class Abort(Exception):  # noqa: N818 - a stop, not an error
    def __init__(self, why: str, code: int = EXIT_ABORT) -> None:
        super().__init__(why)
        self.why, self.code = why, code


class Store(Protocol):
    """Read-only facts from the platform's own records (``PgStore`` in a run, a fake in the offline tests)."""

    def channels(self) -> list[dict[str, Any]]: ...
    def assignments(self, channel_id: str) -> list[dict[str, Any]]: ...
    def event(self, event_id: str) -> dict[str, Any] | None: ...
    def draft_task(self, event_id: str) -> dict[str, Any] | None: ...
    def ledger_rows(self, event_id: str) -> int: ...
    def proposal(self, event_id: str) -> dict[str, Any] | None: ...
    def baseline(self) -> dict[str, int]:
        def one(table: str, extra: str = "") -> int:
            sql = f"select count(*) n from nexoro.{table} where tenant_id = %s{extra}"  # table names are constants here  # noqa: S608
            return int(self.q(sql, guard.TENANT)[0]["n"])

        return {
            "proposals": one("reply_proposals"),
            "approvals": one("approvals"),
            "sends": one("tool_executions", " and tool_id like '%%send_message'"),
        }

    def executions(self, task_id: str) -> list[dict[str, Any]]: ...
    def owner_role(self, user_id: str) -> str | None: ...
    def research_agent(self) -> str | None: ...
    def send_skill_assigned(self, agent_id: str) -> bool: ...


@dataclass
class Ports:
    store: Store
    api: Callable[
        [str, str, dict[str, Any] | None], tuple[int, Any]
    ]  # (method, tenant-relative path, body)
    log: Path
    env: Mapping[str, str]
    say: Callable[[str], None] = print
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    provider_reads: Callable[[str], dict[str, Any]] | None = (
        None  # (thread id) -> read-only evidence
    )
    wait_seconds: float = 900.0
    poll_seconds: float = 5.0
    calls: list[tuple[str, str]] = field(default_factory=list)


def _addr(sender: str) -> str:
    from email.utils import parseaddr

    return parseaddr(sender)[1].strip().lower()


class Driver:
    def __init__(self, p: Ports) -> None:
        self.p, self.s = p, p.store
        self.state_path = p.log.with_name(p.log.name + ".state.json")

    # -------------------------------------------------------------- helpers

    def _wait(self, what: str, until: Callable[[], Any]) -> Any:
        deadline = self.p.now().timestamp() + self.p.wait_seconds
        while True:
            got = until()
            if got:
                return got
            if self.p.now().timestamp() >= deadline:
                raise Abort(f"timed out waiting for {what}", EXIT_TIMEOUT)
            self.p.sleep(self.p.poll_seconds)

    def _state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict[str, Any]) -> None:
        self.state_path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")

    def _send_permission(self, allowed: bool) -> None:
        agent = self.s.research_agent()
        if agent is None:
            raise Abort("no Research Agent")
        self.p.calls.append(("PATCH", "/channels/{channel}/assignments/{agent}"))
        status, _ = self.p.api(
            "PATCH", f"/channels/{self._channel()['id']}/assignments/{agent}", {"can_send": allowed}
        )
        if status != 200:
            raise Abort(f"could not set can_send={allowed}: HTTP {status}")
        now = {
            str(a["agent_id"]): bool(a["can_send"])
            for a in self.s.assignments(str(self._channel()["id"]))
        }
        if now.get(agent) is not allowed:
            raise Abort(f"can_send is not {allowed} after the change")

    def _channel(self) -> dict[str, Any]:
        found = [c for c in self.s.channels() if c.get("provider") == "agentidentity"]
        if len(found) != 1:
            raise Abort("expected exactly one Agent Identity channel")
        return found[0]

    # -------------------------------------------------------------- phase 1

    def preflight(self, event_a: str, event_b: str) -> list[Check]:
        s, env = self.s, self.p.env
        summary = guard.summarize(self.p.log)
        chans = [c for c in s.channels() if c.get("provider") == "agentidentity"]
        chan = chans[0] if len(chans) == 1 else {}
        sends_can = (
            [bool(a["can_send"]) for a in s.assignments(str(chan.get("id", "")))]
            if chan
            else [True]
        )
        events = {k: s.event(e) for k, e in (("a", event_a), ("b", event_b))}
        base = s.baseline()
        agent = s.research_agent()
        checks = [
            Check("S4-T13 approval variable is set", env.get("NEXORO_S4T13_APPROVED") == "1"),
            Check(
                "the S4-T13 guard is installed on a fresh log",
                summary["installed"]
                and summary["rail"] == "s4t13"
                and not summary["trips"]
                and not summary[
                    "posts"
                ]  # reads (the mailbox sync) are expected; no draft or send yet
                and not summary["send_claimed"]
                and not summary["send_authorized"],
                f"rail={summary['rail']}",
            ),
            Check(
                "exactly one Agent Identity channel, the authorized inbox, active",
                bool(chan)
                and chan.get("address") == guard.CHANNEL_ADDRESS
                and chan.get("external_id") == guard.CHANNEL_ID
                and chan.get("status") == "active"
                and str(chan.get("tenant_id")) == guard.TENANT,
                str(chan.get("address")),
            ),
            Check(
                "can_send is disabled for every agent on the channel",
                bool(chan) and not any(sends_can),
            ),
            Check(
                "the two events are distinct, stored, routed, and from the authorized recipient only",
                event_a != event_b
                and all(
                    e is not None
                    and _addr(str(e["sender"])) == guard.RECIPIENT
                    and e["status"] == "routed"
                    and str(e["tenant_id"]) == guard.TENANT
                    for e in events.values()
                ),
            ),
            Check(
                "both draft tasks are pending and unassigned, with no ledger rows",
                all(
                    (t := s.draft_task(e)) is not None
                    and t["status"] == "pending"
                    and t["agent_id"] is None
                    and s.ledger_rows(e) == 0
                    for e in (event_a, event_b)
                ),
            ),
            Check(
                "no earlier test activity: no proposals, approvals or send executions",
                base == {"proposals": 0, "approvals": 0, "sends": 0},
                str(base),
            ),
            Check("the Research Agent exists", agent is not None),
            Check(
                "the Research Agent holds a skill that requires the send tool",
                agent is not None and s.send_skill_assigned(agent),
            ),
            Check(
                "the authorized human is an owner of the tenant",
                s.owner_role(next(iter(guard.HUMAN_APPROVERS))) == "owner",
            ),
        ]
        return checks

    # -------------------------------------------------------------- phases 2 and 3

    def _drafted(self, label: str, event_id: str) -> dict[str, Any]:
        task = self.s.draft_task(event_id)
        if task is None or task["status"] != "pending" or task["agent_id"] is not None:
            raise Abort(f"draft {label}: the task is not pending and unassigned")
        agent = self.s.research_agent()
        self.p.calls.append(("POST", "/tasks/{task}/assign"))
        status, _ = self.p.api("POST", f"/tasks/{task['id']}/assign", {"agent_id": agent})
        if status not in (200, 201):
            raise Abort(f"draft {label}: assign failed (HTTP {status})")
        prop = self._wait(f"draft {label}'s proposal", lambda: self.s.proposal(event_id))
        problems = []
        if prop["recipient"].lower() != guard.RECIPIENT:
            problems.append("recipient")
        if prop["inbox_address"] != guard.CHANNEL_ADDRESS or str(prop["tenant_id"]) != guard.TENANT:
            problems.append("inbox/tenant")
        if (
            prop["status"] != "pending"
            or prop["blocked_reason"]
            or not prop["approval_id"]
            or not prop["payload_digest"]
        ):
            problems.append(
                f"not reviewable (status={prop['status']}, blocked={prop['blocked_reason']})"
            )
        if not (prop["subject"] and prop["body"]) or prop["approval_status"] != "pending":
            problems.append("content/approval")
        if problems:
            raise Abort(f"draft {label}: {', '.join(problems)}")
        digest = guard.content_hash([prop["recipient"]], prop["subject"], prop["body"])
        logged = [
            r["sent"]["stripped_sha256"]
            for r in guard.summarize(self.p.log)["posts"]
            if r.get("op") == "draft"
        ]
        if digest not in logged:
            raise Abort(
                f"draft {label}: the stored proposal is not what the guard saw leave for the provider"
            )
        return {
            "event": event_id,
            "proposal_id": str(prop["id"]),
            "send_task_id": str(prop["send_task_id"]),
            "content_hash": digest,
            "payload_digest": prop["payload_digest"],
            "recipient": prop["recipient"],
            "subject": prop["subject"],
            "body": prop["body"],
            "expires_at": str(prop["expires_at"]),
        }

    def draft(self, event_a: str, event_b: str, *, authorize_window: bool) -> dict[str, Any]:
        failed = [c for c in self.preflight(event_a, event_b) if not c.ok]
        if failed or not authorize_window:
            raise Abort(
                "preflight failed or the window was not authorized: "
                + ", ".join(
                    f"{c.name} ({c.detail})"
                    for c in failed or [Check("--authorize-window missing", False)]
                ),
                EXIT_REFUSED,
            )
        state: dict[str, Any] = {"window_opened_at": str(self.p.now())}
        self._send_permission(True)
        try:
            return self._draft_stages(state, event_a, event_b)
        except Abort:
            self.cleanup()  # a stop never leaves the window open
            raise

    def _draft_stages(self, state: dict[str, Any], event_a: str, event_b: str) -> dict[str, Any]:
        self._save(state)
        a = state["a"] = self._drafted("A", event_a)
        self._save(state)
        self.p.say(
            f"Draft A is ready for REJECTION in the review screen: proposal {a['proposal_id']}. Reject it now."
        )
        self._wait(
            "a person to reject draft A",
            lambda: (self.s.proposal(event_a) or {}).get("status") == "rejected",
        )
        self._verify_rejection(state)
        b = state["b"] = self._drafted("B", event_b)
        self._save(state)
        self.p.say(
            "\nDRAFT B, for approval:\n  to: {recipient}\n  subject: {subject}\n  body:\n{body}\n  content hash: {content_hash}\n  digest: {payload_digest}\n  approval expires: {expires_at}".format(
                **b
            )
        )
        self.p.say(
            f"Next: `s4_t13_live.py authorize --proposal {b['proposal_id']} --digest12 {b['payload_digest'][:12]}`, then approve in the review screen."
        )
        return state

    def _never_reached_the_provider(self, task_id: str) -> bool:
        """A rejected draft's send task may be settled by the worker, which records a DENIED (refused before any
        credential was opened) execution: that is audit, not a send. Anything else would be a real attempt."""
        return all(e["status"] == "denied" for e in self.s.executions(task_id))

    def _verify_rejection(self, state: dict[str, Any]) -> None:
        prop = self.s.proposal(state["a"]["event"]) or {}
        who = str(prop.get("reviewer_id"))
        sends = guard.summarize(self.p.log)
        checks = [
            prop.get("status") == "rejected",
            who in guard.HUMAN_APPROVERS
            and self.s.owner_role(who) == "owner"
            and prop.get("decided_at") is not None,
            prop.get("approval_status") == "rejected",
            self._never_reached_the_provider(state["a"]["send_task_id"]),
            sends["send_requests"] == 0 and not sends["send_claimed"] and not sends["trips"],
            guard.content_hash(
                [prop.get("recipient", "")], prop.get("subject", ""), prop.get("body", "")
            )
            == state["a"]["content_hash"],
        ]
        if not all(checks):
            raise Abort(f"the rejection of draft A is not cleanly recorded: {checks}")
        state["a"]["rejected_by"] = who

    # -------------------------------------------------------------- authorization

    def authorize(self, proposal_id: str, digest12: str) -> dict[str, Any]:
        b = self._state().get("b")
        prop = self.s.proposal(b["event"]) if b else None
        if not (
            b
            and prop
            and str(prop["id"]) == proposal_id
            and str(prop["payload_digest"]).startswith(digest12)
            and len(digest12) == 12
        ):
            raise Abort("the proposal id and digest typed do not match draft B", EXIT_REFUSED)
        if prop["status"] != "pending" or prop["approval_status"] != "pending":
            raise Abort("draft B is no longer waiting for a decision", EXIT_REFUSED)
        if (
            guard.content_hash([prop["recipient"]], prop["subject"], prop["body"])
            != b["content_hash"]
        ):
            raise Abort("draft B changed since it was shown", EXIT_REFUSED)
        guard.authorize_send(self.p.log, str(prop["id"]), str(prop["payload_digest"]))
        self.p.say(
            "Send authorized for exactly this proposal and digest. Approve it now in the review screen."
        )
        return {"authorized": str(prop["id"])}

    # -------------------------------------------------------------- phases 4 and 5

    def finish(self) -> int:
        state = self._state()
        checks: list[Check] = []
        data: dict[str, Any] = {
            "title": "S4-T13 live run (human-approved send)",
            "summary": "Local dev stack, Agent Identity, one human-approved send to the authorized address. Provider acceptance is not delivery.",
        }
        code = 0
        try:
            code = self._finish(state, checks, data)
        except Abort as stop:
            checks.append(Check(f"STOPPED: {stop.why}", False))
            code = stop.code
        finally:
            try:
                self._send_permission(False)
                checks.append(Check("cleanup: can_send is false again", True))
            except Abort as cleanup_failed:
                checks.append(Check(f"cleanup FAILED: {cleanup_failed.why}", False))
                code = code or EXIT_ABORT
        data["guard"] = {
            k: v
            for k, v in guard.summarize(self.p.log).items()
            if k not in ("http", "posts", "models")
        }
        data["guard_http"] = guard.summarize(self.p.log)["http"]
        md, js = write("s4-t13-live", data, checks)
        self.p.say(f"evidence: {md.name} / {js.name}")
        return code or (0 if all(c.ok for c in checks) else EXIT_ABORT)

    def _finish(self, state: dict[str, Any], checks: list[Check], data: dict[str, Any]) -> int:
        a, b = state.get("a"), state.get("b")
        if not (a and b):
            raise Abort("no draft state: run `draft` first")
        g0 = guard.summarize(self.p.log)
        if not g0["send_authorized"]:
            raise Abort("the live send was never authorized", EXIT_REFUSED)
        data["preflight_state"] = {
            "a": {k: a[k] for k in ("proposal_id", "content_hash", "payload_digest")},
            "b": {k: b[k] for k in ("proposal_id", "content_hash", "payload_digest")},
        }
        prop = self._wait("a person to approve draft B", lambda: self._decided(b["event"]))
        approver = str(prop["approved_by"])
        checks += [
            Check(
                "approval belongs to the authorized human owner of this tenant, not the requester",
                approver in guard.HUMAN_APPROVERS
                and self.s.owner_role(approver) == "owner"
                and approver != str(prop["requested_by"])
                and str(prop["tenant_id"]) == guard.TENANT,
                approver,
            ),
            Check(
                "the approved snapshot is unchanged since it was shown",
                guard.content_hash([prop["recipient"]], prop["subject"], prop["body"])
                == b["content_hash"]
                and str(prop["payload_digest"]) == b["payload_digest"],
            ),
        ]
        final = self._wait("the single send to settle", lambda: self._settled(b["event"]))
        g = guard.summarize(self.p.log)
        executions = self.s.executions(b["send_task_id"])
        sent = final["status"] == "sent"
        unknown = g["send_outcome"] == "unknown" or final.get("error_code") == "outcome_unknown"
        data["outcome"] = {
            "proposal_status": final["status"],
            "error_code": final.get("error_code"),
            "provider_message_id": final.get("message_id"),
            "guard_outcome": g["send_outcome"],
            "approver": approver,
            "approved_content_hash": b["content_hash"],
        }
        checks += [
            Check(
                "draft A produced zero provider sends and no execution",
                self._never_reached_the_provider(a["send_task_id"]),
            ),
            Check(
                "exactly one send claimed and one send request left the guard",
                g["sends"] == 1
                and g["send_requests"] <= 1
                and not (g["send_requests"] == 0 and not unknown),
            ),
            Check(
                "exactly one executed send on B's send task (earlier gate pauses are DENIED audit rows, not sends)",
                len([e for e in executions if e["status"] != "denied"]) == 1
                and all(e["tool_id"] == SEND_TOOL for e in executions),
                str([e["status"] for e in executions]),
            ),
            Check("the guard tripped on nothing", not g["trips"], str(g["trips"])),
        ]
        if unknown or not sent:
            checks.append(
                Check(
                    "OUTCOME UNCERTAIN: nothing was retried; a person must reconcile it in the mailbox Sent folder and record it with the resolve action",
                    False,
                    f"{final['status']}/{final.get('error_code')}",
                )
            )
            return EXIT_UNCERTAIN
        provider = [r for r in g["posts"] if r.get("op") == "send"]
        checks += [
            Check(
                "the provider accepted the send (2xx) and returned a message id equal to the stored one",
                len(provider) == 1
                and 200 <= provider[0]["status"] < 300
                and provider[0].get("provider_message_id") == final["message_id"]
                and bool(final["message_id"]),
            ),
            Check(
                "the request left for the authorized recipient with the approved content hash",
                len(provider) == 1
                and provider[0]["sent"]["content_sha256"] == b["content_hash"]
                and provider[0]["sent"]["to"] == [guard.RECIPIENT],
            ),
        ]
        data["acceptance_is_not_delivery"] = (
            "The provider ACCEPTED the message (message id above). Delivery to the Gmail inbox is not verified by Nexoro: the owner must confirm it by opening the mailbox."
        )
        if self.p.provider_reads is not None:
            thread = (self.s.event(b["event"]) or {}).get("thread_id", "")
            data["provider_readback"] = reads = self.p.provider_reads(str(thread))
            outbound = [
                m
                for m in reads.get("messages", [])
                if m.get("direction") == "outbound" and m.get("status") != "draft"
            ]
            checks.append(
                Check(
                    "the provider shows exactly one non-draft outbound message in the thread",
                    len(outbound) == 1,
                    str(len(outbound)),
                )
            )
        return 0

    def _decided(self, event: str) -> dict[str, Any] | None:
        prop = self.s.proposal(event)
        if prop and prop["approval_status"] in ("approved", "consumed") and prop["approved_by"]:
            return prop
        if prop and prop["approval_status"] in ("rejected", "revoked", "expired"):
            raise Abort(
                f"draft B's approval is {prop['approval_status']}: the send will not happen",
                EXIT_ABORT,
            )
        return None

    def _settled(self, event: str) -> dict[str, Any] | None:
        prop = self.s.proposal(event)
        if prop and prop["status"] in ("sent", "failed"):
            return prop
        if guard.summarize(self.p.log)["send_outcome"] == "unknown":
            return prop  # claimed with no provider answer: uncertain, never waited out and never retried
        return None

    def cleanup(self) -> list[Check]:
        try:
            self._send_permission(False)
            return [Check("can_send is false", True)]
        except Abort as stop:
            return [Check(f"cleanup failed: {stop.why}", False)]


# ------------------------------------------------------------------ the real stores (read-only SQL, local API)


class PgStore:
    def __init__(self, port: int) -> None:
        import psycopg

        self.c = psycopg.connect(
            host="127.0.0.1", user="postgres", dbname="nexoro_it", port=port, autocommit=True
        )
        self.c.execute(
            "SET default_transaction_read_only = on"
        )  # this script never writes to the database

    def q(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        cur = self.c.execute(sql, a)
        names = [d.name for d in cur.description or []]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]

    def channels(self) -> list[dict[str, Any]]:
        return self.q(
            "select * from nexoro.channels where provider = 'agentidentity' and tenant_id = %s",
            guard.TENANT,
        )

    def assignments(self, channel_id: str) -> list[dict[str, Any]]:
        return self.q(
            "select agent_id, can_send from nexoro.channel_agents where channel_id = %s", channel_id
        )

    def event(self, event_id: str) -> dict[str, Any] | None:
        return next(
            iter(self.q("select * from nexoro.channel_events where id = %s", event_id)), None
        )

    def draft_task(self, event_id: str) -> dict[str, Any] | None:
        return next(
            iter(
                self.q(
                    "select id, status, agent_id from nexoro.tasks where idempotency_key = %s",
                    f"email-draft:{event_id}",
                )
            ),
            None,
        )

    def ledger_rows(self, event_id: str) -> int:
        return int(
            self.q("select count(*) n from nexoro.channel_drafts where event_id = %s", event_id)[0][
                "n"
            ]
        )

    def proposal(self, event_id: str) -> dict[str, Any] | None:
        sql = (
            "select p.*, a.status approval_status, a.decided_by approved_by, a.requested_by, a.consumed_at, a.expires_at, a.payload approval_payload "
            "from nexoro.reply_proposals p left join nexoro.approvals a on a.id = p.approval_id and a.tenant_id = p.tenant_id where p.event_id = %s order by p.created_at desc"
        )
        return next(iter(self.q(sql, event_id)), None)

    def baseline(self) -> dict[str, int]:
        def one(table: str, extra: str = "") -> int:
            sql = f"select count(*) n from nexoro.{table} where tenant_id = %s{extra}"  # noqa: S608 - constants, not input
            return int(self.q(sql, guard.TENANT)[0]["n"])

        return {
            "proposals": one("reply_proposals"),
            "approvals": one("approvals"),
            "sends": one("tool_executions", " and tool_id like '%%send_message'"),
        }

    def executions(self, task_id: str) -> list[dict[str, Any]]:
        return self.q(
            "select tool_id, status, error_code, created_at from nexoro.tool_executions where task_id = %s",
            task_id,
        )

    def owner_role(self, user_id: str) -> str | None:
        r = self.q(
            "select role from nexoro.memberships where tenant_id = %s and user_id = %s",
            guard.TENANT,
            user_id,
        )
        return r[0]["role"] if r else None

    def research_agent(self) -> str | None:
        r = self.q(
            "select id from nexoro.agents where name = 'Research Agent' and tenant_id = %s",
            guard.TENANT,
        )
        return str(r[0]["id"]) if len(r) == 1 else None

    def send_skill_assigned(self, agent_id: str) -> bool:
        r = self.q(
            "select 1 from nexoro.agent_skills a join nexoro.skill_versions v on v.skill_id = a.skill_id and v.version = a.version and v.tenant_id = a.tenant_id "
            "where a.tenant_id = %s and a.agent_id = %s and v.required_tools::text like %s",
            guard.TENANT, agent_id, f"%{SEND_TOOL}%",
        )  # fmt: skip
        return bool(r)


def real_ports(args: argparse.Namespace) -> Ports:
    import httpx

    api, auth = "http://127.0.0.1:8000", "http://127.0.0.1:8001"
    http = httpx.Client(timeout=60)
    token = http.post(f"{auth}/token", json={}).json()[
        "access_token"
    ]  # the dev owner (a person's session)
    base = f"{api}/api/v1/client/tenants/{guard.TENANT}"

    def call(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        r = http.request(
            method, base + path, headers={"Authorization": f"Bearer {token}"}, json=body
        )
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    return Ports(store=PgStore(args.port), api=call, log=Path(args.guard_log), env=os.environ)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("preflight", "draft", "authorize", "finish", "cleanup"))
    p.add_argument("--port", type=int, default=64116)
    p.add_argument(
        "--guard-log", required=True, help="the NEXORO_S4T13_GUARD file the stack was started with"
    )
    p.add_argument("--event-a", default="", help="the stored event whose draft will be REJECTED")
    p.add_argument("--event-b", default="", help="the stored event whose draft will be APPROVED")
    p.add_argument(
        "--authorize-window",
        action="store_true",
        help="open the send window (can_send true) for this run",
    )
    p.add_argument("--proposal", default="", help="authorize: draft B's proposal id")
    p.add_argument(
        "--digest12", default="", help="authorize: the first 12 characters of draft B's digest"
    )
    args = p.parse_args()
    ports = real_ports(args)
    d = Driver(ports)
    try:
        if args.mode == "preflight":
            checks = d.preflight(args.event_a, args.event_b)
            for c in checks:
                print("PASS" if c.ok else "FAIL", c.name, c.detail)
            return 0 if all(c.ok for c in checks) else 1
        if args.mode == "draft":
            d.draft(args.event_a, args.event_b, authorize_window=args.authorize_window)
            return 0
        if args.mode == "authorize":
            d.authorize(args.proposal, args.digest12)
            return 0
        if args.mode == "finish":
            return d.finish()
        for c in d.cleanup():
            print("PASS" if c.ok else "FAIL", c.name)
        return 0
    except Abort as stop:
        print("STOPPED:", stop.why)
        return stop.code


if __name__ == "__main__":
    raise SystemExit(main())
