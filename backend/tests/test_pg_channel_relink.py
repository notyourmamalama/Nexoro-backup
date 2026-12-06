# ruff: noqa: E501, F401, F811, S608
"""``rl1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_auth.relink_mailbox`` is the
only way a mailbox changes connection, and the DATABASE decides. Statements are raw SQL as the real application role."""

import base64
import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy.exc import DBAPIError

from app.comms.models import ChannelKind, NewChannel, NewChannelEvent
from app.comms.postgres import PostgresChannelRepository
from app.connectors.crypto import SealedSecret
from app.connectors.models import AuthType
from app.connectors.repository import NewConnection
from app.db.migrate import BASE, HEAD, rollback_statements
from app.db.tenant_context import MailboxMove, TenantContextSigner
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from tests.pg_support import principal_of, rows, scalar, wait_until
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack

pytestmark = pytest.mark.pgreal

REFUSED, DENIED = "23001", "42501"
CALL = "SELECT nexoro_auth.relink_mailbox(%s, %s, %s)"
REVOKE = (
    "UPDATE nexoro.connections SET status = 'revoked', revoked_at = pg_catalog.now() WHERE id = %s"
)
GRANT = "INSERT INTO nexoro.channel_agents (channel_id, agent_id, tenant_id, can_send, granted_by) VALUES (%s, %s, %s, true, %s)"
EVENTS = "SELECT tenant_id, connection_id, event_type, actor_id, agent_id, detail, created_at FROM nexoro.connection_events WHERE tenant_id = %s AND event_type LIKE 'channel%%' ORDER BY event_type, created_at"


@dataclass(frozen=True)
class Claim(MailboxMove):
    """A move claim, signed by the real key, with fields changed, removed (None) or replaced (``raw``)."""

    changes: dict[str, Any] = field(default_factory=dict)
    raw: Any = None

    def claim(self) -> Any:
        if self.raw is not None:
            return self.raw
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def sqlstate(error: DBAPIError) -> str:
    return str(getattr(error.orig, "sqlstate", None))


def fingerprint(who: Any, provider: str, account: str) -> str:
    return hashlib.sha256(f"{who.tenant.tenant_id}|{provider}|{account}".encode()).hexdigest()


def connect(stack: Stack, who: Any, account: str | None, provider: str = "gmail") -> UUID:
    """A connection as the application stores it: with the fingerprint of the account the provider named."""
    new = NewConnection(
        uuid4(),
        provider,
        "Inbox",
        AuthType.OAUTH2,
        ["s"],
        account=fingerprint(who, provider, account) if account else None,
    )
    return stack.connectors.insert_connection(
        who, new, SealedSecret("k-1", bytes(12), bytes(32))
    ).id


