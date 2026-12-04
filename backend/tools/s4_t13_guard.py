# ruff: noqa: E501
"""S4-T13 safety rails for the ONE controlled live run of a human-approved send, installed into the dev stack
process only when asked (``NEXORO_S4T13_GUARD=<log file>`` at ``tools/dev_stack.py`` start). Nothing in ``app/`` changes.

The boundary is FIXED in this file (channel, recipient, tenant, who may approve, how many drafts and sends); it is
not configurable from the environment. The guard wraps the Agent Identity HTTP transport and is FAIL CLOSED: a
request is forwarded only when it matches an allowed shape and every condition holds; anything else is refused with a
definite ``forbidden`` (no request left this process), is recorded, and TRIPS the guard, after which every later
request is refused, reads included. A guard fault (database, log) is a refusal, never an allowance.

Allowed, and nothing else:
* GET reads of the one mailbox list, the ``mail.received`` events and a thread read with ``mark_read=false``
  (at most ``MAX_GETS``);
* at most TWO ``POST .../mail/drafts`` to the one inbox for the one recipient, and none after a send is claimed;
* at most ONE ``POST .../mail/send``, only when ALL hold: both drafts exist; channel, recipient and tenant are the
  fixed ones; exactly one stored proposal matches the content being sent; its approval was decided by the authorized
  human owner (never the requester, never the service identity, never a model) for exactly that content, is approved or
  consumed (never pending, rejected, revoked or expired) and was used before it expired; the proposal has no provider
  message id yet; the live operation was explicitly authorized for exactly this proposal and digest
  (``authorize_send``); and no send was claimed before.

The single send is CLAIMED with an exclusive file create BEFORE the request leaves. The claim is durable (it survives
a timeout, a crash and a restart of the stack on the same log) and is never released: an uncertain outcome is reported
for manual reconciliation and the guard refuses every other send. The provider's idempotency header is recorded for
the evidence but is NOT relied on for deduplication. The log holds no keys, no tokens and no bodies."""

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from app.connectors.http import HttpResponse, HttpTransport, UrllibTransport
from app.connectors.provider import ProviderError
from tools import s4_t12_guard as t12
from tools.s4_t12_guard import Guard as BaseGuard
from tools.s4_t12_guard import TokenGuard

HOST = t12.HOST
TENANT = "0980e9ee-c80d-58a4-9e12-7d183223270c"
CHANNEL_ADDRESS = "research-agent@agent-identity.dev"
CHANNEL_ID = "01a222da-2ed8-78fb-85c5-5831e428cb7e"  # the provider identity id of that inbox
# The run of 2026-11-30 used the owner's own address (recorded in docs/evidence/s4-t13-*). It is replaced here by a
# reserved, undeliverable one: set the real authorized recipient again before any new, approved live run.
RECIPIENT = "authorized-recipient@example.com"
HUMAN_APPROVERS = frozenset({"5081cb7a-cc25-534b-b136-61e4d40a8c28"})  # the tenant's human owner
MAX_DRAFTS, MAX_SENDS, MAX_GETS = 2, 1, 20
MAX_MODEL_CALLS, MODEL_OUTPUT_CEILING = 6, 6_000  # two drafts: three turns each at most


def _base() -> (
    str
):  # read at call time: the fixed channel can only be changed by the offline integration test
    return f"/identities/{CHANNEL_ID}/mail"


def _get_ok(path: str) -> bool:
    return (
        re.fullmatch(
            rf"/events|{re.escape(_base())}/messages|{re.escape(_base())}/threads/[^/]+", path
        )
        is not None
    )


_BODY_KEYS = {"to", "subject", "text", "in_reply_to_message_id"}
_USABLE_APPROVAL = {"approved", "consumed"}


