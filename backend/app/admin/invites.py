"""Invite people by email through Supabase (S8-T07, owner decision 2026-12-08; S10-T02 for a
workspace's own people), and ask it who an account is. Email addresses live only there.

The ONLY module that reads the Supabase service-role key. It can create and delete any sign-in
user, so: the key lives in a ``SecretStr``, is sent only to the project's own auth host, and no
error carries a response body, a request header or the key. The worker, the browser bundle and the
logs never see it.

UNVERIFIED against a real Supabase project: the endpoint (``POST /auth/v1/invite``, ``redirect_to``
query) and the 422 ``email_exists`` answer follow Supabase's documentation; confirm on first use.

Key header. Supabase's new ``sb_secret_`` keys are not JWTs: its documentation says to send them
in the ``apikey`` header only (a bearer token is parsed as a JWT and rejected). A legacy JWT
service-role key (``eyJ...``) is sent in both headers as before. One community report says Auth
Admin POST calls with an ``sb_secret_`` key and no bearer were answered ``bad_jwt``: if the
first hosted invite is refused that way, use the project's legacy service-role key instead.
Unconfirmed until the first real invite.
"""

from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from pydantic import BeforeValidator, Field, SecretStr

Reason = Literal["exists", "rejected", "unavailable"]
Email = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
    Field(max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s.]{2,}$"),
]


@dataclass(frozen=True)
class Account:
    user_id: UUID
    email: str
    confirmed: bool  # has opened an invitation or signed in at least once


class InviteError(Exception):
    """The invitation was not sent. ``reason`` is all a caller learns."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason = reason


class SupabaseInviter:
    def __init__(
        self,
        base_url: str,
        service_key: SecretStr,
        redirect_url: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._base = f"{base_url.rstrip('/')}/auth/v1"
        self._key = service_key
        self._redirect = redirect_url
        self._client = client or httpx.Client(timeout=10.0, follow_redirects=False)

    def invite(self, email: str) -> UUID:
        """Create the sign-in user and email the invitation; return the new user id."""
        key = self._key.get_secret_value()
        try:
            response = self._client.post(
                f"{self._base}/invite",
                params={"redirect_to": self._redirect} if self._redirect else None,
                json={"email": email},
                headers=key_headers(key),
            )
        except httpx.HTTPError:  # the message could echo the request: say nothing about it
            raise InviteError("unavailable") from None
        if response.status_code == 200:
            try:
                return UUID(str(response.json()["id"]))
            except (ValueError, KeyError, TypeError):
                raise InviteError("unavailable") from None
        if response.status_code == 422:
            code = _error_code(response)
            raise InviteError("exists" if code == "email_exists" else "rejected")
        raise InviteError("unavailable")

    def account(self, user_id: UUID) -> Account | None:
        """Who this account is; None: there is none."""
        found = self._get(f"/admin/users/{user_id}", None)
        return None if found is None else _account(found)

    def find(self, email: str) -> Account | None:
        """The account with exactly this address. Supabase matches PARTS of an address, so the
        exact match is checked here and every other account it returns is dropped."""
        found = self._get("/admin/users", {"filter": email, "per_page": "200"})
        users = found.get("users") if found else None
        for user in users if isinstance(users, list) else []:
            if isinstance(user, dict) and str(user.get("email", "")).lower() == email:
                return _account(user)
        return None

    def _get(self, path: str, params: dict[str, str] | None) -> dict[str, Any] | None:
        try:
            response = self._client.get(
                f"{self._base}{path}",
                params=params,
                headers=key_headers(self._key.get_secret_value()),
            )
        except httpx.HTTPError:
            raise InviteError("unavailable") from None
        if response.status_code == 404:
            return None
        try:
            body = response.json() if response.status_code == 200 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise InviteError("unavailable")
        return body


def _account(user: dict[str, Any]) -> Account:
    try:
        confirmed = bool(user.get("email_confirmed_at"))  # left out until the address is confirmed
        return Account(UUID(str(user["id"])), str(user["email"]), confirmed)
    except (KeyError, ValueError):
        raise InviteError("unavailable") from None


def key_headers(key: str) -> dict[str, str]:
    """``sb_secret_`` keys go in ``apikey`` alone; a legacy JWT key keeps the bearer header too."""
    if key.startswith("sb_secret_"):
        return {"apikey": key}
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def _error_code(response: httpx.Response) -> str | None:
    try:
        code = response.json().get("error_code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) else None