@dataclass
class World:
    stack: Stack
    who: Any
    address: str
    old: UUID
    new: UUID
    channel: UUID
    agent: UUID
    repo: PostgresChannelRepository

    def connection(self, account: str | None = "same", provider: str = "gmail") -> UUID:
        named = self.address if account == "same" else account
        return connect(self.stack, self.who, named, provider)

    def mailbox(self) -> UUID:
        address = f"{uuid4().hex}@x.test"
        new = NewChannel(uuid4(), self.old, ChannelKind.EMAIL, "gmail", address, address, False)
        return self.repo.insert_channel(self.who, new).id

    def move(self, new: UUID | None = None, old: UUID | None = None) -> MailboxMove:
        return MailboxMove(self.channel, old or self.old, new or self.new)

    @contextmanager
    def app(
        self,
        move: MailboxMove | None = None,
        *,
        user: UUID | None = None,
        tenant: UUID | None = None,
        isolation: str | None = None,
        signer: TenantContextSigner | None = None,
    ) -> Iterator[Any]:
        """One transaction of the application role in a signed context; commits on success."""
        with self.stack.engine.connect() as raw:
            c = raw.execution_options(isolation_level=isolation) if isolation else raw
            with c.begin():
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.stack.signer).sign(
                    user or self.who.user_id, tenant or self.who.tenant.tenant_id, int(txid), move
                )
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                yield c

    def run(
        self, sql: str, *params: Any, move: MailboxMove | None = None, **context: Any
    ) -> int | str:
        """Rows changed, or the SQLSTATE of the refusal."""
        try:
            with self.app(move, **context) as c:
                return int(c.exec_driver_sql(sql, params).rowcount)
        except DBAPIError as error:
            return sqlstate(error)

    def call(
        self,
        move: MailboxMove | None,
        *,
        args: tuple[UUID, UUID, UUID] | None = None,
        **context: Any,
    ) -> str:
        """Call the function with ``move`` signed, asking for exactly that unless ``args`` differ."""
        asked = args or (
            (move.channel_id, move.old_connection_id, move.new_connection_id)
            if move
            else (self.channel, self.old, self.new)
        )
        done = self.run(CALL, *asked, move=move, **context)
        return "moved" if done == 1 else str(done)

    def held(self, channel: UUID | None = None) -> tuple[UUID, list[UUID]]:
        """(the channel's connection, the agents that may use it), as stored."""
        wanted = [channel or self.channel]
        connection = scalar(
            self.stack.cluster, "SELECT connection_id FROM nexoro.channels WHERE id = %s", wanted
        )
        agents = rows(
            self.stack.cluster,
            "SELECT agent_id FROM nexoro.channel_agents WHERE channel_id = %s",
            wanted,
        )
        return connection, [a[0] for a in agents]

    def records(self) -> list[Any]:
        return rows(self.stack.cluster, EVENTS, [self.who.tenant.tenant_id])

    def history(self) -> list[Any]:
        return [
            rows(
                self.stack.cluster,
                "SELECT * FROM nexoro.channel_events WHERE channel_id = %s ORDER BY id",
                [self.channel],
            ),
            rows(
                self.stack.cluster,
                "SELECT * FROM nexoro.connection_events WHERE connection_id = %s ORDER BY id",
                [self.old],
            ),
        ]

    def untouched(self) -> bool:
        return self.held() == (self.old, [self.agent]) and self.records() == []


def world(stack: Stack, *, disconnected: bool = True) -> World:
    owner = stack.member()
    who = principal_of(owner)
    address = f"{uuid4().hex}@x.test"
    old, new = connect(stack, who, address), connect(stack, who, address)
    repo = PostgresChannelRepository(stack.engine, stack.signer)
    channel = repo.insert_channel(
        who, NewChannel(uuid4(), old, ChannelKind.EMAIL, "gmail", address, address, False)
    ).id
    agent = stack.agent(owner)
    repo.assign(who, channel, agent, True)
    repo.insert_event(
        who,
        NewChannelEvent(
            uuid4(), channel, "e1", "m1", "t1", "a@x.test", "hello", "body", datetime.now(UTC)
        ),
    )
    w = World(stack, who, address, old, new, channel, agent, repo)
    if disconnected:
        disconnect(w, old)
    return w


def disconnect(w: World, connection: UUID) -> None:
    assert w.stack.connectors.revoke_connection(w.who, connection, "confirmed") is not None


# ---------------------------------------------------------------------------- the move and its record


def test_a_move_removes_every_grant_keeps_the_history_and_records_it(stack: Stack) -> None:
    w = world(stack)
    tenant, actor = w.who.tenant.tenant_id, w.who.user_id
    before, move = w.history(), w.move()
    assert all(before) and w.records() == []
    assert w.call(move) == "moved"
    assert w.held() == (w.new, [])
    assert w.history() == before  # messages and the old connection's events
    common = {
        "channel_id": str(w.channel),
        "old_connection_id": str(w.old),
        "new_connection_id": str(w.new),
        "nonce": str(move.nonce),
    }
    recorded = w.records()
    assert [tuple(r[:6]) for r in recorded] == [
        (tenant, w.new, "channel_grant_removed", actor, w.agent, {**common, "can_send": True}),
        (tenant, w.new, "channel_moved", actor, None, common),
    ]
    assert all(r[6] is not None for r in recorded)
    listed = stack.connectors.list_events(w.who, w.new, 20)
    assert {"channel_moved", "channel_grant_removed"} <= {e.event_type.value for e in listed}
    w.repo.assign(w.who, w.channel, w.agent, False)  # only an explicit new grant brings access back
    [again] = w.repo.list_assignments(w.who, channel_id=w.channel)
    assert again.can_send is False