def content_hash(to: tuple[str, ...] | list[str], subject: str, text: str) -> str:
    """The identity of one exact message: what a person approves is what the provider is sent."""
    return hashlib.sha256(
        json.dumps([[a.strip().lower() for a in to], subject, text], ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Evidence:
    """The stored facts about ONE proposal and its approval, read from the platform's own records."""

    proposal_id: str
    tenant_id: str
    channel_address: str
    proposal_status: str
    message_id: str | None
    approval_status: str
    approved_by: str | None
    requested_by: str | None
    approver_role: str | None  # the approver's role in the tenant
    decided_at: datetime | None
    consumed_at: datetime | None
    expires_at: datetime | None
    payload_digest: str
    proposal_to: tuple[str, ...]
    proposal_subject: str
    proposal_text: str
    approved_to: tuple[str, ...]
    approved_subject: str
    approved_text: str


class EvidenceSource(Protocol):
    def find(self, content_hash: str) -> list[Evidence]:
        """Every stored proposal whose APPROVED content hashes to this value."""
        ...


class Guard13(BaseGuard):
    """The S4-T12 guard state (lock, trip, JSON-lines log, model counters) plus the send claim and the sequence."""

    def __init__(
        self,
        log: Path,
        source: EvidenceSource,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__(log)
        self.source, self.now = source, now
        self.drafts = self.sends = 0
        self.claim_path = log.with_name(log.name + ".send-claim")
        self.auth_path = log.with_name(log.name + ".send-authorized")


def authorize_send(log: Path, proposal_id: str, payload_digest: str) -> None:
    """The explicit human authorization of the ONE live send, bound to one proposal and its digest. Created
    exclusively (a second authorization for the same log raises ``FileExistsError``)."""
    path = log.with_name(log.name + ".send-authorized")
    body = json.dumps(
        {"proposal_id": proposal_id, "payload_digest": payload_digest, "recipient": RECIPIENT}
    )
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)


def _authorized(guard: Guard13, ev: Evidence) -> bool:
    try:
        data = json.loads(guard.auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("proposal_id") == ev.proposal_id
        and data.get("payload_digest") == ev.payload_digest
        and data.get("recipient") == RECIPIENT
    )


def _json(body: bytes | None) -> dict[str, Any] | None:
    try:
        data = json.loads(body or b"")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _message(body: bytes | None) -> tuple[list[str], str, str] | str:
    """(to, subject, text) of a request body, or the reason it is not an allowed message."""
    data = _json(body)
    if data is None or not set(data) <= _BODY_KEYS or not {"to", "subject", "text"} <= set(data):
        return "body_shape"
    to, subject, text = data["to"], data["subject"], data["text"]
    if not (isinstance(to, list) and isinstance(subject, str) and isinstance(text, str)):
        return "body_types"
    if [str(a).strip().lower() for a in to] != [RECIPIENT]:
        return "recipient_not_authorized"
    return [str(a) for a in to], subject, text


def _refuse_send(guard: Guard13, ev: Evidence, to: list[str], subject: str, text: str) -> str:
    now = guard.now()
    sent_hash = content_hash(to, subject, text)
    if guard.sends >= MAX_SENDS or guard.claim_path.exists():
        return "duplicate_send"
    if guard.drafts < MAX_DRAFTS:
        return "send_before_both_drafts"
    if ev.tenant_id != TENANT:
        return "tenant_mismatch"
    if ev.channel_address != CHANNEL_ADDRESS:
        return "channel_mismatch"
    if sent_hash != content_hash(ev.approved_to, ev.approved_subject, ev.approved_text):
        return "approved_content_differs"
    if sent_hash != content_hash(ev.proposal_to, ev.proposal_subject, ev.proposal_text):
        return "proposal_content_differs"
    if ev.proposal_status != "approved" or ev.message_id is not None:
        return "proposal_not_sendable"
    if ev.approval_status not in _USABLE_APPROVAL:
        return f"approval_{ev.approval_status}"
    if ev.approved_by is None or ev.decided_at is None or ev.expires_at is None:
        return "approval_incomplete"
    if (
        ev.approved_by not in HUMAN_APPROVERS
        or ev.approver_role != "owner"
        or ev.approved_by == ev.requested_by
    ):
        return "approver_not_the_authorized_human"
    if (ev.consumed_at or now) > ev.expires_at:
        return "approval_expired"
    if not _authorized(guard, ev):
        return "live_send_not_authorized"
    return ""


class GuardedTransport:
    def __init__(self, inner: HttpTransport, guard: Guard13) -> None:
        self._inner, self._guard = inner, guard

    def _decide(
        self, method: str, url: str, params: Mapping[str, Any] | None, form: Any, body: bytes | None
    ) -> tuple[str, str]:
        """(reason, kind): an empty reason is a permission. Runs with the guard lock held."""
        g = self._guard
        path = url[len(HOST) :] if url.startswith(HOST + "/") else None
        if g.tripped:
            return "refused_after_trip", ""
        if path is None or form is not None:
            return "host_or_form", ""
        if method == "GET" and _get_ok(path):
            if g.gets >= MAX_GETS:
                return "get_limit", ""
            if "/threads/" in path and str((params or {}).get("mark_read")) != "false":
                return "thread_read_would_mark_read", ""
            g.gets += 1
            return "", "read"
        if method == "POST" and path == f"{_base()}/drafts":
            if g.sends or g.claim_path.exists():
                return "draft_after_send", ""
            if g.drafts >= MAX_DRAFTS:
                return "third_draft", ""
            parsed = _message(body)
            if isinstance(parsed, str):
                return f"draft_{parsed}", ""
            g.drafts += 1
            return "", "draft"
        if method == "POST" and path == f"{_base()}/send":
            parsed = _message(body)
            if isinstance(parsed, str):
                return f"send_{parsed}", ""
            to, subject, text = parsed
            found = g.source.find(content_hash(to, subject, text))
            if len(found) != 1:
                return ("send_no_proposal" if not found else "send_ambiguous_proposal"), ""
            why = _refuse_send(g, found[0], to, subject, text)
            if why:
                return f"send_{why}", ""
            try:  # the durable, exclusive claim: only ONE caller in ANY process gets past this line
                fd = os.open(g.claim_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                return "send_duplicate_send", ""
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "proposal_id": found[0].proposal_id,
                            "payload_digest": found[0].payload_digest,
                        }
                    )
                )
            g.sends += 1
            return "", "send"
        return "method_or_path_not_allowed", ""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        form: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        g = self._guard
        path = url[len(HOST) :] if url.startswith(HOST + "/") else None
        try:
            with g.lock:
                why, kind = self._decide(method, url, params, form, body)
        except Exception:  # noqa: BLE001 - fail closed: a fault in the guard is a refusal
            why, kind = "guard_fault", ""
        if why:
            try:
                g.trip(f"{why}: {method} {path.split('/')[-1] if path else 'other-host'}")
            except Exception:  # noqa: BLE001, S110 - even an unwritable log refuses; nothing leaves
                g.tripped = g.tripped or why
            raise ProviderError("forbidden")  # a definite refusal: no request left this process
        try:  # fail closed: the evidence of an attempt is written BEFORE anything leaves
            g.record(
                kind="attempt",
                op=kind,
                method=method,
                path=re.sub(r"/identities/[^/]+", "/identities/{inbox}", path or ""),
            )
        except Exception:  # noqa: BLE001
            g.tripped = g.tripped or "log_unwritable"
            raise ProviderError("forbidden") from None
        started = time.monotonic()
        try:
            response = self._inner.request(
                method, url, headers=headers, params=params, form=form, body=body, timeout=timeout
            )
        except Exception as error:
            if kind == "send":  # the claim stays: the outcome is UNKNOWN and nothing may resend it
                try:
                    g.record(
                        kind="send_outcome",
                        outcome="unknown",
                        error=type(error).__name__,
                        path="/send",
                    )
                except Exception:  # noqa: BLE001, S110 - the claim file alone already blocks every later send
                    pass
            raise
        row: dict[str, Any] = {
            "kind": "http",
            "method": method,
            "path": re.sub(r"/identities/[^/]+", "/identities/{inbox}", path or ""),
            "status": response.status,
            "ms": int((time.monotonic() - started) * 1000),
            "op": kind,
        }
        if kind in ("draft", "send"):
            sent = _json(body) or {}
            row["sent"] = {
                "to": sent.get("to"),
                "subject": sent.get("subject"),
                "content_sha256": content_hash(
                    sent.get("to", []), str(sent.get("subject")), str(sent.get("text"))
                ),
                "stripped_sha256": content_hash(
                    sent.get("to", []), str(sent.get("subject")), str(sent.get("text")).strip()
                ),
                "text_len": len(str(sent.get("text", ""))),
                "keys": sorted(sent),
            }
            if kind == "send":
                row["idempotency_key_sent"] = bool((headers or {}).get("idempotency-key"))
                reply = _json(response.body) or {}
                row["provider_message_id"] = (
                    reply.get("id") if isinstance(reply.get("id"), str) else None
                )
        g.record(**row)
        return response


