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
        else:
            problems.append(f"{path}: route under {API_PREFIX} outside admin, client and /me")
    return problems


def fresh_app() -> FastAPI:
    return create_app(Settings(_env_file=None, environment="test"))


def test_every_real_api_route_carries_its_guard() -> None:
    assert coverage_violations(fresh_app()) == []


def test_the_real_app_has_the_three_proving_routes_and_the_walk_sees_them() -> None:
    routes = [r for r in effective_routes(fresh_app()) if is_under(r.path, API_PREFIX)]
    assert {r.path for r in routes} == {ME_PATH, CLIENT_PATH, "/api/v1/admin/me"}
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
