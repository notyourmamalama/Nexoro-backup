"""The end of a grace period without a database (S8-T01): how often the worker looks, and who may
see it. The rules themselves are tested in ``test_pg_plans.py``."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from app.admin.grace import EVERY_SECONDS, on_visits
from app.core.security.contracts import TenantPrincipal
from tests.rbac_support import TENANT_A, TENANT_B, build_world
from tests.test_agents_postgres import principal

UNTIL = datetime(2027, 1, 8, tzinfo=UTC)


def test_each_client_is_checked_every_five_minutes_and_a_failure_stops_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now, seen = [0.0], list[UUID]()

    def end(who: TenantPrincipal) -> bool:
        seen.append(who.tenant.tenant_id)
        raise RuntimeError("secret detail")

    look = on_visits(end, clock=lambda: now[0])
    a, b = principal(tenant=TENANT_A), principal(tenant=TENANT_B)
    look(a)
    look(a)
    look(b)
    assert seen == [TENANT_A, TENANT_B]
    now[0] = EVERY_SECONDS
    look(a)
    assert seen == [TENANT_A, TENANT_B, TENANT_A] and "secret detail" not in caplog.text


class Kept:
    def state(self, who: TenantPrincipal) -> tuple[str, datetime | None] | None:
        return ("past_due", UNTIL) if who.tenant.tenant_id == TENANT_A else None


def test_only_an_owner_of_the_client_sees_when_the_access_ends() -> None:
    world = build_world()
    path = f"/api/v1/client/tenants/{TENANT_A}/subscription"
    nothing = {"state": None, "grace_until": None}
    assert world.get(path, world.tokens["owner_a"]).json() == nothing  # no database: no plan
    world.app.state.grace = Kept()
    assert world.get(path, world.tokens["owner_a"]).json() == {
        "state": "past_due",
        "grace_until": "2027-01-08T00:00:00Z",
    }
    for user in ("member_a", "viewer_a"):
        assert world.get(path, world.tokens[user]).status_code == 403
    assert world.get(path, world.tokens["outsider"]).status_code == 404
    assert world.client.get(path).status_code == 401
