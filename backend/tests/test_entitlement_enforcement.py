"""Worker-side enforcement of the plan (S8-T03), offline parts: the mailbox tool guard."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.comms import service
from app.comms.service import ChannelService
from app.connectors.executor import DEFINITELY_NOT_SENT, ResourceDenied
from app.entitlements import MAILBOXES_OFF, EntitlementError


def _refuse() -> None:
    raise EntitlementError(MAILBOXES_OFF)


def test_a_mailbox_tool_is_denied_with_the_fixed_code_when_the_plan_has_no_mailboxes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_usable", lambda agent: True)
    svc = ChannelService.__new__(ChannelService)
    svc._agents = SimpleNamespace(get=lambda principal, agent_id: None)  # type: ignore[assignment]
    svc._repo = SimpleNamespace(require_mailboxes=lambda principal: _refuse())  # type: ignore[assignment]
    with pytest.raises(ResourceDenied) as denied:
        svc.guard(None, uuid4(), None, None, {})  # type: ignore[arg-type]
    assert denied.value.code == MAILBOXES_OFF
    assert MAILBOXES_OFF in DEFINITELY_NOT_SENT  # the guard runs before any provider call