def test_the_application_path_returns_the_moved_channel_or_nothing(stack: Stack) -> None:
    w = world(stack)
    assert w.repo.relink_channel(w.who, w.channel, w.new, w.new) is None  # not on that connection
    moved = w.repo.relink_channel(w.who, w.channel, w.old, w.new)
    assert moved is not None and moved.connection_id == w.new and w.held() == (w.new, [])


def test_a_failure_after_the_grants_are_removed_undoes_everything(stack: Stack) -> None:
    w = world(stack)
    move, tenant = w.move(), w.who.tenant.tenant_id
    # fails at the LAST write, and says whether the grants were already gone by then
    fail = (
        "CREATE FUNCTION public.zz_fail() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN "
        "IF EXISTS (SELECT 1 FROM nexoro.channel_agents WHERE channel_id = (NEW.detail->>'channel_id')::uuid) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'ZZ001'; END IF; RAISE EXCEPTION USING ERRCODE = 'ZZ002'; END $f$"
    )
    trigger = (
        "CREATE TRIGGER zz_fail BEFORE INSERT ON nexoro.connection_events FOR EACH ROW "
        f"WHEN (NEW.event_type = 'channel_moved' AND NEW.tenant_id = '{tenant}') "
        "EXECUTE FUNCTION public.zz_fail()"
    )
    with stack.cluster.admin() as conn:
        conn.execute(fail.encode())
        conn.execute(trigger.encode())
    try:
        assert w.call(move) == "ZZ002"
        assert w.untouched()  # the channel, the grant and every record, also the removed-grant one
    finally:
        with stack.cluster.admin() as conn:
            conn.execute("DROP TRIGGER zz_fail ON nexoro.connection_events")
            conn.execute("DROP FUNCTION public.zz_fail()")
    assert w.call(move) == "moved"  # the authorisation was not consumed either


# ---------------------------------------------------------------------------- what the authorisation is bound to


def test_every_signed_field_must_match_what_is_asked(stack: Stack) -> None:
    w, other = world(stack), world(stack)
    second, third = w.mailbox(), w.connection()
    move = w.move()
    asked = (w.channel, w.old, w.new)
    for args in (
        (second, w.old, w.new),
        (other.channel, w.old, w.new),
        (w.channel, third, w.new),
        (w.channel, w.old, third),
    ):
        assert w.call(move, args=args) == REFUSED, args  # asked differs from signed
        assert w.call(MailboxMove(*args), args=asked) == REFUSED, args  # signed differs from asked
    # signed and asked agree, but are not the truth
    assert w.call(w.move(old=third)) == REFUSED  # a wrong old connection
    assert w.call(MailboxMove(other.channel, w.old, w.new)) == REFUSED
    assert w.call(move, tenant=other.who.tenant.tenant_id) == REFUSED  # another tenant
    assert w.call(move, user=other.who.user_id) == REFUSED  # an owner, but of another workspace
    for role in ("member", "viewer"):
        who = stack.member(w.who.tenant.tenant_id, role=role)
        assert w.call(move, user=who.user) == REFUSED, role
        assert w.repo.relink_channel(principal_of(who), w.channel, w.old, w.new) is None
    assert w.untouched()
    assert w.call(move) == "moved"  # the control: nothing above spent it


