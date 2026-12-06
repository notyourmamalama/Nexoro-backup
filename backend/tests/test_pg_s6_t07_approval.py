# ruff: noqa: E501, F401, F811, S106
"""The S6-T07 launcher's own approval query on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): only
one consumed approval of exactly the permitted email, decided in time by an owner of that workspace, counts."""

import json
from typing import Any
from uuid import UUID, uuid4

from tests.pg_support import principal_of
from tests.test_pg_connections import oauth_connection
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack
from tools.s6_t07_guard import SUBJECT, TEXT
from tools.s6_t07_live import APPROVED

TO = "throwaway@example.test"
INSERT = """INSERT INTO nexoro.approvals (id, tenant_id, task_id, agent_id, tool_id, tool_version, connection_id, payload,
 payload_digest, status, requested_by, decided_by, decided_at, consumed_at, expires_at, created_at)
VALUES (%s, %s, %s, %s, %s, 1, %s, %s::jsonb, repeat('a', 64), %s, %s, %s,
 CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END, CASE WHEN %s = 'consumed' THEN now() END,
 now() + make_interval(secs => %s), now() - interval '1 hour')"""


def test_only_a_consumed_in_time_owner_approval_of_exactly_this_email_counts(stack: Stack) -> None:
    owner = stack.member()
    requester = stack.member(owner.tenant, role="viewer")
    member = stack.member(owner.tenant, role="member")
    agent = stack.agent(owner)
    connection = oauth_connection(stack, principal_of(owner)).id

    def counted(status: str = "consumed", decider: UUID | None = owner.user, tool: str = "gmail.send_message", seconds: int = 600, **payload: Any) -> int:  # fmt: skip
        task = stack.task(owner, agent, scope=("gmail.send_message",))
        body = {"to": [TO], "subject": SUBJECT, "text": TEXT, **payload}
        with stack.cluster.admin() as conn:
            conn.execute("DELETE FROM nexoro.approvals WHERE tenant_id = %s", [owner.tenant])
            conn.execute(INSERT, [uuid4(), owner.tenant, task.id, agent, tool, connection, json.dumps(body), status, requester.user, decider, decider, status, seconds])  # fmt: skip
            return int(conn.execute(APPROVED, [owner.tenant, json.dumps([TO]), SUBJECT, TEXT]).fetchone()[0])  # fmt: skip

    assert counted() == 1
    assert counted(status="pending", decider=None) == 0
    assert counted(status="approved") == 0  # not yet used by the send itself
    assert counted(status="rejected") == 0
    assert counted(status="revoked") == 0
    assert counted(decider=member.user) == 0  # not an owner
    assert counted(seconds=-60) == 0  # used after it expired
    assert counted(tool="gmail.create_draft") == 0
    assert counted(to=["other@example.test"]) == 0
    assert counted(to=[TO, "other@example.test"]) == 0
    assert counted(subject="Something else") == 0
    assert counted(text=f"{TEXT} more") == 0
    assert counted(thread_id="t1") == 0