class DbEvidence:
    """Read-only evidence from the dev stack's own database (one short read-only connection per question)."""

    def __init__(self, port: int) -> None:
        self.port = port

    def find(self, content_hash_value: str) -> list[Evidence]:
        import psycopg

        sql = (
            "select p.id, p.tenant_id, p.inbox_address, p.status, p.message_id, p.recipient, p.subject, p.body, "
            "a.status, a.decided_by, a.requested_by, a.decided_at, a.consumed_at, a.expires_at, a.payload_digest, a.payload, "
            "(select m.role from nexoro.memberships m where m.tenant_id = a.tenant_id and m.user_id = a.decided_by) "
            "from nexoro.reply_proposals p join nexoro.approvals a on a.id = p.approval_id and a.tenant_id = p.tenant_id "
            "where p.tenant_id = %s and lower(p.recipient) = %s"
        )
        with psycopg.connect(
            host="127.0.0.1", user="postgres", dbname="nexoro_it", port=self.port, autocommit=True
        ) as conn:
            conn.execute("SET default_transaction_read_only = on")
            rows = conn.execute(sql, (TENANT, RECIPIENT)).fetchall()
        out: list[Evidence] = []
        for r in rows:
            pay = r[15] if isinstance(r[15], dict) else {}
            ev = Evidence(
                proposal_id=str(r[0]), tenant_id=str(r[1]), channel_address=str(r[2]), proposal_status=str(r[3]),
                message_id=r[4], approval_status=str(r[8]), approved_by=str(r[9]) if r[9] else None,
                requested_by=str(r[10]) if r[10] else None, approver_role=r[16], decided_at=r[11], consumed_at=r[12],
                expires_at=r[13], payload_digest=str(r[14]), proposal_to=(str(r[5]),), proposal_subject=str(r[6]),
                proposal_text=str(r[7]), approved_to=tuple(str(x) for x in pay.get("to", [])),
                approved_subject=str(pay.get("subject", "")), approved_text=str(pay.get("text", "")),
            )  # fmt: skip
            if (
                content_hash(ev.approved_to, ev.approved_subject, ev.approved_text)
                == content_hash_value
            ):
                out.append(ev)
        return out


