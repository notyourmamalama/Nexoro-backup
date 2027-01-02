"""``/api/v1/client/tenants/{tenant_id}/members``: an owner manages the people of the workspace
(S10-T02). Roles live in the database, email addresses only in the sign-in service, which is asked
for them by id. Owners only (403 for anyone else); a refusal is a 409 with a fixed word."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Annotated, Literal, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.admin.invites import Account, Email, InviteError, SupabaseInviter
from app.api.admin.tenants import get_owner_inviter
from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal, TenantRole
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.members import Members, Outcome

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}/members",
    tags=["client"],
    dependencies=[Depends(no_store)],
)
LOOKUPS_AT_ONCE = 8


class Person(BaseModel):
    user_id: UUID
    role: TenantRole
    email: str | None  # None: the sign-in service did not tell
    state: Literal["active", "invited"] | None


class HistoryRow(BaseModel):
    user_id: UUID
    email: str | None
    action: Literal["invited", "added", "role_changed", "removed"]
    role: TenantRole | None
    by: UUID
    by_email: str | None
    at: datetime


class People(BaseModel):
    people: list[Person]
    history: list[HistoryRow]
    can_invite: bool


class InviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    role: Literal["member", "viewer"]  # an owner only after the first sign-in


class Invited(BaseModel):
    user_id: UUID
    emailed: bool  # false: the address has an account already, so no email was sent


class RoleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: TenantRole


def get_members(request: Request) -> Members:
    installed: Members | None = getattr(request.app.state, "members", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


Owner = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]  # the role: in Members
Store = Annotated[Members, Depends(get_members)]
Inviter = Annotated[SupabaseInviter, Depends(get_owner_inviter)]


def _settle(outcome: Outcome) -> None:
    if outcome == "unknown":
        raise HTTPException(404, "Not found")
    if outcome != "ok":
        raise HTTPException(409, outcome)


def _not_sent(error: InviteError) -> NoReturn:
    if error.reason == "rejected":
        raise HTTPException(409, "address_refused") from None
    raise HTTPException(502, "The sign-in service did not answer.") from None


def _asked[T](call: Callable[[], T]) -> T:
    try:
        return call()
    except InviteError as error:
        _not_sent(error)


def _accounts(inviter: SupabaseInviter | None, users: set[UUID]) -> dict[UUID, Account | None]:
    """Who they are at the sign-in service. The first failure stops the asking: ids are shown."""
    if inviter is None:
        return {}
    down = False

    def one(user: UUID) -> Account | None:
        nonlocal down
        if down:
            return None
        try:
            return inviter.account(user)
        except InviteError:
            down = True
            return None

    ordered = list(users)
    with ThreadPoolExecutor(LOOKUPS_AT_ONCE) as pool:
        return dict(zip(ordered, pool.map(one, ordered), strict=True))


@router.get("", response_model=People)
def list_members(request: Request, principal: Owner, members: Store) -> People:
    found = members.read(principal)
    inviter: SupabaseInviter | None = getattr(request.app.state, "owner_inviter", None)
    people, history = found["people"], found["history"]
    known = _accounts(
        inviter,
        {UUID(p["user_id"]) for p in people}
        | {UUID(h[k]) for h in history for k in ("user_id", "by")},
    )

    def email(user: str) -> str | None:
        account = known.get(UUID(user))
        return account.email if account else None

    def state(user: str) -> str | None:
        account = known.get(UUID(user))
        return None if account is None else "active" if account.confirmed else "invited"

    return People.model_validate(
        {
            "people": [
                p | {"email": email(p["user_id"]), "state": state(p["user_id"])} for p in people
            ],
            "history": [
                h | {"email": email(h["user_id"]), "by_email": email(h["by"])} for h in history
            ],
            "can_invite": inviter is not None,
        }
    )


@router.post("", status_code=201, response_model=Invited)
def invite_member(
    body: InviteRequest, principal: Owner, members: Store, inviter: Inviter
) -> Invited:
    """Count, send, add. If adding fails the person has an account without access, and inviting
    again repairs it."""
    _settle(members.record_invite(principal, None))
    emailed = True
    try:
        user = inviter.invite(body.email)
    except InviteError as error:
        if error.reason != "exists":
            _not_sent(error)
        account = _asked(lambda: inviter.find(body.email))
        if account is None:
            raise HTTPException(409, "address_refused") from None
        user, emailed = account.user_id, False
    _settle(members.add(principal, user, body.role))
    return Invited(user_id=user, emailed=emailed)


@router.post("/{user_id}/resend", status_code=204)
def resend_invitation(user_id: UUID, principal: Owner, members: Store, inviter: Inviter) -> None:
    """Only to a person of this workspace who has not signed in yet."""
    _settle(members.record_invite(principal, user_id))
    account = _asked(lambda: inviter.account(user_id))
    if account is None:
        raise HTTPException(404, "Not found")
    if account.confirmed:
        raise HTTPException(409, "already_active")
    _asked(lambda: inviter.invite(account.email))


@router.put("/{user_id}", status_code=204)
def change_role(
    user_id: UUID, body: RoleRequest, principal: Owner, members: Store, request: Request
) -> None:
    """A new owner must have signed in once: a mistyped address can never become an owner."""
    if body.role is TenantRole.OWNER:
        people = members.read(principal)["people"]  # 403 for anyone but an owner
        if all(p["user_id"] != str(user_id) for p in people):
            raise HTTPException(404, "Not found")
        inviter = get_owner_inviter(request)
        account = _asked(lambda: inviter.account(user_id))
        if account is None or not account.confirmed:
            raise HTTPException(409, "not_signed_in_yet")
    _settle(members.change(principal, user_id, body.role.value))


@router.delete("/{user_id}", status_code=204)
def remove_member(user_id: UUID, principal: Owner, members: Store) -> None:
    """Access ends with the person's next request; what they made stays with the company."""
    _settle(members.change(principal, user_id, None))
