# ruff: noqa: E501, S101, F401, F811
"""The edit-an-email route on the PRODUCTION app over a real PostgreSQL (skipped unless NEXORO_IT_PG_BIN is set).
`POST /replies/{id}/revise` returned 503 because the production factory never gave the app a platform identity. Here the
production app is built once without and once with `NEXORO_WEBHOOK_TARGETS`, and the revision is checked end to end:
a new immutable proposal with its own hash and approval, the old approval withdrawn, an approval bound to its own version,
rejection final, and nothing sent (no worker runs here; no provider is reachable)."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)
from tests.test_pg_replies import PROPOSAL, Rig
from tests.test_pg_usage_api import production_client

pytestmark = pytest.mark.pgreal

EDITED = "Hello Jane, an edited and reviewed message."


def granted(stack: Stack, r: Rig) -> Rig:
    """A real tenant's agent is granted its mailbox connection; the production service checks it when it proposes."""
    stack.connectors.add_grant(r.w.po, r.w.connection, r.w.agent)
    return r


def revise_path(tenant: Any, reply: Any) -> str:
    return f"/api/v1/client/tenants/{tenant}/replies/{reply}/revise"


def api(tenant: Any, tail: str) -> str:
    return f"/api/v1/client/tenants/{tenant}/replies{tail}"


def test_the_production_app_cannot_revise_without_a_platform_identity_and_can_with_one(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = granted(stack, Rig(stack))
    r.complete_inbound()
    p = r.proposal()
    owner, tenant = r.w.owner, r.w.owner.tenant
    # no NEXORO_WEBHOOK_TARGETS: the platform has no identity to create the send task with, and says so
    bare, token, _ = production_client(stack, monkeypatch)
    assert (
        bare.post(
            revise_path(tenant, p.id), headers=token(owner), json={"body": EDITED}
        ).status_code
        == 503
    )
    # with the service identity configured, as the worker has it, the same request works
    targets = f"{tenant}:{r.w.service.principal.user_id}"
    client, token, _ = production_client(stack, monkeypatch, {"NEXORO_WEBHOOK_TARGETS": targets})
    made = client.post(revise_path(tenant, p.id), headers=token(owner), json={"body": EDITED})
    assert made.status_code == 200, made.text
    new = made.json()
    assert new["blocked_reason"] is None, new["blocked_reason"]
    assert new["id"] != str(p.id) and new["body"] == EDITED and new["status"] == "pending"
    assert new["payload_digest"] != p.payload_digest and new["approval_id"] != str(p.approval_id)
    assert (
        new["recipient"] == p.recipient
        and new["subject"] == p.subject
        and new["origin_task_id"] == str(p.send_task_id)
    )
    # the original is preserved, superseded, and its approval is withdrawn
    old = client.get(api(tenant, f"/{p.id}/review"), headers=token(owner)).json()
    assert (
        old["state"] == "SUPERSEDED"
        and old["superseded_by"] == new["id"]
        and old["proposal"]["body"] == p.body
    )
    assert old["proposal"]["payload_digest"] == p.payload_digest
    assert stack.tasks.get_approval(r.w.po, p.approval_id).status.value == "rejected"
    assert stack.tasks.get_approval(r.w.po, UUID(new["approval_id"])).status.value == "pending"
    # asking again with the same text is the same revision, not a second one
    assert (
        client.post(revise_path(tenant, p.id), headers=token(owner), json={"body": EDITED}).json()[
            "id"
        ]
        == new["id"]
    )
    # the old approval can never approve the new content, and the old proposal can no longer be decided
    assert (
        client.post(
            api(tenant, f"/{new['id']}/approve"),
            headers=token(owner),
            json={"payload_digest": p.payload_digest},
        ).status_code
        == 409
    )
    assert (
        client.post(
            api(tenant, f"/{p.id}/approve"),
            headers=token(owner),
            json={"payload_digest": p.payload_digest},
        ).status_code
        == 409
    )
    # approval is bound to the revised hash, and decided by the owner (not the requester)
    ok = client.post(
        api(tenant, f"/{new['id']}/approve"),
        headers=token(owner),
        json={"payload_digest": new["payload_digest"]},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    approval = stack.tasks.get_approval(r.w.po, UUID(new["approval_id"]))
    assert (
        approval.payload_digest == new["payload_digest"] != p.payload_digest
        and approval.decided_by == owner.user
    )
    assert stack.read(
        owner, "SELECT count(*) FROM nexoro.tool_executions WHERE status = 'succeeded'", ()
    ) == [(0,)]  # nothing was sent


def test_revising_checks_the_payload_the_draft_and_the_roles_and_a_rejected_revision_is_final(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, other = granted(stack, Rig(stack)), granted(stack, Rig(stack))
    r.complete_inbound()
    p = r.proposal()
    owner, tenant = r.w.owner, r.w.owner.tenant
    targets = f"{tenant}:{r.w.service.principal.user_id},{other.w.owner.tenant}:{other.w.service.principal.user_id}"
    client, token, _ = production_client(stack, monkeypatch, {"NEXORO_WEBHOOK_TARGETS": targets})
    path = revise_path(tenant, p.id)
    assert (
        client.post(path, headers=token(owner), json={"body": ""}).status_code == 422
    )  # nothing to send
    assert (
        client.post(path, headers=token(owner), json={"nonsense": 1}).status_code == 422
    )  # unknown field
    assert (
        client.post(
            revise_path(tenant, uuid4()), headers=token(owner), json={"body": EDITED}
        ).status_code
        == 404
    )  # no such draft
    assert (
        client.post(
            path, headers=token(owner), json={"body": EDITED}.copy() | {"subject": "line\nbreak"}
        ).status_code
        == 409
    )
    assert (
        client.post(path, headers=token(r.dispatcher), json={"body": EDITED}).status_code == 403
    )  # a member cannot edit
    assert client.post(path, headers=token(other.w.owner), json={"body": EDITED}).status_code in (
        403,
        404,
    )  # another tenant's owner
    assert client.post(path, headers=None, json={"body": EDITED}).status_code == 401  # type: ignore[arg-type]
    assert stack.read(owner, "SELECT count(*) FROM nexoro.reply_proposals", ()) == [
        (1,)
    ]  # every refusal changed nothing
    made = client.post(path, headers=token(owner), json={"body": EDITED}).json()
    # rejecting the revision is final and sends nothing
    assert (
        client.post(
            api(tenant, f"/{made['id']}/reject"), headers=token(owner), json={"reason": "no"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            api(tenant, f"/{made['id']}/approve"),
            headers=token(owner),
            json={"payload_digest": made["payload_digest"]},
        ).status_code
        == 409
    )
    assert (
        client.post(
            revise_path(tenant, made["id"]), headers=token(owner), json={"body": "again"}
        ).status_code
        == 409
    )  # a rejection is final
    assert stack.tasks.get_approval(r.w.po, UUID(made["approval_id"])).status.value == "rejected"
    assert stack.read(
        owner, "SELECT count(*) FROM nexoro.tool_executions WHERE status = 'succeeded'", ()
    ) == [(0,)]
