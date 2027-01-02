# ruff: noqa: E501, F811
"""``tm1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): owners manage their own people."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.admin.member_sql import MAX_INVITES, MAX_PEOPLE, downgrade_statements, upgrade_statements
from app.admin.postgres import PostgresAdminTenantRepository
from app.core.security.contracts import PermissionDeniedError, TenantRole
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.directories import PostgresMembershipDirectory
from app.db.principal_context import ContextKey, PrincipalContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.members import PostgresMembers
from app.skills.errors import InvalidReferenceError
from tests.pg_support import KEY_ID, KEY_SECRET, Cluster, Member, principal_of, rows, scalar
from tests.test_pg_admin_tenant import Staff
from tests.test_pg_integration import (  # noqa: F401
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal
ROLE = "SELECT role || ':' || status FROM nexoro.memberships WHERE user_id = %s AND tenant_id = %s"


class Rig:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.members = PostgresMembers(stack.engine, stack.signer)

    def state(self, user: UUID, tenant: UUID) -> Any:
        return scalar(self.stack.cluster, ROLE, [user, tenant])

    def people(self, owner: Member) -> dict[str, str]:
        return {p["user_id"]: p["role"] for p in self.members.read(principal_of(owner))["people"]}


@pytest.fixture
def rig(stack: Stack) -> Rig:
    return Rig(stack)


def test_an_owner_adds_changes_removes_and_brings_back_a_person(rig: Rig) -> None:
    owner = rig.stack.member()
    me, colleague = principal_of(owner), uuid4()
    directory = PostgresMembershipDirectory(
        rig.stack.engine, PrincipalContextSigner(ContextKey(KEY_ID, KEY_SECRET))
    )

    def role() -> Any:  # what the very next request of that person is told
        found = directory.resolve(colleague, owner.tenant)
        return found and found.role.value

    assert rig.members.add(me, colleague, "member") == "ok"
    assert role() == "member"
    assert rig.members.add(me, colleague, "viewer") == "exists" and role() == "member"
    assert rig.members.change(me, colleague, "viewer") == "ok" and role() == "viewer"
    assert rig.members.change(me, colleague, "viewer") == "ok"  # the same again adds no history
    assert rig.members.change(me, colleague, "owner") == "ok" and role() == "owner"
    assert rig.people(owner) == {str(owner.user): "owner", str(colleague): "owner"}
    assert rig.members.change(me, colleague, None) == "ok" and role() is None
    assert rig.people(owner) == {str(owner.user): "owner"}
    assert rig.members.change(me, colleague, None) == "unknown"
    assert rig.members.add(me, colleague, "viewer") == "ok" and role() == "viewer"
    history = rig.members.read(me)["history"]
    assert [(h["action"], h["role"]) for h in history] == [
        ("added", "viewer"),
        ("removed", None),
        ("role_changed", "owner"),
        ("role_changed", "viewer"),
        ("added", "member"),
    ]
    assert {(h["user_id"], h["by"]) for h in history} == {(str(colleague), str(owner.user))}


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_nobody_but_an_owner_can_do_any_of_it_whatever_the_application_believes(
    rig: Rig, role: str
) -> None:
    owner = rig.stack.member()
    person = principal_of(rig.stack.member(owner.tenant, role))
    claimed = replace(person, tenant=replace(person.tenant, role=TenantRole.OWNER))
    for who in (person, claimed):
        for call in (
            lambda w: rig.members.read(w),
            lambda w: rig.members.record_invite(w, None),
            lambda w: rig.members.add(w, uuid4(), "member"),
            lambda w: rig.members.change(w, person.user_id, "owner"),
            lambda w: rig.members.change(w, owner.user, None),
        ):
            with pytest.raises(PermissionDeniedError):
                call(who)
    assert rig.people(owner) == {str(owner.user): "owner"}


def test_a_removed_owner_and_an_owner_elsewhere_have_no_say(rig: Rig) -> None:
    owner, second, stranger = rig.stack.member(), uuid4(), rig.stack.member()
    me = principal_of(owner)
    assert rig.members.add(me, second, "member") == rig.members.change(me, second, "owner") == "ok"
    other = principal_of(Member(owner.tenant, second, "owner"))
    assert rig.members.change(other, owner.user, None) == "ok"
    with pytest.raises(PermissionDeniedError):
        rig.members.read(me)
    with pytest.raises(PermissionDeniedError):  # signed for a workspace they are not in
        rig.members.read(principal_of(Member(owner.tenant, stranger.user, "owner")))
    assert rig.members.change(principal_of(stranger), second, None) == "unknown"
    assert rig.state(second, owner.tenant) == "owner:active"
    assert str(second) not in rig.people(stranger)


def test_the_last_owner_stays_also_when_two_remove_each_other_at_once(rig: Rig) -> None:
    for _ in range(5):
        owner, second = rig.stack.member(), uuid4()
        me = principal_of(owner)
        for role in (None, "member", "viewer"):
            assert rig.members.change(me, owner.user, role) == "last_owner"
        rig.members.add(me, second, "member")
        rig.members.change(me, second, "owner")
        other = principal_of(Member(owner.tenant, second, "owner"))

        def remove(pair: tuple[Any, UUID]) -> str:
            try:
                return rig.members.change(pair[0], pair[1], None)
            except PermissionDeniedError:
                return "refused"

        with ThreadPoolExecutor(2) as pool:
            done = sorted(pool.map(remove, [(me, second), (other, owner.user)]))
        assert done == ["ok", "refused"]
        left = "SELECT count(*) FROM nexoro.memberships WHERE tenant_id = %s AND role = 'owner' AND status = 'active'"
        assert scalar(rig.stack.cluster, left, [owner.tenant]) == 1


def test_a_switched_off_owner_does_not_count_as_an_owner(rig: Rig) -> None:
    owner = rig.stack.member()
    other = rig.stack.member(owner.tenant)
    with rig.stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.users SET is_active = false WHERE id = %s", [other.user])
    assert rig.members.change(principal_of(owner), owner.user, None) == "last_owner"


def test_service_accounts_are_never_listed_changed_or_taken_over(rig: Rig) -> None:
    owner = rig.stack.member()
    me = principal_of(owner)
    staff = Staff(rig.stack.cluster)
    PostgresAdminTenantRepository(rig.stack.engine, rig.stack.signer).enroll_dispatch(
        staff.user, owner.tenant
    )
    worker = scalar(
        rig.stack.cluster,
        "SELECT service_user_id FROM nexoro.dispatch_targets WHERE tenant_id = %s",
        [owner.tenant],
    )
    inbound = rig.stack.member(owner.tenant, "viewer").user
    for account, state in ((worker, "member:active"), (inbound, "viewer:active")):
        assert rig.members.change(me, account, None) == "unknown"
        assert rig.members.change(me, account, "owner") == "unknown"
        assert rig.members.record_invite(me, account) == "unknown"
        assert rig.members.add(me, account, "viewer") == "exists"
        assert rig.state(account, owner.tenant) == state
    assert rig.people(owner) == {str(owner.user): "owner"}


def test_staff_and_switched_off_accounts_cannot_be_added(rig: Rig) -> None:
    owner = rig.stack.member()
    for user in (
        Staff(rig.stack.cluster).user,
        Staff(rig.stack.cluster, admin=False, active=False).user,
    ):
        assert rig.members.add(principal_of(owner), user, "member") == "refused"
        assert rig.state(user, owner.tenant) is None


def test_a_person_can_be_in_two_workspaces_and_is_removed_from_one(rig: Rig) -> None:
    one, two = rig.stack.member(), rig.stack.member()
    assert rig.members.add(principal_of(one), two.user, "viewer") == "ok"
    assert rig.members.change(principal_of(one), two.user, None) == "ok"
    assert rig.state(two.user, two.tenant) == "owner:active"


@pytest.mark.parametrize("role", ["owner", "admin", "", None])
def test_nobody_is_added_as_an_owner(rig: Rig, role: Any) -> None:
    owner = rig.stack.member()
    with pytest.raises(InvalidReferenceError):
        rig.members.add(principal_of(owner), uuid4(), role)
    with pytest.raises(InvalidReferenceError):
        rig.members.change(principal_of(owner), owner.user, "admin")


def test_invitations_are_counted_per_workspace_and_day(rig: Rig) -> None:
    owner, other, person = rig.stack.member(), rig.stack.member(), uuid4()
    me = principal_of(owner)
    rig.members.add(me, person, "member")
    assert rig.members.record_invite(me, person) == "ok"  # sending again counts too
    for _ in range(MAX_INVITES - 1):
        assert rig.members.record_invite(me, None) == "ok"
    assert rig.members.record_invite(me, None) == "limit"
    assert rig.members.record_invite(me, person) == "limit"
    assert rig.members.record_invite(principal_of(other), None) == "ok"
    with rig.stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.member_events SET at = at - interval '25 hours' WHERE tenant_id = %s",
            [owner.tenant],
        )
    assert rig.members.record_invite(me, None) == "ok"
    assert None not in {h["user_id"] for h in rig.members.read(me)["history"]}


def test_a_workspace_has_room_for_a_fixed_number_of_people(rig: Rig) -> None:
    owner = rig.stack.member()
    me, first = principal_of(owner), uuid4()
    rig.stack.member(owner.tenant, "viewer")  # a service account takes no place
    for user in (first, *(uuid4() for _ in range(MAX_PEOPLE - 2))):
        assert rig.members.add(me, user, "viewer") == "ok"
    assert len(rig.people(owner)) == MAX_PEOPLE
    assert rig.members.add(me, uuid4(), "viewer") == "full"
    assert rig.members.record_invite(me, None) == "full"
    assert rig.members.change(me, first, None) == "ok"
    assert rig.members.add(me, uuid4(), "viewer") == "ok"


def test_the_application_has_no_right_of_its_own_on_people_or_history(rig: Rig) -> None:
    owner = rig.stack.member()
    rig.members.add(principal_of(owner), uuid4(), "viewer")
    for sql in (
        "SELECT * FROM nexoro.member_events",
        "DELETE FROM nexoro.member_events",
        "UPDATE nexoro.member_events SET action = 'added'",
        "SELECT * FROM nexoro.memberships",
        "UPDATE nexoro.memberships SET role = 'owner'",
    ):
        with pytest.raises(InfrastructureUnavailableError):
            run_in_tenant_transaction(
                rig.stack.engine,
                rig.stack.signer,
                principal_of(owner),
                lambda c, q=sql: c.exec_driver_sql(q).rowcount,
            )


def test_a_suspended_workspace_cannot_change_its_people(rig: Rig) -> None:
    owner = rig.stack.member()
    with rig.stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tenants SET status = 'suspended' WHERE id = %s", [owner.tenant])
    with pytest.raises(PermissionDeniedError):
        rig.members.add(principal_of(owner), uuid4(), "viewer")


def test_the_change_can_be_undone_only_while_no_history_is_stored(fresh_cluster: Cluster) -> None:
    fresh_cluster.migrate()
    fresh_cluster.add_signing_key()
    rights = (
        "SELECT grantee, table_name, column_name, privilege_type FROM information_schema.column_privileges "
        "WHERE table_schema = 'nexoro' AND table_name IN ('users', 'memberships') ORDER BY 1, 2, 3, 4"
    )

    def run(statements: list[Any]) -> None:
        with fresh_cluster.admin() as conn, conn.transaction():
            for statement in statements:
                conn.execute(statement.sql)

    full = rows(fresh_cluster, rights)
    run(downgrade_statements())
    assert len(rows(fresh_cluster, rights)) == len(full) - 7  # five to read, two to change
    run(upgrade_statements())
    assert rows(fresh_cluster, rights) == full
    rig = Rig(Stack(fresh_cluster))
    rig.members.add(principal_of(rig.stack.member()), uuid4(), "viewer")
    with pytest.raises(Exception, match="tm1 rollback refused"):
        run(downgrade_statements())