def test_only_a_complete_version_2_claim_for_this_purpose_is_accepted(stack: Stack) -> None:
    w = world(stack)
    ids = (w.channel, w.old, w.new)
    bad = [
        Claim(*ids, changes={"v": 1}),
        Claim(*ids, changes={"v": "2"}),
        Claim(*ids, changes={"v": None}),
        Claim(*ids, changes={"purpose": "send"}),
        Claim(*ids, changes={"purpose": None}),
        Claim(*ids, changes={"old": None}),
        Claim(*ids, changes={"nonce": None}),
        Claim(*ids, raw=f"{w.channel}:{w.new}"),  # the earlier format
        Claim(*ids, raw=[str(w.channel)]),
    ]
    for claim in bad:
        assert w.call(claim) == REFUSED, claim.claim()
    assert w.call(Claim(*ids, changes={"nonce": "not-a-uuid"})) == "22P02"
    assert w.call(None) == REFUSED  # an owner's ordinary context
    late = TenantContextSigner(stack.signer._key, clock=lambda: time.time() - 120)
    assert w.call(w.move(), signer=late) == DENIED  # expired
    assert w.untouched()


def test_a_signed_authorisation_replayed_in_a_later_transaction_is_refused(stack: Stack) -> None:
    w = world(stack)
    with w.app(w.move()) as c:  # signed, never used
        token = c.exec_driver_sql("SELECT pg_catalog.current_setting('app.ctx')").scalar_one()
    with pytest.raises(DBAPIError) as refused, w.app() as c:
        c.exec_driver_sql(_SET_CONTEXT, (token,))
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
    assert sqlstate(refused.value) == DENIED and w.untouched()


def test_a_nonce_is_consumed_once(stack: Stack) -> None:
    w = world(stack)
    first = w.move()
    assert w.call(first) == "moved"
    disconnect(w, w.new)
    third = w.connection()
    again = MailboxMove(w.channel, w.new, third, nonce=first.nonce)  # newly signed, same nonce
    assert w.call(again) == REFUSED and w.held() == (w.new, [])
    assert w.call(MailboxMove(w.channel, w.new, third)) == "moved"
    index = scalar(  # holds even for whoever skips the function's own check
        stack.cluster,
        "SELECT indexdef FROM pg_catalog.pg_indexes WHERE indexname = 'connection_events_move_nonce_key'",
    )
    assert "UNIQUE" in index and "channel_moved" in index


def test_one_authorisation_moves_one_mailbox_once(stack: Stack) -> None:
    w = world(stack, disconnected=False)
    second, third = w.mailbox(), w.connection()
    disconnect(w, w.old)
    with w.app(w.move()) as c:
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
        c.exec_driver_sql(REVOKE, (w.new,))  # what the role would need to do to move it on
        for args in ((w.channel, w.old, w.new), (second, w.old, w.new), (w.channel, w.new, third)):
            with pytest.raises(DBAPIError) as again, c.begin_nested():
                c.exec_driver_sql(CALL, args)
            assert sqlstate(again.value) == REFUSED, args
    assert w.held() == (w.new, []) and w.held(second) == (w.old, [])


def test_an_authorisation_from_before_an_earlier_reconnect_is_stale(stack: Stack) -> None:
    w = world(stack)
    between = w.connection()
    with pytest.raises(DBAPIError) as refused, w.app(w.move()) as c:  # signed while on ``old``
        assert (
            w.call(w.move(new=between)) == "moved"
        )  # committed meanwhile by another authorisation,
        disconnect(w, between)  # and that connection disconnected too
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
    assert sqlstate(refused.value) == REFUSED
    assert w.call(w.move()) == REFUSED and w.held() == (between, [])
    assert w.call(w.move(old=between)) == "moved"


# ---------------------------------------------------------------------------- where it may go


def test_only_the_same_google_account_may_take_the_mailbox(stack: Stack) -> None:
    w = world(stack)
    stranger = w.connection(account="someone-else@x.test")
    unknown = w.connection(account=None)
    for target in (stranger, unknown):
        assert w.call(w.move(new=target)) == REFUSED, target
    # the role adds a second "created" record naming the right account: all records must agree
    forged = "INSERT INTO nexoro.connection_events (id, tenant_id, connection_id, event_type, actor_id, detail) VALUES (%s, %s, %s, 'created', %s, pg_catalog.jsonb_build_object('account', %s::text))"
    right = fingerprint(w.who, "gmail", w.address)
    for target in (stranger, unknown):
        assert w.run(forged, uuid4(), w.who.tenant.tenant_id, target, w.who.user_id, right) == 1
        assert w.call(w.move(new=target)) == REFUSED, target
    assert w.untouched()


