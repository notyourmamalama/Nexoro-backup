"""``POST /api/v1/admin/tenants``: only staff; a strict body; the repository gets what was asked."""

from uuid import UUID, uuid4

import pytest

from app.api.admin.tenants import get_admin_integrations
from app.db.tenant_context import SubscriptionChange
from app.skills.errors import ConflictError
from tests.rbac_support import ADMIN_ID, World, build_world

URL = "/api/v1/admin/tenants"


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, UUID, str, int | None]] = []
        self.tenant, self.fail, self.fail_enrol = uuid4(), None, False
        self.enrolled: list[tuple[UUID, UUID]] = []

    def create_tenant(self, staff: UUID, owner: UUID, status: str, limit: int | None) -> UUID:
        if self.fail:
            raise self.fail
        self.calls.append((staff, owner, status, limit))
        return self.tenant

    def set_name(self, staff: UUID, tenant: UUID, name: str) -> None:
        pass

    def enroll_dispatch(self, staff: UUID, tenant: UUID) -> UUID:
        if self.fail_enrol:
            raise RuntimeError("no")
        self.enrolled.append((staff, tenant))
        return uuid4()


@pytest.fixture
def world() -> World:
    return build_world()


def post(world: World, token: str | None, body: object) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return world.client.post(URL, json=body, headers=headers).status_code


def test_only_staff_may_create_and_nothing_is_called_for_anyone_else(world: World) -> None:
    repo = Recorder()
    world.app.state.admin_tenants = repo
    body = {"name": "Acme", "owner_user_id": str(uuid4())}
    assert post(world, None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert post(world, world.tokens[user], body) == 403
    assert repo.calls == []


def test_staff_gets_the_new_id_and_the_repository_gets_the_caller_and_the_details(
    world: World,
) -> None:
    repo, owner = Recorder(), uuid4()
    world.app.state.admin_tenants = repo
    response = world.client.post(
        URL,
        json={
            "name": "Acme",
            "owner_user_id": str(owner),
            "status": "suspended",
            "token_limit": 5000,
        },
        headers={"Authorization": f"Bearer {world.tokens['admin']}"},
    )
    assert response.status_code == 201 and response.json() == {
        "tenant_id": str(repo.tenant),
        "name_saved": True,
    }
    assert repo.calls == [(ADMIN_ID, owner, "suspended", 5000)]
    assert post(world, world.tokens["admin"], {"name": "Acme", "owner_user_id": str(owner)}) == 201
    assert repo.calls[-1] == (ADMIN_ID, owner, "active", None)  # the defaults


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "Acme", "owner_user_id": "not-a-uuid"},
        {"name": "Acme", "owner_user_id": str(uuid4()), "status": "deleted"},
        {"name": "Acme", "owner_user_id": str(uuid4()), "token_limit": 0},
        {"name": "Acme", "owner_user_id": str(uuid4()), "token_limit": 10**13},
        {
            "name": "Acme",
            "owner_user_id": str(uuid4()),
            "is_platform_admin": True,
        },  # unknown fields are refused
    ],
)
def test_a_bad_body_is_refused_before_the_repository(world: World, body: object) -> None:
    repo = Recorder()
    world.app.state.admin_tenants = repo
    assert post(world, world.tokens["admin"], body) == 422 and repo.calls == []


def test_a_clash_is_409_and_no_repository_is_503(world: World) -> None:
    body = {"name": "Acme", "owner_user_id": str(uuid4())}
    assert post(world, world.tokens["admin"], body) == 503  # nothing installed
    repo = Recorder()
    repo.fail = ConflictError()
    world.app.state.admin_tenants = repo
    assert post(world, world.tokens["admin"], body) == 409


class StatusRecorder(Recorder):
    def set_status(self, staff: UUID, tenant: UUID, status: str, reason: str) -> None:
        self.calls.append((staff, tenant, status, reason))  # type: ignore[arg-type]