def summarize(log: Path) -> dict[str, Any]:
    """What the guard recorded: the S4-T12 summary plus drafts, the send claim and the send outcome."""
    out = t12_summary(log)
    posts = out["posts"]
    sends = [r for r in posts if r.get("op") == "send"]
    unknown = log.exists() and any(
        '"send_outcome"' in x for x in log.read_text(encoding="utf-8").splitlines()
    )
    claimed = log.with_name(log.name + ".send-claim").exists()
    out["drafts"] = sum(1 for r in posts if r.get("op") == "draft")
    out["send_requests"] = len(sends)
    out["sends"] = 1 if claimed else 0  # send operations CLAIMED (the claim is never released)
    out["send_claimed"] = claimed
    out["send_authorized"] = log.with_name(log.name + ".send-authorized").exists()
    if not claimed:
        out["send_outcome"] = "none"
    elif (
        unknown or not sends
    ):  # claimed, but the provider's answer was never seen: a person must reconcile
        out["send_outcome"] = "unknown"
    else:
        out["send_outcome"] = (
            "accepted" if all(200 <= r["status"] < 300 for r in sends) else "refused_by_provider"
        )
    return out


def t12_summary(log: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"installed": False, "rail": None, "http": [], "models": [], "trips": []}
    for line in log.read_text(encoding="utf-8").splitlines() if log.exists() else []:
        row = json.loads(line)
        kind = row.get("kind")
        if kind == "installed":
            out["installed"] = True
            out["rail"] = row.get("rail")
        elif kind == "http":
            out["http"].append(row)
        elif kind == "model":
            out["models"].append(row)
        elif kind == "trip":
            out["trips"].append(row["why"])
    out["gets"] = sum(1 for r in out["http"] if r["method"] == "GET")
    out["posts"] = [r for r in out["http"] if r["method"] == "POST"]
    return out


_ORIGINAL: dict[str, Any] = {}


def install(log: Path, source: EvidenceSource | None = None, *, models: bool = True) -> Guard13:
    """Patch the construction points BEFORE the production composition builds its providers."""
    from app.connectors import agentidentity
    from app.llm import config

    guard = Guard13(
        log,
        source
        if source is not None
        else DbEvidence(int(os.environ.get("NEXORO_S4T13_DB_PORT", "64116"))),
    )
    _ORIGINAL["transport"] = agentidentity.UrllibTransport
    setattr(agentidentity, "UrllibTransport", lambda: GuardedTransport(UrllibTransport(), guard))  # noqa: B010
    if models:
        t12.MAX_CALLS, t12.OUTPUT_CEILING = MAX_MODEL_CALLS, MODEL_OUTPUT_CEILING
        _ORIGINAL["nvidia"] = config.SUPPORTED_PROVIDERS["nvidia"]
        real_nim = _ORIGINAL["nvidia"]
        config.SUPPORTED_PROVIDERS["nvidia"] = lambda key: TokenGuard(real_nim(key), guard)
    guard.record(
        kind="installed", rail="s4t13", max_drafts=MAX_DRAFTS, max_sends=MAX_SENDS, max_gets=MAX_GETS,
        max_calls=MAX_MODEL_CALLS, output_ceiling=MODEL_OUTPUT_CEILING, channel=CHANNEL_ADDRESS, recipient=RECIPIENT,
    )  # fmt: skip
    return guard


def uninstall() -> None:
    """Release the patched construction points (a test, or a cleanup after a failed start)."""
    from app.connectors import agentidentity
    from app.llm import config

    if "transport" in _ORIGINAL:
        setattr(agentidentity, "UrllibTransport", _ORIGINAL.pop("transport"))  # noqa: B010
    if "nvidia" in _ORIGINAL:
        config.SUPPORTED_PROVIDERS["nvidia"] = _ORIGINAL.pop("nvidia")