def test_only_a_live_gmail_connection_of_this_tenant_may_take_it(stack: Stack) -> None:
    w, other = world(stack), world(stack)
    slack = w.connection(provider="slack")
    gone, expired = w.connection(), w.connection()
    disconnect(w, gone)
    with stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.connections SET expires_at = pg_catalog.now() - interval '1 minute' WHERE id = %s",
            [expired],
        )
    for target in (other.new, slack, gone, expired, w.old, uuid4()):
        assert w.call(w.move(new=target)) == REFUSED, target
    assert w.untouched()
    w.repo.deactivate_channel(w.who, w.channel)
    assert w.call(w.move()) == REFUSED


def test_the_connection_being_left_must_be_disconnected(stack: Stack) -> None:
    w = world(stack, disconnected=False)
    assert w.call(w.move()) == REFUSED
    with (
        stack.cluster.admin() as conn
    ):  # an expired connection can be reconnected: not disconnected
        conn.execute("UPDATE nexoro.connections SET status = 'expired' WHERE id = %s", [w.old])
    assert w.call(w.move()) == REFUSED
    assert w.untouched()


def test_a_disconnected_connection_can_never_be_made_live_again(stack: Stack) -> None:
    w = world(stack)
    revive = "UPDATE nexoro.connections SET status = 'active', revoked_at = NULL WHERE id = %s"
    assert w.run(revive, w.old) == REFUSED
    fresh = world(stack, disconnected=False)  # disconnect, move and undo in ONE transaction
    with pytest.raises(DBAPIError), fresh.app(fresh.move()) as c:
        c.exec_driver_sql(REVOKE, (fresh.old,))
        c.exec_driver_sql(CALL, (fresh.channel, fresh.old, fresh.new))
        c.exec_driver_sql(revive, (fresh.old,))
    assert fresh.untouched()


def test_a_stricter_isolation_level_is_refused_rather_than_trusted(stack: Stack) -> None:
    w = world(stack)
    assert w.call(w.move(), isolation="REPEATABLE READ") == REFUSED


# ---------------------------------------------------------------------------- the owner, also while it changes

LAPSES = {
    "demoted": "UPDATE nexoro.memberships SET role = 'member' WHERE user_id = %s",
    "pending": "UPDATE nexoro.memberships SET status = 'pending' WHERE user_id = %s",
    "suspended": "UPDATE nexoro.memberships SET status = 'suspended' WHERE user_id = %s",
    "revoked": "UPDATE nexoro.memberships SET status = 'revoked' WHERE user_id = %s",
    "removed": "DELETE FROM nexoro.memberships WHERE user_id = %s",
    "user inactive": "UPDATE nexoro.users SET is_active = false WHERE id = %s",
    "tenant suspended": "UPDATE nexoro.tenants SET status = 'suspended' WHERE id IN (SELECT tenant_id FROM nexoro.memberships WHERE user_id = %s)",
}


@pytest.mark.parametrize("lapse", LAPSES)
def test_an_owner_who_is_no_longer_active_is_refused(stack: Stack, lapse: str) -> None:
    w = world(stack)
    with stack.cluster.admin() as conn:
        assert conn.execute(LAPSES[lapse].encode(), [w.who.user_id]).rowcount == 1
    assert w.call(w.move()) == REFUSED
    assert w.untouched()


def in_thread(work: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(work()))
    thread.start()
    return thread, out


def someone_waits_for(stack: Stack, holder: int) -> bool:
    """PostgreSQL's own lock state: some backend is blocked by ``holder``."""
    blocked = "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid))"
    return wait_until(lambda: scalar(stack.cluster, blocked, [holder]) > 0)


def pid(c: Any) -> int:
    return int(c.exec_driver_sql("SELECT pg_catalog.pg_backend_pid()").scalar_one())