def test_only_staff_may_suspend_and_a_reason_is_required(world: World) -> None:
    repo, tenant = StatusRecorder(), uuid4()
    world.app.state.admin_tenants = repo
    url, body = f"{URL}/{tenant}/status", {"status": "suspended", "reason": "abuse report"}

    def code(token: str | None, payload: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.post(url, json=payload, headers=headers).status_code

    assert code(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert code(world.tokens[user], body) == 403
    assert repo.calls == []
    for bad in (
        {"status": "suspended"},
        {"status": "suspended", "reason": ""},
        {"status": "deleted", "reason": "x"},
        {**body, "extra": 1},
    ):
        assert code(world.tokens["admin"], bad) == 422
    assert repo.calls == []
    assert code(world.tokens["admin"], body) == 204
    assert repo.calls == [(ADMIN_ID, tenant, "suspended", "abuse report")]


class StopRecorder(Recorder):
    def set_agent_stop(
        self, staff: UUID, tenant: UUID, agent: UUID, stopped: bool, reason: str
    ) -> None:
        self.calls.append((staff, tenant, agent, stopped, reason))  # type: ignore[arg-type]


def test_only_staff_may_stop_one_agent_and_a_reason_is_required(world: World) -> None:
    repo, tenant, agent = StopRecorder(), uuid4(), uuid4()
    world.app.state.admin_tenants = repo
    url, body = f"{URL}/{tenant}/agents/{agent}/stop", {"stopped": True, "reason": "bad output"}

    def code(token: str | None, payload: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.post(url, json=payload, headers=headers).status_code

    assert code(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert code(world.tokens[user], body) == 403
    assert repo.calls == []
    for bad in (
        {"stopped": True},
        {"stopped": True, "reason": ""},
        {"reason": "x"},
        {"stopped": "maybe", "reason": "x"},
        {**body, "extra": 1},
    ):
        assert code(world.tokens["admin"], bad) == 422
    assert repo.calls == []
    assert code(world.tokens["admin"], body) == 204
    assert repo.calls == [(ADMIN_ID, tenant, agent, True, "bad output")]


class GlobalRecorder(Recorder):
    def set_execution_stop(self, staff: UUID, stopped: bool, reason: str) -> None:
        self.calls.append((staff, stopped, reason))  # type: ignore[arg-type]


def test_only_staff_may_stop_all_execution_and_a_reason_is_required(world: World) -> None:
    repo = GlobalRecorder()
    world.app.state.admin_tenants = repo
    url, body = "/api/v1/admin/execution/stop", {"stopped": True, "reason": "provider incident"}

    def code(token: str | None, payload: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.post(url, json=payload, headers=headers).status_code

    assert code(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert code(world.tokens[user], body) == 403
    assert repo.calls == []
    for bad in (
        {"stopped": True},
        {"stopped": True, "reason": ""},
        {"reason": "x"},
        {**body, "extra": 1},
    ):
        assert code(world.tokens["admin"], bad) == 422
    assert repo.calls == []
    assert code(world.tokens["admin"], body) == 204
    assert repo.calls == [(ADMIN_ID, True, "provider incident")]


def test_only_staff_may_read_whether_execution_is_stopped(world: World) -> None:
    class State(Recorder):
        def execution_stopped(self, staff: UUID) -> bool:
            self.calls.append((staff,))  # type: ignore[arg-type]
            return True

    repo = State()
    world.app.state.admin_tenants = repo
    url = "/api/v1/admin/execution"
    assert world.client.get(url).status_code == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert (
            world.client.get(
                url, headers={"Authorization": f"Bearer {world.tokens[user]}"}
            ).status_code
            == 403
        )
    assert repo.calls == []
    ok = world.client.get(url, headers={"Authorization": f"Bearer {world.tokens['admin']}"})
    assert ok.status_code == 200 and ok.json() == {"stopped": True}


class SpecialistRecorder(Recorder):
    def add_specialist(
        self,
        staff: UUID,
        tenant: UUID,
        name: str,
        description: str,
        instructions: str,
        tier: str,
        role: str,
    ) -> UUID:
        self.calls.append((staff, tenant, name, description, instructions, tier, role))  # type: ignore[arg-type]
        return self.tenant


def test_only_staff_may_add_a_specialist_and_the_body_is_strict(world: World) -> None:
    repo, tenant = SpecialistRecorder(), uuid4()
    world.app.state.admin_tenants = repo
    url, body = f"{URL}/{tenant}/agents", {"name": "Researcher", "instructions": "Look things up."}

    def code(token: str | None, payload: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.post(url, json=payload, headers=headers).status_code

    assert code(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert code(world.tokens[user], body) == 403
    assert repo.calls == []
    for bad in (
        {},
        {"name": "x"},
        {"name": "", "instructions": "y"},
        {**body, "tier": "huge"},
        {**body, "coordinator": True},  # a specialist is never a Lead
        {**body, "parent_agent_id": str(uuid4())},  # the database picks the Lead
    ):
        assert code(world.tokens["admin"], bad) == 422
    assert repo.calls == []
    ok = world.client.post(
        url, json=body, headers={"Authorization": f"Bearer {world.tokens['admin']}"}
    )
    assert ok.status_code == 201 and ok.json() == {"agent_id": str(repo.tenant)}
    assert repo.calls == [(ADMIN_ID, tenant, "Researcher", "", "Look things up.", "worker", "")]


class ConfigureRecorder(Recorder):
    def configure_agent(
        self,
        staff: UUID,
        tenant: UUID,
        agent: UUID,
        instructions: str,
        tier: str,
        mode: str,
        limit: int | None,
    ) -> int:
        self.calls.append((staff, tenant, agent, instructions, tier, mode, limit))  # type: ignore[arg-type]
        return 7


def test_only_staff_may_publish_a_version_and_the_limit_choice_is_exact(world: World) -> None:
    repo, tenant, agent = ConfigureRecorder(), uuid4(), uuid4()
    world.app.state.admin_tenants = repo
    url, body = (
        f"{URL}/{tenant}/agents/{agent}/versions",
        {"instructions": "Be precise.", "tier": "boss"},
    )

    def code(token: str | None, payload: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.post(url, json=payload, headers=headers).status_code

    assert code(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert code(world.tokens[user], body) == 403
    assert repo.calls == []
    for bad in (
        {},
        {"instructions": "x"},
        {**body, "tier": "huge"},
        {**body, "token_limit": 0},
        {**body, "token_limit": 10**13},
        {**body, "token_limit": 5, "clear_token_limit": True},
        {**body, "enabled": False},  # nothing else is editable here
    ):
        assert code(world.tokens["admin"], bad) == 422
    assert repo.calls == []
    headers = {"Authorization": f"Bearer {world.tokens['admin']}"}
    ok = world.client.post(url, json=body, headers=headers)
    assert ok.status_code == 201 and ok.json() == {"version": 7}
    world.client.post(url, json={**body, "token_limit": 900}, headers=headers)
    world.client.post(url, json={**body, "clear_token_limit": True}, headers=headers)
    assert [c[5:] for c in repo.calls] == [("keep", None), ("set", 900), ("clear", None)]  # type: ignore[index]
    assert repo.calls[0][:5] == (ADMIN_ID, tenant, agent, "Be precise.", "boss")  # type: ignore[comparison-overlap]


class SkillRecorder(Recorder):
    def assign_skill(
        self, staff: UUID, tenant: UUID, agent: UUID, skill: UUID, version: int
    ) -> list[str]:
        self.calls.append((staff, tenant, agent, skill, version))  # type: ignore[arg-type]
        return ["web.search"]

    def unassign_skill(self, staff: UUID, tenant: UUID, agent: UUID, skill: UUID) -> None:
        self.calls.append((staff, tenant, agent, skill))  # type: ignore[arg-type]


def test_only_staff_may_assign_and_remove_a_skill(world: World) -> None:
    repo, tenant, agent, skill = SkillRecorder(), uuid4(), uuid4(), uuid4()
    world.app.state.admin_tenants = repo
    url, body = f"{URL}/{tenant}/agents/{agent}/skills", {"skill_id": str(skill), "version": 2}
    gone = f"{url}/{skill}"

    def headers(token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    assert world.client.post(url, json=body).status_code == 401
    assert world.client.delete(gone).status_code == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert (
            world.client.post(url, json=body, headers=headers(world.tokens[user])).status_code
            == 403
        )
        assert world.client.delete(gone, headers=headers(world.tokens[user])).status_code == 403
    assert repo.calls == []
    admin = headers(world.tokens["admin"])
    for bad in (
        {},
        {"skill_id": str(skill)},
        {**body, "version": 0},
        {**body, "extra": 1},
        {"skill_id": "x", "version": 1},
    ):
        assert world.client.post(url, json=bad, headers=admin).status_code == 422
    assert repo.calls == []
    ok = world.client.post(url, json=body, headers=admin)
    assert ok.status_code == 201 and ok.json() == {"tools": ["web.search"]}
    assert world.client.delete(gone, headers=admin).status_code == 204
    assert repo.calls == [(ADMIN_ID, tenant, agent, skill, 2), (ADMIN_ID, tenant, agent, skill)]


class IntegrationsRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def connect(self, *args: object) -> UUID:
        self.calls.append(("connect", *args))
        return CONNECTION

    def provision_channel(self, *args: object) -> tuple[UUID, str]:
        self.calls.append(("channel", *args))
        return CONNECTION, "desk@agentmail.to"


CONNECTION = uuid4()


def test_only_staff_may_connect_and_provision_and_the_key_is_never_echoed(world: World) -> None:
    rec, tenant = IntegrationsRecorder(), uuid4()
    world.app.dependency_overrides[get_admin_integrations] = lambda: rec
    connect_url, channel_url = f"{URL}/{tenant}/connections", f"{URL}/{tenant}/channels"
    secret = "am_live_SECRET-KEY-0001"
    body = {"connector_id": "agentmail", "label": "Desk", "api_key": secret}
    channel = {"connection_id": str(CONNECTION), "username": "desk", "display_name": "Desk"}

    def headers(token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    assert world.client.post(connect_url, json=body).status_code == 401
    assert world.client.post(channel_url, json=channel).status_code == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert (
            world.client.post(
                connect_url, json=body, headers=headers(world.tokens[user])
            ).status_code
            == 403
        )
        assert (
            world.client.post(
                channel_url, json=channel, headers=headers(world.tokens[user])
            ).status_code
            == 403
        )
    assert rec.calls == []
    admin = headers(world.tokens["admin"])
    for bad in (
        {},
        {**body, "api_key": "short"},
        {**body, "connector_id": "Bad Id"},
        {**body, "extra": 1},
        {**body, "webhook_base_url": "http://x.test"},
    ):
        assert world.client.post(connect_url, json=bad, headers=admin).status_code == 422
    for bad in ({}, {**channel, "username": "Bad Name"}, {**channel, "extra": 1}):
        assert world.client.post(channel_url, json=bad, headers=admin).status_code == 422
    assert rec.calls == []
    made = world.client.post(connect_url, json=body, headers=admin)
    assert made.status_code == 201 and made.json() == {"connection_id": str(CONNECTION)}
    assert secret not in made.text
    done = world.client.post(channel_url, json={**channel, "can_send": False}, headers=admin)
    assert done.status_code == 201 and done.json() == {
        "channel_id": str(CONNECTION),
        "address": "desk@agentmail.to",
    }
    assert rec.calls[0] == ("connect", ADMIN_ID, tenant, "agentmail", "Desk", secret, None, None)
    assert rec.calls[1] == ("channel", ADMIN_ID, tenant, CONNECTION, "desk", "Desk", None, False)


class PermissionRecorder(Recorder):
    def change_permission(self, staff: UUID, change: object) -> None:
        self.calls.append((staff, change))  # type: ignore[arg-type]


def test_only_staff_change_who_uses_a_mailbox_or_connection_and_the_change_is_what_was_asked(
    world: World,
) -> None:
    repo, tenant, target, agent = PermissionRecorder(), uuid4(), uuid4(), uuid4()
    world.app.state.admin_tenants = repo
    channel = f"{URL}/{tenant}/channels/{target}/agents/{agent}"
    grant = f"{URL}/{tenant}/connections/{target}/grants/{agent}"

    def send(method: str, url: str, token: str | None, body: object = None) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.request(method, url, json=body, headers=headers).status_code

    for method, url in (("PUT", channel), ("DELETE", channel), ("PUT", grant), ("DELETE", grant)):
        assert send(method, url, None, {}) == 401
        for user in ("owner_a", "member_a", "viewer_a", "outsider"):
            assert send(method, url, world.tokens[user], {}) == 403
    assert repo.calls == []
    admin = world.tokens["admin"]
    assert send("PUT", channel, admin, {"can_send": "maybe"}) == 422
    assert send("PUT", channel, admin, {"can_send": True, "extra": 1}) == 422
    assert send("PUT", channel, admin, {"can_send": True}) == 204
    assert send("PUT", channel, admin, {}) == 204  # sending is off unless asked for
    assert send("DELETE", channel, admin) == 204
    assert send("PUT", grant, admin) == 204
    assert send("DELETE", grant, admin) == 204
    seen = [(c.action, c.target_id, c.agent_id, c.can_send) for _, c in repo.calls]  # type: ignore[attr-defined]
    assert seen == [
        ("set_channel_access", target, agent, True),
        ("set_channel_access", target, agent, False),
        ("remove_channel_access", target, agent, None),
        ("grant_connection", target, agent, None),
        ("ungrant_connection", target, agent, None),
    ]
    assert {u for u, _ in repo.calls} == {ADMIN_ID}  # type: ignore[misc]


class EntitlementRecorder(Recorder):
    def set_entitlements(self, staff: UUID, change: object) -> None:
        self.calls.append((staff, change))  # type: ignore[arg-type]


def test_only_staff_set_entitlements_and_the_body_is_strict(world: World) -> None:
    repo, tenant = EntitlementRecorder(), uuid4()
    world.app.state.admin_tenants = repo
    url = f"{URL}/{tenant}/entitlements"

    def put(token: str | None, body: object) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.put(url, json=body, headers=headers).status_code

    body = {"mailboxes_enabled": False, "max_agents": 3}
    assert put(None, body) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert put(world.tokens[user], body) == 403
    assert repo.calls == []
    admin = world.tokens["admin"]
    for bad in ({}, {"max_agents": 1}, {"mailboxes_enabled": "x"}, {**body, "max_agents": -1}, {**body, "max_agents": 1_000_001}, {**body, "extra": 1}):  # fmt: skip  # noqa: E501
        assert put(admin, bad) == 422
    assert put(admin, body) == 204
    assert put(admin, {"mailboxes_enabled": True}) == 204  # no limit
    seen = [(c.mailboxes_enabled, c.max_agents) for _, c in repo.calls]  # type: ignore[attr-defined]
    assert seen == [(False, 3), (True, None)]


class MonitorRecorder(Recorder):
    def monitor_tenant(self, staff: UUID, tenant: UUID, window: int) -> dict[str, object]:
        self.calls.append((staff, ("tenant", tenant, window)))  # type: ignore[arg-type]
        return {
            "agents": [],
            "queue": {"failed": 1},
            "errors": {},
            "recent": [],
            "usage": [],
            "secret": "x",
        }  # noqa: E501

    def monitor_task(self, staff: UUID, tenant: UUID, task: UUID) -> dict[str, object]:
        self.calls.append((staff, ("task", tenant, task)))  # type: ignore[arg-type]
        row = {"id": str(task), "agent_id": str(uuid4()), "status": "failed", "error_code": "x", "attempts": 1, "max_attempts": 2, "origin": "api", "depth": 0, "parent_task_id": None, "created_at": "2026-01-01T00:00:00Z", "started_at": None, "completed_at": None, "title": "leak"}  # fmt: skip  # noqa: E501
        return {"task": row, "steps": [], "events": []}


def test_only_staff_read_monitoring_and_only_metadata_is_returned(world: World) -> None:
    repo, tenant, task = MonitorRecorder(), uuid4(), uuid4()
    world.app.state.admin_tenants = repo
    views = (f"{URL}/{tenant}/monitoring", f"{URL}/{tenant}/tasks/{task}")

    def get(url: str, token: str | None) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return world.client.get(url, headers=headers).status_code

    for url in views:
        assert get(url, None) == 401
        for user in ("owner_a", "member_a", "viewer_a", "outsider"):
            assert get(url, world.tokens[user]) == 403
    assert repo.calls == []
    admin = world.tokens["admin"]
    for bad in ("0", "101", "x"):
        assert get(f"{views[0]}?window={bad}", admin) == 422
    headers = {"Authorization": f"Bearer {admin}"}
    overview = world.client.get(views[0], headers=headers)
    assert overview.status_code == 200 and "secret" not in overview.json()
    trace = world.client.get(views[1], headers=headers)
    assert trace.status_code == 200 and "title" not in trace.json()["task"]
    assert get(f"{URL}/{tenant}/tasks/not-a-uuid", admin) == 422
    assert [c for _, c in repo.calls] == [("tenant", tenant, 50), ("task", tenant, task)]  # type: ignore[misc]


def test_a_new_client_is_listed_for_the_worker_and_a_failed_listing_says_how_to_retry(
    world: World,
) -> None:
    repo = Recorder()
    world.app.state.admin_tenants = repo
    assert (
        post(world, world.tokens["admin"], {"name": "Acme", "owner_user_id": str(uuid4())}) == 201
    )
    assert repo.enrolled == [(ADMIN_ID, repo.tenant)]
    repo.fail_enrol = True
    response = world.client.post(
        URL,
        json={"name": "Acme", "owner_user_id": str(uuid4())},
        headers={"Authorization": f"Bearer {world.tokens['admin']}"},
    )
    assert (
        response.status_code == 502 and f"{URL}/{repo.tenant}/dispatch" in response.json()["detail"]
    )


def test_only_staff_may_retry_the_listing(world: World) -> None:
    repo, tenant = Recorder(), uuid4()
    world.app.state.admin_tenants = repo
    url = f"{URL}/{tenant}/dispatch"
    assert world.client.post(url).status_code == 401
    for user in ("owner_a", "member_a", "outsider"):
        assert (
            world.client.post(
                url, headers={"Authorization": f"Bearer {world.tokens[user]}"}
            ).status_code
            == 403
        )
    assert repo.enrolled == []
    assert (
        world.client.post(
            url, headers={"Authorization": f"Bearer {world.tokens['admin']}"}
        ).status_code
        == 204
    )
    assert repo.enrolled == [(ADMIN_ID, tenant)]


SUBSCRIPTION = {
    "plan": "duo",
    "state": "active",
    "suspended_workspace": False,
}


class Plans(Recorder):
    def read_subscription(self, staff: UUID, tenant: UUID) -> dict[str, object]:
        self.calls.append((staff, tenant, "read", None))
        return {"workspace": "active", "subscription": SUBSCRIPTION, "limits": None}

    def list_plans(self, staff: UUID) -> list[dict[str, object]]:
        self.calls.append((staff, staff, "list", None))
        return [{"code": "duo", "name": "Duo", "mailboxes_enabled": True, "max_agents": 2}]


class Contracts(Recorder):
    def set_subscription(self, staff: UUID, change: SubscriptionChange) -> None:
        self.calls.append((staff, change.tenant_id, change.plan_code, change.state))


def test_only_staff_read_plans_and_a_clients_subscription(world: World) -> None:
    repo, tenant = Plans(), uuid4()
    world.app.state.admin_tenants = repo
    paths = ("/api/v1/admin/plans", f"{URL}/{tenant}/subscription")
    for path in paths:
        assert world.client.get(path).status_code == 401
        for user in ("owner_a", "member_a", "viewer_a", "outsider"):
            assert world.get(path, world.tokens[user]).status_code == 403
    assert repo.calls == []
    plans = world.get(paths[0], world.tokens["admin"]).json()
    assert (plans[0]["code"], plans[0]["max_agents"], plans[0]["max_desktops"]) == ("duo", 2, None)
    found = world.get(paths[1], world.tokens["admin"]).json()
    assert found["subscription"]["state"] == "active" and found["limits"] is None
    assert repo.calls == [(ADMIN_ID, ADMIN_ID, "list", None), (ADMIN_ID, tenant, "read", None)]


def test_a_contract_is_active_or_ended_and_nothing_else_can_be_set(world: World) -> None:
    repo, tenant = Contracts(), uuid4()
    world.app.state.admin_tenants = repo
    headers = {"Authorization": f"Bearer {world.tokens['admin']}"}

    def put(body: dict[str, object]) -> int:
        url = f"{URL}/{tenant}/subscription"
        return world.client.put(url, headers=headers, json=body).status_code

    for state in ("past_due", "trialing", "nonsense"):
        assert put({"plan": "duo", "state": state}) == 422
    assert put({"plan": "duo", "state": "active", "grace_days": 7}) == 422
    assert repo.calls == []
    assert [put({"plan": "duo", "state": s}) for s in ("active", "canceled")] == [204, 204]
    assert repo.calls == [(ADMIN_ID, tenant, "duo", s) for s in ("active", "canceled")]
