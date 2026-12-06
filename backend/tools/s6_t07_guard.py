# ruff: noqa: E501
"""S6-T07 / S6-T10 safety rails: the ONLY way ``tools/s6_t07_live.py`` lets the app talk to Google. FAIL CLOSED.

It wraps the Gmail HTTP transport. A request is forwarded only when it is one of:

* the OAuth token endpoint (this client id only) and the revoke endpoint;
* GET profile, the message list and one message;
* ONE ``messages/send`` of exactly the fixed email below, to the one throwaway account itself, and only when a human
  owner's approval of that content was consumed and the sending token belongs to that account.

Every token is checked to belong to that account before it is handed to the app or used. Anything else is refused,
recorded, and TRIPS the guard: every later request is refused, also after a restart. The single send is claimed with an
exclusive file create BEFORE the request leaves and is never released, so an unclear result is never sent again.
The log holds method, address without query, and verdict: no token, code, email address or message text."""

import base64
import hashlib
import json
import re
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path
from typing import Any

from app.connectors import gmail
from app.connectors.http import HttpResponse, HttpTransport
from app.connectors.provider import ProviderError

SUBJECT = "Nexoro approval check S6-T07"
TEXT = "This is one test email approved from the Nexoro approval inbox. No reply is needed."
REDIRECT_URI = "http://localhost:3000/oauth/callback"
MAX_GETS = 40
CONFIG_KEYS = (gmail.CLIENT_ID_VARIABLE, gmail.CLIENT_SECRET_VARIABLE, "NEXORO_TEST_ACCOUNT")
PROFILE = f"{gmail.API}/profile"
SEND = f"{gmail.API}/messages/send"
_MESSAGE = re.compile(re.escape(f"{gmail.API}/messages") + r"(/[A-Za-z0-9_-]{1,64})?")
_ADDRESS = re.compile(r"[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}")
_MIME_HEADERS = {"to", "subject", "content-type", "content-transfer-encoding", "mime-version"}


class GuardConfigError(Exception):
    """Startup refused. Names the setting, never its value."""


@dataclass(frozen=True)
class GuardConfig:
    client_id: str
    client_secret: str = field(repr=False)
    account: str = field(repr=False)


def load_config(path: Path) -> GuardConfig:
    """``KEY=value`` lines. Every key is required; a missing file, key or a malformed account refuses."""
    if not path.is_file():
        raise GuardConfigError("the settings file is missing")
    lines = (line.split("=", 1) for line in path.read_text(encoding="utf-8-sig").splitlines() if "=" in line)  # fmt: skip
    values = {k.strip(): v.strip() for k, v in lines}
    missing = [k for k in CONFIG_KEYS if not values.get(k)]
    if missing:
        raise GuardConfigError(f"missing setting(s): {', '.join(missing)}")
    account = values["NEXORO_TEST_ACCOUNT"].lower()
    if not _ADDRESS.fullmatch(account):
        raise GuardConfigError("NEXORO_TEST_ACCOUNT is not one email address")
    return GuardConfig(values[gmail.CLIENT_ID_VARIABLE], values[gmail.CLIENT_SECRET_VARIABLE], account)  # fmt: skip