@pytest.mark.parametrize("lapse", LAPSES)
def test_a_revocation_that_is_first_makes_the_waiting_move_fail(stack: Stack, lapse: str) -> None:
    w = world(stack)
    with stack.cluster.admin() as conn:  # commits when the block ends
        holder = conn.execute("SELECT pg_catalog.pg_backend_pid()").fetchall()[0][0]
        conn.execute(LAPSES[lapse].encode(), [w.who.user_id])
        mover, moved = in_thread(lambda: w.call(w.move()))
        assert someone_waits_for(stack, holder)
    mover.join(30)
    assert moved == [REFUSED] and w.untouched()


@pytest.mark.parametrize("lapse", LAPSES)
def test_a_revocation_waits_for_a_move_that_holds_the_locks(stack: Stack, lapse: str) -> None:
    w = world(stack)

    def revoke() -> int:
        with stack.cluster.admin() as conn:
            return conn.execute(LAPSES[lapse].encode(), [w.who.user_id]).rowcount

    with w.app(w.move()) as c:
        holder = pid(c)
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
        revoker, revoked = in_thread(revoke)
        assert someone_waits_for(stack, holder)
        assert w.held() == (w.old, [w.agent])  # nothing committed yet
    revoker.join(30)
    assert revoked == [1] and w.held() == (w.new, [])


# ---------------------------------------------------------------------------- concurrency


def test_an_uncommitted_disconnect_of_the_old_connection_does_not_count(stack: Stack) -> None:
    w = world(stack, disconnected=False)
    with w.app() as c:
        c.exec_driver_sql(REVOKE, (w.old,))
        assert w.call(w.move()) == REFUSED  # at once: nobody can see the disconnect yet
    assert w.call(w.move()) == "moved"  # once it is committed


def test_a_disconnect_of_the_new_connection_cannot_overtake_a_move(stack: Stack) -> None:
    w = world(stack)
    with w.app() as c:  # the disconnect goes first: the move waits for it, then refuses
        holder = pid(c)
        c.exec_driver_sql(REVOKE, (w.new,))
        mover, moved = in_thread(lambda: w.call(w.move()))
        assert someone_waits_for(stack, holder)
    mover.join(30)
    assert moved == [REFUSED] and w.untouched()

    second = w.connection()
    with w.app(w.move(new=second)) as c:  # the move goes first: the disconnect waits for its commit
        holder = pid(c)
        c.exec_driver_sql(CALL, (w.channel, w.old, second))
        revoker, revoked = in_thread(lambda: w.run(REVOKE, second))
        assert someone_waits_for(stack, holder)
    revoker.join(30)
    assert revoked == [1] and w.held() == (second, [])


def test_two_moves_of_one_mailbox_have_exactly_one_winner(stack: Stack) -> None:
    w = world(stack)
    third = w.connection()
    with w.app(w.move()) as c:
        holder = pid(c)
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
        loser, out = in_thread(lambda: w.call(w.move(new=third)))
        assert someone_waits_for(stack, holder)
    loser.join(30)
    assert out == [REFUSED] and w.held() == (w.new, [])
    assert [r[2] for r in w.records()] == ["channel_grant_removed", "channel_moved"]


def test_a_grant_being_made_while_the_mailbox_moves_does_not_survive(stack: Stack) -> None:
    w = world(stack)
    late = stack.agent(stack.member(w.who.tenant.tenant_id))
    with w.app() as c:  # not committed yet when the move starts
        holder = pid(c)
        c.exec_driver_sql(GRANT, (w.channel, late, w.who.tenant.tenant_id, w.who.user_id))
        mover, moved = in_thread(lambda: w.call(w.move()))
        assert someone_waits_for(stack, holder)
    mover.join(30)
    assert moved == ["moved"] and w.held() == (w.new, [])
    assert [r[2] for r in w.records()].count("channel_grant_removed") == 2


# ---------------------------------------------------------------------------- the database boundary

