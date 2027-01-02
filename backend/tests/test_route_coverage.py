"""Route-coverage test (AUTH-T2): every guarded route carries its guard; a new unguarded one fails.

The check walks FastAPI's own dependency tree of each route, so it sees guards however they are
attached (route level, router level, or nested inside another dependency).
"""

from collections.abc import Callable, Iterator

from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant

from app.api import deps
from app.core.config import Settings
from app.core.security.contracts import AuthenticatedUser, Permission, TenantPrincipal
from app.main import create_app
from tests.rbac_support import effective_routes

SANDBOX_PATHS = {
    "/api/v1/client/tenants/{tenant_id}/sandbox/executions",
}
TURN_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/conversations/{conversation_id}/turns",
        "/conversations/{conversation_id}/events",
        "/events",
    )
}
USAGE_PATHS = {
    "/api/v1/client/tenants/{tenant_id}/usage/records",
    "/api/v1/client/tenants/{tenant_id}/usage/summary",
}
HANDOVER_PATHS = {
    "/api/v1/client/tenants/{tenant_id}/tasks/{task_id}/handover",
}
AGENT_VERSION_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/agents/{agent_id}/versions",
        "/agents/{agent_id}/versions/current",
        "/agents/{agent_id}/versions/{version}",
        "/agents/{agent_id}/versions/{version}/publish",
    )
}
SKILL_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/skills",
        "/skills/{skill_id}",
        "/skills/{skill_id}/versions",
        "/skills/{skill_id}/versions/{version}",
        "/agents/{agent_id}/skills",
        "/agents/{agent_id}/skills/{skill_id}",
    )
}
MEMORY_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/memories",
        "/memories/{memory_id}",
        "/memories/{memory_id}/correct",
        "/memories/{memory_id}/archive",
        "/conversations",
        "/conversations/{conversation_id}",
        "/conversations/{conversation_id}/messages",
        "/conversations/{conversation_id}/summary",
        "/conversations/{conversation_id}/files",
        "/files/{file_id}",
        "/files/{file_id}/content",
        "/uploads",
        "/context",
    )
}
TASK_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/tasks",
        "/tasks/{task_id}",
        "/tasks/{task_id}/assign",
        "/tasks/{task_id}/cancel",
        "/tasks/{task_id}/delegate",
        "/tasks/{task_id}/steps",
        "/tasks/{task_id}/screen",
        "/tasks/{task_id}/pictures",
        "/tasks/{task_id}/pictures/{picture_id}",
        "/tasks/{task_id}/control",
        "/tasks/{task_id}/control/action",
        "/tasks/{task_id}/pause",
        "/tasks/{task_id}/resume",
        "/tasks/{task_id}/progress",
        "/tasks/{task_id}/result",
        "/tasks/{task_id}/events",
        "/tasks/{task_id}/context",
        "/approvals",
        "/approvals/{approval_id}",
        "/approvals/{approval_id}/screen",
        "/approvals/{approval_id}/approve",
        "/approvals/{approval_id}/reject",
        "/approvals/{approval_id}/revoke",
        "/tasks/{task_id}/trace",
        "/tasks/{task_id}/diagnostics",
        "/tasks/{task_id}/evaluate",
        "/monitoring/summary",
        "/evaluations",
        "/evaluations/{evaluation_id}",
        "/knowledge/sources",
        "/knowledge/sources/{source_id}",
        "/knowledge/texts",
        "/knowledge/texts/{source_id}",
        "/knowledge/sources/{source_id}/content",
        "/knowledge/sources/{source_id}/sections",
        "/knowledge/sources/{source_id}/extract",
        "/knowledge/proposals",
        "/knowledge/proposals/{proposal_id}",
        "/knowledge/proposals/{proposal_id}/approve",
        "/knowledge/proposals/{proposal_id}/reject",
        "/knowledge/search",
        "/knowledge/context",
    )
}
CONNECTOR_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/connectors",
        "/tools",
        "/tools/{tool_id}",
        "/agents/{agent_id}/tools",
        "/connections/oauth/start",
        "/connections/oauth/complete",
        "/connections",
        "/connections/{connection_id}",
        "/connections/{connection_id}/revoke",
        "/connections/{connection_id}/rotate",
        "/connections/{connection_id}/expire",
        "/connections/{connection_id}/events",
        "/connections/{connection_id}/grants",
        "/connections/{connection_id}/grants/{agent_id}",
        "/tool-executions",
    )
}
CHANNEL_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}{suffix}"
    for suffix in (
        "/connections/api-key",
        "/connections/{connection_id}/reconnect",
        "/channels",
        "/gmail/mailboxes",
        "/channels/adopt",
        "/gmail/connections/{connection_id}/watch",
        "/gmail/connections/{connection_id}/sync",
        "/gmail/connections/{connection_id}/resume",
        "/replies-uncertain",
        "/replies/{reply_id}/resolve",
        "/replies/{reply_id}/review",
        "/replies/{reply_id}/revise",
        "/drafts-unresolved",
        "/drafts/{event_id}/lookup",
        "/drafts/{event_id}/confirm",
        "/channels/{channel_id}/deactivate",
        "/channels/{channel_id}/assignments",
        "/channels/{channel_id}/assignments/{agent_id}",
        "/channels/{channel_id}/events",
        "/channels/{channel_id}/sync",
        "/agents/{agent_id}/identity",
        "/replies",
        "/replies/{reply_id}",
        "/replies/{reply_id}/approve",
        "/replies/{reply_id}/reject",
        "/inbound/summary",
        "/inbound/events",
        "/inbound/events/{event_id}/requeue",
    )
}
PHONE_PATHS = {
    f"/api/v1/client/tenants/{{tenant_id}}/phone{suffix}"
    for suffix in (
        "/numbers",
        "/numbers/{number_id}",
        "/numbers/{number_id}/verify",
        "/numbers/{number_id}/move",
        "/numbers/{number_id}/link",
        "/numbers/{number_id}/release-request",
        "/numbers/{number_id}/release",
        "/calls",
    )
}
# The ONLY unauthenticated route: a provider's webhook, authenticated by its SIGNATURE over the raw
# body (``app.comms.webhook``) and answering a bare 401 to everything else. A new public route is a
# decision: it must be listed here by exact path.
PUBLIC_WEBHOOK = "/api/v1/webhooks/mail/{tenant_id}/{connection_id}"
PUBLIC_GMAIL_PUSH = "/api/v1/webhooks/gmail/{tenant_id}/{connection_id}"
PUBLIC_CHANNEL_WEBHOOK = "/api/v1/webhooks/channels/{tenant_id}/{connection_id}"
ME_PATH = "/api/v1/me"
ADMIN_PREFIX = "/api/v1/admin"
CLIENT_PREFIX = "/api/v1/client"
API_PREFIX = "/api/v1"
CLIENT_PATH = "/api/v1/client/tenants/{tenant_id}/me"


