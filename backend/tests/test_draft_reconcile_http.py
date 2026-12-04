# ruff: noqa: E501, S101, F811
"""S4-T11, offline: an owner finds an unresolved draft, runs the lookup and confirms the candidate through the real
HTTP routes. Real: routes, roles, task service, reconciler and decision rules, ledger (in memory; PostgreSQL:
``test_pg_draft_reconcile.py``). Double: Agent Identity's HTTP. Every test ends by asserting that nothing but
reads reached the provider after the setup: no create, edit, delete or send."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from app.comms.drafts import DraftState
from app.core.security.contracts import TenantRole
from app.tasks.models import TaskCancel
from tests.rbac_support import OTHER_USER_ID, TENANT_B
from tests.test_agentidentity import AID
from tests.test_channels_identity import Http
from tests.test_connectors import OWNER
from tests.test_draft_ledger import ready, script_mailbox


class Case:
    """One email whose draft attempt left a row in ``state`` (nothing known about the outcome), its task ended."""

    def __init__(self, state: str = "creating", end: bool = True) -> None:
        self.m = AID()
        connection, agent, box, task, event, _ = ready(self.m)
        self.agent, self.task, self.event, self.connection, self.box = (
            agent,
            task,
            event,
            connection,
            box,
        )
        row, proceed = self.m.drafts.begin(
            OWNER, event_id=event.id, channel_id=event.channel_id, task_id=task.id, agent_id=agent
        )
        assert proceed
        if state == "uncertain":
            assert self.m.drafts.dispatch(OWNER, event.id, row.id, task.id)
        if end:
            self.m.tasks.cancel(OWNER, task.id, TaskCancel())
        self.h = Http(self.m)
        self.h.w.app.state.draft_ledger = self.m.drafts
        script_mailbox(self.m, "draft_9")
        self.before = len(self.m.api.requests)

    def get(self, user: str = "owner_a", **kw: Any) -> Any:
        return self.h.send("GET", "/drafts-unresolved", user, **kw)

    def lookup(self, user: str = "owner_a", event: UUID | None = None, **kw: Any) -> Any:
        return self.h.send("POST", f"/drafts/{event or self.event.id}/lookup", user, **kw)

    def confirm(self, draft: str, user: str = "owner_a", body: Any = None) -> Any:
        return self.h.send(
            "POST",
            f"/drafts/{self.event.id}/confirm",
            user,
            body if body is not None else {"provider_draft_id": draft},
        )

    def row(self) -> Any:
        return self.m.drafts.get(OWNER, self.event.id)

    def provider_calls(self) -> list[str]:
        return [r.method for r in self.m.api.requests[self.before :]]


def only_reads(case: Case) -> None:
    assert set(case.provider_calls()) <= {"GET"}, case.provider_calls()


@pytest.mark.parametrize("state", ["creating", "uncertain"])
def test_the_owner_lists_looks_up_and_confirms_and_the_draft_is_recorded_once(state: str) -> None:
    c = Case(state)
    listed = c.get()
    assert listed.status_code == 200
    [item] = listed.json()
    assert (item["event_id"], item["task_id"], item["state"], item["connection_id"]) == (
        str(c.event.id),
        str(c.task.id),
        state,
        str(c.connection.id),
    )
    assert (item["sender"], item["subject"], item["thread_id"], item["mailbox"]) == (
        c.event.sender,
        c.event.subject,
        c.event.thread_id,
        c.box.address,
    )
    assert c.provider_calls() == []  # listing asks the provider nothing
    seen = c.lookup().json()
    assert (seen["outcome"], seen["provider_draft_id"]) == ("candidate", "draft_9")
    assert (
        c.row().state.value == state and len(c.provider_calls()) == 1
    )  # one read, nothing recorded
    done = c.confirm("draft_9").json()
    assert (done["outcome"], done["provider_draft_id"]) == ("recorded", "draft_9")
    row = c.row()
    assert (row.state, row.provider_draft_id, row.source, row.task_id) == (
        DraftState.CREATED,
        "draft_9",
        "reconciled",
        c.task.id,
    )
    assert c.get().json() == []
    calls = len(c.provider_calls())
    assert (
        c.confirm("draft_9").json()["outcome"] == "already_recorded"
        and len(c.provider_calls()) == calls
    )
    only_reads(c)


def test_a_wrong_draft_id_records_nothing_and_extra_fields_are_refused() -> None:
    c = Case()
    assert (
        c.confirm("draft_other").json()["outcome"] == "candidate"
    )  # the proven one is only shown again
    assert c.row().state is DraftState.CREATING and c.row().provider_draft_id is None
    assert c.confirm("", body={"provider_draft_id": ""}).status_code == 422
    assert (
        c.confirm("x", body={"provider_draft_id": "draft_9", "task_id": str(uuid4())}).status_code
        == 422
    )  # the task is never the caller's
    assert c.row().state is DraftState.CREATING
    only_reads(c)


@pytest.mark.parametrize(
    ("drafts", "outcome"), [((), "not_found"), (("draft_8", "draft_9"), "ambiguous")]
)
def test_not_found_and_ambiguous_change_nothing_and_the_row_stays_listed(
    drafts: tuple[str, ...], outcome: str
) -> None:
    c = Case("uncertain")
    script_mailbox(c.m, *drafts)
    assert c.lookup().json()["outcome"] == outcome
    assert c.confirm("draft_9").json()["outcome"] == outcome
    assert c.row().state is DraftState.UNCERTAIN and len(c.get().json()) == 1
    only_reads(c)


def test_an_attempt_that_may_still_run_is_neither_listed_nor_looked_up() -> None:
    c = Case(end=False)
    assert c.get().json() == []
    for answer in (c.lookup(), c.confirm("draft_9")):
        assert answer.json() == {
            "outcome": "refused",
            "provider_draft_id": None,
            "reason": "task_still_running",
        }
    assert c.provider_calls() == [] and c.row().state is DraftState.CREATING


def test_a_failed_row_and_an_unknown_event_are_not_resolvable() -> None:
    c = Case()
    c.m.drafts.finish(
        OWNER, c.event.id, c.task.id, state=DraftState.FAILED, error_code="provider_rejected"
    )
    assert c.get().json() == []
    assert c.lookup().json()["reason"] == "not_unresolved"
    assert c.lookup(event=uuid4()).status_code == 404
    assert c.provider_calls() == []


@pytest.mark.parametrize("user", ["member_a", "viewer_a"])
def test_only_an_owner_may_list_look_up_or_confirm(user: str) -> None:
    c = Case()
    assert [
        c.get(user).status_code,
        c.lookup(user).status_code,
        c.confirm("draft_9", user).status_code,
    ] == [403, 403, 403]
    assert c.get(None).status_code == 401  # type: ignore[arg-type]
    assert c.provider_calls() == [] and c.row().state is DraftState.CREATING


def test_another_tenants_owner_sees_nothing_and_cannot_resolve() -> None:
    c = Case()
    c.h.w.memberships.add(
        OTHER_USER_ID, TENANT_B, TenantRole.OWNER
    )  # a real owner, of the OTHER tenant
    assert c.get("outsider", tenant=TENANT_B).json() == []
    assert c.lookup("outsider", tenant=TENANT_B).status_code == 404
    other = c.h.send(
        "POST",
        f"/drafts/{c.event.id}/confirm",
        "outsider",
        {"provider_draft_id": "draft_9"},
        tenant=TENANT_B,
    )
    assert other.status_code == 404
    assert (
        c.get("outsider").status_code == 404
    )  # no membership in tenant A: it does not exist for them
    assert c.provider_calls() == [] and c.row().state is DraftState.CREATING