# the database role rewrites its own signed context to add a move claim, keeping the old signature
FORGE = (
    "SELECT pg_catalog.set_config('app.ctx', 'v1.' || pg_catalog.rtrim(pg_catalog.translate(pg_catalog.replace(pg_catalog.encode("
    "pg_catalog.convert_to(pg_catalog.jsonb_set(pg_catalog.convert_from(pg_catalog.decode(pg_catalog.rpad(pg_catalog.translate("
    "pg_catalog.split_part(s.c, '.', 2), '-_', '+/'), (pg_catalog.length(pg_catalog.split_part(s.c, '.', 2)) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb, "
    "'{move}', %s::jsonb)::text, 'UTF8'), 'base64'), pg_catalog.chr(10), ''), '+/', '-_'), '=') "
    "|| '.' || pg_catalog.split_part(s.c, '.', 3), true) FROM (SELECT pg_catalog.current_setting('app.ctx') AS c) AS s"
)


def test_the_authorisation_cannot_be_written_by_the_database_role(stack: Stack) -> None:
    w = world(stack)
    wanted = w.move().claim()
    with pytest.raises(DBAPIError) as refused, w.app() as c:
        c.exec_driver_sql(FORGE, (json.dumps(wanted),))
        part = str(
            c.exec_driver_sql("SELECT pg_catalog.current_setting('app.ctx')").scalar_one()
        ).split(".")[1]
        assert json.loads(base64.urlsafe_b64decode(part + "=="))["move"] == wanted  # well formed
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
    assert sqlstate(refused.value) == DENIED and w.untouched()  # the signature no longer matches


def test_the_application_role_has_no_other_way(stack: Stack) -> None:
    w = world(stack)
    update = "UPDATE nexoro.channels SET connection_id = %s WHERE id = %s"
    assert w.run(update, w.new, w.channel) == DENIED
    assert w.run(update, w.new, w.channel, move=w.move()) == DENIED  # signed or not
    for sql in (
        "SELECT secret FROM nexoro_sec.context_keys",
        "ALTER TABLE nexoro.connection_events DISABLE TRIGGER connection_events_channel_move",
        "DROP TRIGGER connections_keep_revoked ON nexoro.connections",
        "SET LOCAL session_replication_role = 'replica'",
        "CREATE OR REPLACE FUNCTION nexoro_auth.relink_mailbox(p_channel uuid, p_old uuid, p_new uuid) RETURNS void LANGUAGE sql AS 'SELECT'",
        "ALTER FUNCTION nexoro_auth.relink_mailbox(uuid, uuid, uuid) OWNER TO nexoro_app",
        "SET LOCAL ROLE nexoro_owner",
        "SET LOCAL ROLE nexoro_sec_owner",
        "SET LOCAL ROLE nexoro_auth_definer",
        "SELECT user_id FROM nexoro.memberships FOR SHARE",
    ):
        assert w.run(sql) == DENIED, sql
    unsigned = "SELECT pg_catalog.set_config('app.ctx', 'v1.eyJraW5kIjoidGVuYW50In0.AAAA', true)"
    with pytest.raises(DBAPIError) as refused, w.app() as c:
        c.exec_driver_sql(unsigned)
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
    assert sqlstate(refused.value) == DENIED
    with pytest.raises(DBAPIError) as bare, stack.engine.begin() as c:  # no context at all
        c.exec_driver_sql(CALL, (w.channel, w.old, w.new))
    assert sqlstate(bare.value) == REFUSED
    assert w.untouched()