class Guard:
    """``approved()`` answers, from the database, whether one human approval of exactly this email was consumed."""

    def __init__(
        self,
        config: GuardConfig,
        inner: HttpTransport,
        state_dir: Path,
        approved: Callable[[str], bool],
    ) -> None:
        if not state_dir.is_dir():
            raise GuardConfigError("the state folder is missing")
        self._config, self._inner, self._approved = config, inner, approved
        self._log = state_dir / "requests.log"
        self._tripped = state_dir / "tripped"
        self._claim = state_dir / "send-claimed"
        self._verified: set[str] = set()
        self._gets = 0

    @property
    def tripped(self) -> bool:
        return self._tripped.exists()

    def _note(self, method: str, url: str, verdict: str) -> None:
        with self._log.open("a", encoding="utf-8") as log:
            log.write(f"{method} {url.split('?')[0][:120]} {verdict}\n")

    def _refuse(self, method: str, url: str, why: str) -> ProviderError:
        if not self.tripped:
            self._tripped.write_text(why, encoding="utf-8")
        self._note(method, url, f"REFUSED {why}")
        return ProviderError("guard_refused")  # not a refresh-refusal code: no connection is marked

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        form: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        if self.tripped:
            self._note(method, url, "REFUSED already_tripped")
            raise ProviderError("guard_refused")
        sent: dict[str, Any] = {"headers": headers, "params": params, "form": form, "body": body, "timeout": timeout}  # fmt: skip
        auth = (headers or {}).get("Authorization", "")
        if method == "POST" and url == gmail.TOKEN_URL and not params and body is None:
            return self._token(url, form or {}, sent)
        if method == "POST" and url == gmail.REVOKE_URL and not params and body is None:
            return self._forward(method, url, sent)
        if method == "GET" and (url == PROFILE or _MESSAGE.fullmatch(url)) and form is None and body is None:  # fmt: skip
            self._gets += 1
            if self._gets > MAX_GETS:
                raise self._refuse(method, url, "too_many_reads")
            failed = self._identity(auth, fresh=url == PROFILE)
            if failed is not None:  # e.g. access removed: the app must see Google's own answer
                self._note(method, url, f"not_forwarded identity_{failed.status}")
                return failed
            return self._forward(method, url, sent)
        if method == "POST" and url == SEND and not params and form is None:
            return self._send_once(auth, body, sent)
        raise self._refuse(method, url, "not_allowed")

    def _forward(self, method: str, url: str, sent: dict[str, Any]) -> HttpResponse:
        self._note(method, url, "forwarded")
        return self._inner.request(method, url, **sent)

    def _identity(self, auth: str, *, fresh: bool = False) -> HttpResponse | None:
        """None when ``auth`` is a token of the one permitted account. Another account trips the guard; a failed or
        unreadable lookup is returned as an error, so nothing proceeds on an unverified identity."""
        if not auth.startswith("Bearer ") or len(auth) < 8:
            raise self._refuse("GET", PROFILE, "no_token")
        key = hashlib.sha256(auth.encode()).hexdigest()
        if key in self._verified and not fresh:
            return None
        self._verified.discard(key)
        answer = self._inner.request("GET", PROFILE, headers={"Authorization": auth}, params={})
        if answer.status != 200:
            self._note(
                "GET", PROFILE, f"lookup status {answer.status}"
            )  # status only, never the body
            return answer
        try:
            address = json.loads(answer.body)["emailAddress"].lower()
        except (ValueError, KeyError, TypeError, AttributeError):
            raise self._refuse("GET", PROFILE, "identity_unreadable") from None
        if address != self._config.account:
            raise self._refuse("GET", PROFILE, "wrong_account")
        self._verified.add(key)
        return None

    def _token(self, url: str, form: Mapping[str, str], sent: dict[str, Any]) -> HttpResponse:
        grant = form.get("grant_type")
        if form.get("client_id") != self._config.client_id or grant not in (
            "authorization_code",
            "refresh_token",
        ):
            raise self._refuse("POST", url, "wrong_client_or_grant")
        if grant == "authorization_code" and form.get("redirect_uri") != REDIRECT_URI:
            raise self._refuse("POST", url, "wrong_redirect")
        answer = self._forward("POST", url, sent)
        if answer.status != 200:
            return answer
        try:
            access = json.loads(answer.body)["access_token"]
        except (ValueError, KeyError, TypeError):
            raise self._refuse("POST", url, "token_unreadable") from None
        # the app receives a token only after it is shown to belong to the permitted account
        if self._identity(f"Bearer {access}") is not None:
            raise self._refuse("POST", url, "identity_unverified")
        return answer

    def _send_once(self, auth: str, body: bytes | None, sent: dict[str, Any]) -> HttpResponse:
        why = self._wrong_email(body)
        if why is not None:
            raise self._refuse("POST", SEND, why)
        if self._claim.exists():
            raise self._refuse("POST", SEND, "second_send")
        try:
            approved = self._approved(self._config.account)
        except Exception:  # a guard fault is a refusal, never an allowance
            approved = False
        if approved is not True:
            raise self._refuse("POST", SEND, "no_human_approval")
        if self._identity(auth, fresh=True) is not None:
            raise self._refuse("POST", SEND, "identity_unverified")
        try:
            with self._claim.open("x", encoding="utf-8") as claim:
                claim.write("claimed\n")
        except OSError:
            raise self._refuse("POST", SEND, "second_send") from None
        return self._forward("POST", SEND, sent)

    def _wrong_email(self, body: bytes | None) -> str | None:
        """Why the outgoing bytes are not exactly the one permitted email (None: they are)."""
        try:
            payload = json.loads(body or b"")
            if set(payload) != {"raw"}:
                return "extra_send_fields"
            message = message_from_bytes(base64.urlsafe_b64decode(payload["raw"]), EmailMessage, policy=policy.default)  # fmt: skip
            names = [name.lower() for name in message.keys()]
            if set(names) - _MIME_HEADERS or len(names) != len(set(names)):
                return "extra_headers"
            if [a.lower() for _, a in getaddresses([str(message["To"])])] != [self._config.account]:
                return "wrong_recipient"
            if str(message["Subject"]) != SUBJECT:
                return "wrong_subject"
            if message.is_multipart() or message.get_content_type() != "text/plain":
                return "wrong_content_type"
            if message.get_content().replace("\r\n", "\n") != f"{TEXT}\n":
                return "wrong_text"
        except Exception:  # unreadable is wrong
            return "unreadable_email"
        return None


LOOPBACK = ("127.0.0.1", "::1", "localhost")
GOOGLE_HOSTS = ("oauth2.googleapis.com", "gmail.googleapis.com")


def lock_network(allowed: tuple[str, ...]) -> None:
    """Backstop for the whole process (other connectors, SDKs): resolve only loopback and ``allowed`` names."""
    resolve = socket.getaddrinfo

    def locked(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and name not in (*LOOPBACK, *allowed):
            raise OSError("blocked by the S6-T07 launcher")
        return resolve(host, *args, **kwargs)

    socket.getaddrinfo = locked
