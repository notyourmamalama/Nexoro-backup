# ruff: noqa: E501, F401, F811, SLF001
"""S8-T07 end to end on a throwaway PostgreSQL (skipped unless NEXORO_IT_PG_BIN is set): a client goes from an
invitation to a first completed task with nobody running a script.

Real: the staff route, the invite client (over a stand-in Supabase transport), the migration functions, the worker built
with ``NEXORO_DISPATCH_SOURCE=database`` BEFORE the client exists, the owner's task and the runner. Stand-ins: Supabase,
the scripted model. The client's model allowance comes from ``NEXORO_MODEL_DEFAULT_ALLOWED`` (the platform default); nothing is
granted by hand."""

from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.admin.invites import SupabaseInviter
from app.admin.postgres import PostgresAdminTenantRepository
from app.api.admin.tenants import InviteTenantRequest, invite_tenant
from app.core.security.contracts import AdminPrincipal
from tests.pg_support import Cluster, Member, principal_of, rows, scalar
from tests.test_pg_admin_tenant import Staff
from tests.test_pg_integration import Stack, _scripted, _worker_env, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal


def test_a_client_goes_from_an_invitation_to_a_completed_task_with_no_script(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.execution.runtime import build_runtime
    from app.llm import config as llm_config
    from app.llm.contracts import ModelResponse, Usage
    from app.llm.fake import ScriptedProvider
    from app.tasks.models import TaskCreate
    from app.worker import Worker, readiness

    invited = uuid4()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"id": str(invited)}))
    inviter = SupabaseInviter(
        "https://p.supabase.co", SecretStr("k" * 20), None, httpx.Client(transport=transport)
    )
    cluster = stack.cluster
    repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
    staff = Staff(cluster)

    provider = ScriptedProvider(
        ModelResponse(
            text="Hello! Here is your first answer.",
            stop_reason="end_turn",
            usage=Usage(input_tokens=9, output_tokens=5),
            model="m-worker",
        )
    )
    _scripted(monkeypatch, provider)
    env = _worker_env(cluster, [], [], {})
    env.pop("NEXORO_DISPATCH_TARGETS")
    env["NEXORO_DISPATCH_SOURCE"] = "database"
    env["NEXORO_MODEL_DEFAULT_ALLOWED"] = (
        '["nano", "worker", "boss"]'  # the platform default: no per-client step
    )

    # the worker is up BEFORE the client exists and is never restarted
    runtime = build_runtime(env, cluster.app_engine(), worker="onboarding-worker")
    try:
        assert all(readiness(runtime.checks).values())

        # 1. staff type the owner's email: invitation, client, Lead Agent and worker enrolment
        done = invite_tenant(
            InviteTenantRequest(name="Acme", email="  New.Owner@Client.Example "),
            AdminPrincipal(user_id=staff.user),
            repo,
            inviter,
        )
        tenant, owner = done.tenant_id, done.owner_user_id
        assert done.name_saved
        assert owner == invited
        assert rows(cluster, "SELECT role FROM nexoro.memberships WHERE tenant_id = %s ORDER BY role", [tenant]) == [("member",), ("owner",)]  # fmt: skip

        # 2. the owner asks the Lead Agent
        who = Member(tenant, owner, "owner")
        lead = scalar(
            cluster, "SELECT id FROM nexoro.agents WHERE tenant_id = %s AND coordinator", [tenant]
        )
        task = stack.tasks.create(
            principal_of(who),
            TaskCreate(
                title="first question",
                agent_id=lead,
                steps=[
                    {
                        "title": "answer",
                        "input": {"model": {"model": "worker", "prompt": "Say hello"}},
                    }
                ],
            ),
        )

        # 3. the running worker discovers the client by itself and completes the task
        assert Worker(runtime.dispatcher, 0.1).run_once() is True
        assert (
            scalar(cluster, "SELECT status FROM nexoro.tasks WHERE id = %s", [task.id])
            == "completed"
        )
        assert len(provider.requests) == 1 and provider.requests[0].tenant_id == tenant
        assert scalar(cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'enroll_dispatch' AND admin_user_id = %s", [staff.user]) == 1  # fmt: skip
    finally:
        runtime.close()
