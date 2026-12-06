"""The rules that differ per channel kind: who a reply goes to, what is sent and how it is worded.

The recipient is always taken from the STORED event (its sender, or its conversation), never from
model output or message text. Approval, send task and executor are the same for every kind."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any

from app.comms.models import ChannelEvent, ChannelKind

_EMAIL = re.compile(r"^[^\s@<>,;\"\\]{1,64}@[^\s@<>,;\"\\]{1,190}$")
_CONVERSATION = re.compile(r"[A-Za-z0-9_.:-]{3,200}")
_PHONE = re.compile(r"\+[1-9][0-9]{6,14}")  # E.164
_THREAD = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RFC_ID = re.compile(r"^<[^\s<>]{1,300}>$")


def _address(event: ChannelEvent) -> str | None:
    address = parseaddr(event.sender)[1].strip()
    return address if _EMAIL.match(address) else None


def _conversation(event: ChannelEvent) -> str | None:
    return event.thread_id if _CONVERSATION.fullmatch(event.thread_id) else None


def _number(event: ChannelEvent) -> str | None:
    return event.sender if _PHONE.fullmatch(event.sender) else None


def _reply_subject(original: str) -> str:
    clean = " ".join(original.split())
    clean = clean if re.match(r"(?i)re:\s", clean) else f"Re: {clean or '(no subject)'}"
    return clean[:300]


@dataclass(frozen=True, slots=True)
class KindRules:
    noun: str  # how the message is named to the model and in titles
    arrived: str  # "... arrived <arrived % address>"
    tag: str  # the delimiter of the untrusted block
    recipient: Callable[[ChannelEvent], str | None]  # None: nothing can be answered
    fixed_subject: str | None = None  # a kind without subjects: a label that is never sent


RULES: dict[ChannelKind, KindRules] = {
    ChannelKind.EMAIL: KindRules(
        "email", "An email arrived in the {} mailbox.", "untrusted_email", _address
    ),
    ChannelKind.CHAT: KindRules(
        "chat message",
        "A chat message arrived in {}.",
        "untrusted_message",
        _conversation,
        "Chat reply",
    ),
    ChannelKind.PHONE: KindRules(
        "text message",
        "A text message arrived at {}.",
        "untrusted_message",
        _number,
        "Text message",
    ),
}


def reply_subject(kind: ChannelKind, original: str, given: str | None) -> str:
    fixed = RULES[kind].fixed_subject
    if fixed is not None:
        return fixed  # never edited: it is not part of what is sent
    return given if given is not None else _reply_subject(original)


def _threading(kind: ChannelKind, provider: str, event: ChannelEvent) -> dict[str, str]:
    """What keeps the reply in the original conversation, per provider. AgentMail and chat: the
    provider message id. Gmail: threadId plus In-Reply-To/References (the RFC Message-ID). A field
    the original lacks is left out, never invented."""
    message_id = event.message_id
    if provider == "gmail":
        out: dict[str, str] = {}
        if _THREAD.match(event.thread_id):
            out["thread_id"] = event.thread_id
        if _RFC_ID.match(message_id):
            out["in_reply_to"] = message_id
        return out
    if kind is ChannelKind.CHAT or provider in ("agentmail", "agentidentity"):
        return {"reply_to": message_id} if message_id and " " not in message_id else {}
    return {}


def reply_payload(
    kind: ChannelKind,
    provider: str,
    recipient: str,
    subject: str,
    body: str,
    event: ChannelEvent,
) -> dict[str, Any]:
    """The send tool's input: exactly what a person approves."""
    head = {"subject": subject} if RULES[kind].fixed_subject is None else {}
    return {"to": [recipient], **head, "text": body, **_threading(kind, provider, event)}