def dependency_calls(dependant: Dependant) -> Iterator[Callable[..., object]]:
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from dependency_calls(sub)


def is_under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def coverage_violations(app: FastAPI) -> list[str]:
    """Human-readable problems; an empty list means every /api/v1 route is guarded as required."""
    problems: list[str] = []
    for route in effective_routes(app):
        path = route.path
        if not is_under(path, API_PREFIX):
            continue
        if not route.is_http or route.dependant is None:
            problems.append(f"{path}: only plain HTTP routes are allowed under {API_PREFIX}")
            continue
        calls = list(dependency_calls(route.dependant))
        if is_under(path, ADMIN_PREFIX):
            if deps.require_platform_admin not in calls:
                problems.append(f"{path}: admin route without require_platform_admin")
        elif is_under(path, CLIENT_PREFIX):
            if not any(isinstance(c, deps.TenantGuard) for c in calls):
                problems.append(f"{path}: client route without require(<permission>)")
            if "{tenant_id}" not in path:
                problems.append(f"{path}: client route without a tenant_id path parameter")
        elif path == ME_PATH:
            if deps.current_user not in calls:
                problems.append(f"{path}: route without current_user")
        elif path in (PUBLIC_WEBHOOK, PUBLIC_GMAIL_PUSH, PUBLIC_CHANNEL_WEBHOOK):
            continue  # signature-verified in the service (tested in test_channels_identity)
        else:
            problems.append(f"{path}: route under {API_PREFIX} outside admin, client and /me")
    return problems