def test_the_function_and_its_owner_are_locked_down(stack: Stack) -> None:
    [(owner, definer, config, acl)] = rows(
        stack.cluster,
        "SELECT pg_catalog.pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig, "
        "ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee)::text END "
        "FROM pg_catalog.aclexplode(p.proacl) AS a ORDER BY 1) FROM pg_catalog.pg_proc AS p "
        "WHERE p.oid = 'nexoro_auth.relink_mailbox(uuid, uuid, uuid)'::pg_catalog.regprocedure",
    )
    assert (owner, definer, config) == (
        "nexoro_auth_definer",
        True,
        ["search_path=pg_catalog, pg_temp"],
    )
    assert acl == ["nexoro_app", "nexoro_auth_definer"]  # not PUBLIC
    assert rows(
        stack.cluster,
        "SELECT rolcanlogin, rolsuper, rolbypassrls, pg_catalog.pg_has_role('nexoro_app', oid, 'MEMBER') "
        "FROM pg_catalog.pg_roles WHERE rolname = 'nexoro_auth_definer'",
    ) == [(False, False, False, False)]
    lock_only = rows(
        stack.cluster,
        "SELECT tablename::text FROM pg_catalog.pg_policies WHERE policyname LIKE 'rl1!_%%' ESCAPE '!' AND with_check = 'false' ORDER BY 1",
    )
    assert lock_only == [("connections",), ("memberships",), ("tenants",), ("users",)]


def test_move_records_cannot_be_invented_changed_or_deleted(stack: Stack) -> None:
    w = world(stack)
    tenant, actor = w.who.tenant.tenant_id, w.who.user_id
    invent = "INSERT INTO nexoro.connection_events (id, tenant_id, connection_id, event_type, actor_id, detail) VALUES (%s, %s, %s, %s, %s, '{}'::jsonb)"
    for kind in ("channel_moved", "channel_grant_removed"):
        assert w.run(invent, uuid4(), tenant, w.new, kind, actor) == REFUSED
        assert w.run(invent, uuid4(), tenant, w.new, kind, actor, move=w.move()) == REFUSED
    assert w.call(w.move()) == "moved"
    assert w.run("DELETE FROM nexoro.connection_events WHERE tenant_id = %s", tenant) == DENIED
    assert w.run("UPDATE nexoro.connection_events SET actor_id = %s", uuid4()) == DENIED


# ---------------------------------------------------------------------------- the migration

PRESENT = (
    "SELECT (SELECT count(*) FROM pg_catalog.pg_trigger WHERE tgname IN ('connections_keep_revoked', 'connection_events_channel_move')), "
    "pg_catalog.to_regprocedure('nexoro_auth.relink_mailbox(uuid, uuid, uuid)') IS NOT NULL, "
    "(SELECT count(*) FROM pg_catalog.pg_policies WHERE policyname LIKE 'rl1!_%%' ESCAPE '!'), "
    "pg_catalog.to_regclass('nexoro.connection_events_move_nonce_key') IS NOT NULL, "
    "pg_catalog.has_column_privilege('nexoro_auth_definer', 'nexoro.memberships', 'created_at', 'UPDATE'), "
    "pg_catalog.has_column_privilege('nexoro_app', 'nexoro.channels', 'connection_id', 'UPDATE')"
)
THERE = [(2, True, 11, True, True, False)]
GONE = [(0, False, 0, False, False, False)]


def present(cluster: Any) -> list[Any]:
    with cluster.admin() as conn:  # with parameters, so that the doubled percent sign is one
        return [tuple(r) for r in conn.execute(PRESENT.encode(), []).fetchall()]


def test_the_migration_goes_down_and_up_again(fresh_cluster: Any) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    assert present(cluster) == THERE
    cluster.run_statements(rollback_statements(HEAD, "rr1_0001"))
    assert present(cluster) == GONE
    cluster.migrate("rr1_0001", HEAD)
    assert present(cluster) == THERE


def test_the_downgrade_is_refused_once_a_move_is_recorded(fresh_cluster: Any) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    cluster.add_signing_key()
    stack = Stack(cluster)
    try:
        w = world(stack)
        assert w.call(w.move()) == "moved"
        with pytest.raises(psycopg.Error, match="rl1 downgrade refused"):
            cluster.run_statements(rollback_statements(HEAD, "rr1_0001"))
        assert present(cluster) == THERE  # one transaction: all or nothing
        assert len(w.records()) == 2
        forced = "SELECT relforcerowsecurity FROM pg_catalog.pg_class WHERE oid = 'nexoro.connection_events'::pg_catalog.regclass"
        assert scalar(cluster, forced) is True
    finally:
        stack.engine.dispose()