def fresh_app() -> FastAPI:
    return create_app(Settings(_env_file=None, environment="test"))


def test_every_real_api_route_carries_its_guard() -> None:
    assert coverage_violations(fresh_app()) == []


def test_the_real_app_has_the_expected_routes_and_the_walk_sees_them() -> None:
    routes = [r for r in effective_routes(fresh_app()) if is_under(r.path, API_PREFIX)]
    agents = "/api/v1/client/tenants/{tenant_id}/agents"
    assert {r.path for r in routes} == {
        ME_PATH,
        CLIENT_PATH,
        "/api/v1/client/tenants/{tenant_id}/profile",
        "/api/v1/client/tenants/{tenant_id}/notices",
        "/api/v1/client/tenants/{tenant_id}/notices/choices",
        "/api/v1/client/tenants/{tenant_id}/notices/read",
        "/api/v1/client/tenants/{tenant_id}/people",
        "/api/v1/client/tenants/{tenant_id}/people/me",
        "/api/v1/client/tenants/{tenant_id}/members",
        "/api/v1/client/tenants/{tenant_id}/members/{user_id}",
        "/api/v1/client/tenants/{tenant_id}/members/{user_id}/resend",
        "/api/v1/admin/me",
        "/api/v1/admin/tenants",
        "/api/v1/admin/tenants/invite",
        "/api/v1/admin/tenants/{tenant_id}/dispatch",
        "/api/v1/admin/tenants/{tenant_id}/name",
        "/api/v1/admin/tenants/{tenant_id}/status",
        "/api/v1/admin/execution",
        "/api/v1/admin/execution/stop",
        "/api/v1/admin/tenants/{tenant_id}/agents",
        "/api/v1/admin/tenants/{tenant_id}/agents/{agent_id}/versions",
        "/api/v1/admin/tenants/{tenant_id}/connections",
        "/api/v1/admin/tenants/{tenant_id}/channels",
        "/api/v1/admin/tenants/{tenant_id}/entitlements",
        "/api/v1/admin/plans",
        "/api/v1/admin/plans/{code}",
        "/api/v1/admin/tenants/{tenant_id}/subscription",
        "/api/v1/admin/tenants/{tenant_id}/monitoring",
        "/api/v1/admin/tenants/{tenant_id}/tasks/{task_id}",
        "/api/v1/admin/tenants/{tenant_id}/channels/{channel_id}/agents/{agent_id}",
        "/api/v1/admin/tenants/{tenant_id}/connections/{connection_id}/grants/{agent_id}",
        "/api/v1/admin/tenants/{tenant_id}/agents/{agent_id}/skills",
        "/api/v1/admin/tenants/{tenant_id}/agents/{agent_id}/skills/{skill_id}",
        "/api/v1/admin/tenants/{tenant_id}/agents/{agent_id}/stop",
        agents,
        agents + "/{agent_id}",
        *AGENT_VERSION_PATHS,
        *HANDOVER_PATHS,
        *USAGE_PATHS,
        *SANDBOX_PATHS,
        *TURN_PATHS,
        *SKILL_PATHS,
        *MEMORY_PATHS,
        *TASK_PATHS,
        *CONNECTOR_PATHS,
        *CHANNEL_PATHS,
        *PHONE_PATHS,
        PUBLIC_WEBHOOK,
        PUBLIC_GMAIL_PUSH,
        PUBLIC_CHANNEL_WEBHOOK,
    }
    # Guard detection really finds the guards, so the green result above is meaningful.
    calls = {r.path: list(dependency_calls(r.dependant)) for r in routes if r.dependant}
    assert deps.require_platform_admin in calls["/api/v1/admin/me"]
    assert any(isinstance(c, deps.TenantGuard) for c in calls[CLIENT_PATH])
    assert deps.current_user in calls[ME_PATH]


def test_every_client_route_requires_a_real_permission() -> None:
    seen = 0
    for route in effective_routes(fresh_app()):
        if route.dependant is not None and is_under(route.path, CLIENT_PREFIX):
            guards = [
                c for c in dependency_calls(route.dependant) if isinstance(c, deps.TenantGuard)
            ]
            assert guards
            assert all(isinstance(g.permission, Permission) for g in guards)
            seen += 1
    assert seen >= 1


# ---------------------------------------------------- the check itself must catch mistakes


def app_with_extra_route(register: Callable[[APIRouter], None]) -> FastAPI:
    app = fresh_app()
    router = APIRouter()
    register(router)
    app.include_router(router)
    return app


def test_an_unguarded_admin_route_fails_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/admin/secret")
        def secret() -> dict[str, str]:
            return {"leak": "yes"}

    assert coverage_violations(app_with_extra_route(register)) == [
        "/api/v1/admin/secret: admin route without require_platform_admin"
    ]


def test_an_admin_route_with_only_a_login_check_fails_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/admin/half")
        def half(user: AuthenticatedUser = Depends(deps.current_user)) -> dict[str, str]:  # noqa: B008
            return {}

    assert coverage_violations(app_with_extra_route(register))


def test_an_unguarded_client_route_fails_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/client/tenants/{tenant_id}/open")
        def open_route(tenant_id: str) -> dict[str, str]:
            return {"tenant": tenant_id}

    assert coverage_violations(app_with_extra_route(register)) == [
        "/api/v1/client/tenants/{tenant_id}/open: client route without require(<permission>)"
    ]


def test_a_client_route_with_only_a_login_check_fails_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/client/tenants/{tenant_id}/half")
        def half(user: AuthenticatedUser = Depends(deps.current_user)) -> dict[str, str]:  # noqa: B008
            return {}

    assert coverage_violations(app_with_extra_route(register))


def test_a_guarded_client_route_passes_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/client/tenants/{tenant_id}/ok")
        def ok(
            principal: TenantPrincipal = Depends(deps.require(Permission.TENANT_READ)),  # noqa: B008
        ) -> dict[str, str]:
            return {}

    assert coverage_violations(app_with_extra_route(register)) == []


def test_an_unguarded_route_elsewhere_under_api_v1_fails_the_coverage_test() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/api/v1/reports")
        def reports() -> dict[str, str]:
            return {}

    assert coverage_violations(app_with_extra_route(register)) == [
        "/api/v1/reports: route under /api/v1 outside admin, client and /me"
    ]


def test_an_unguarded_me_route_fails_the_coverage_test() -> None:
    app = FastAPI()

    @app.get(ME_PATH)
    def me() -> dict[str, str]:
        return {}

    assert coverage_violations(app) == ["/api/v1/me: route without current_user"]


def test_a_websocket_under_api_v1_fails_the_coverage_test() -> None:
    app = FastAPI()

    @app.websocket("/api/v1/ws")
    async def ws() -> None:  # pragma: no cover - never run
        return None

    problems = coverage_violations(app)
    assert problems and "only plain HTTP routes" in problems[0]


def test_routes_outside_api_v1_are_not_checked() -> None:
    def register(router: APIRouter) -> None:
        @router.get("/elsewhere")
        def elsewhere() -> dict[str, str]:
            return {}

    assert coverage_violations(app_with_extra_route(register)) == []
