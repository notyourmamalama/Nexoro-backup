# ruff: noqa: E501, S105, S106
"""The S6-T07 launcher's guard against a fake Google: only the one approved email, only the one account."""

import base64
import json
import socket
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from app.connectors import gmail
from app.connectors.provider import REFRESH_REFUSALS, ProviderError
from tools.s6_t07_fake_google import FAKE_ACCOUNT, FakeGoogle
from tools.s6_t07_guard import (
    MAX_GETS,
    PROFILE,
    REDIRECT_URI,
    SEND,
    SUBJECT,
    TEXT,
    Guard,
    GuardConfig,
    GuardConfigError,
    load_config,
    lock_network,
)

CONFIG = GuardConfig("client-1", "secret-1", FAKE_ACCOUNT)
AUTH = {"Authorization": "Bearer some-token"}


class Rig:
    def __init__(self, folder: Path, approved: Any = True) -> None:
        self.folder = folder
        self.fake = FakeGoogle(folder)
        self.approved = approved
        self.guard = Guard(CONFIG, self.fake, folder, lambda account: self.approved)

    def sends(self) -> int:
        return self.fake.calls.count(("POST", SEND))

    def send(self, guard: Guard | None = None, **change: Any) -> Any:
        return (guard or self.guard).request("POST", SEND, headers=AUTH, body=email(**change))


def email(to: str = FAKE_ACCOUNT, subject: str = SUBJECT, text: str = TEXT, extra: dict[str, str] | None = None, more: dict[str, str] | None = None) -> bytes:  # fmt: skip
    message = EmailMessage()  # built the way ``GmailProvider._send_message`` builds it
    message["To"] = to
    message["Subject"] = subject
    for name, value in (extra or {}).items():
        message[name] = value
    message.set_content(text)
    return json.dumps({"raw": base64.urlsafe_b64encode(message.as_bytes()).decode(), **(more or {})}).encode()  # fmt: skip


def refused(call: Any) -> None:
    with pytest.raises(ProviderError) as error:
        call()
    assert error.value.code == "guard_refused"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_the_one_approved_email_is_sent_once_and_matches_byte_for_byte(rig: Rig) -> None:
    body = email()
    assert rig.guard.request("POST", SEND, headers=AUTH, body=body).status == 200
    assert (rig.folder / "fake-mailbox.jsonl").read_text().strip() == body.decode()  # unchanged
    refused(rig.send)  # the same email again
    assert rig.sends() == 1 and rig.guard.tripped


def test_a_restart_cannot_send_again(rig: Rig) -> None:
    rig.send()
    (rig.folder / "tripped").unlink(missing_ok=True)
    again = Guard(CONFIG, rig.fake, rig.folder, lambda account: True)
    refused(lambda: rig.send(again))
    assert rig.sends() == 1


def test_an_unclear_result_is_never_sent_again(rig: Rig) -> None:
    (rig.folder / "fake-send-unclear").touch()
    assert rig.send().status == 503
    refused(rig.send)
    assert rig.sends() == 1


@pytest.mark.parametrize(
    "change",
    [
        {"to": "other@example.test"},
        {"to": f"{FAKE_ACCOUNT}, other@example.test"},
        {"extra": {"Cc": "other@example.test"}},
        {"extra": {"Bcc": "other@example.test"}},
        {"subject": f"{SUBJECT} "},
        {"subject": "Something else"},
        {"text": f"{TEXT} extra"},
        {"text": TEXT.lower()},
        {"more": {"threadId": "t1"}},
    ],
)
def test_any_other_recipient_header_or_content_is_refused(rig: Rig, change: dict[str, Any]) -> None:
    refused(lambda: rig.send(**change))
    assert rig.sends() == 0 and rig.guard.tripped
    refused(rig.send)  # tripped: not even the right email now
    assert rig.sends() == 0


@pytest.mark.parametrize("body", [None, b"", b"not json", b'{"raw": 5}', b'{"raw": "%%%"}'])
def test_an_unreadable_send_is_refused(rig: Rig, body: bytes | None) -> None:
    refused(lambda: rig.guard.request("POST", SEND, headers=AUTH, body=body))
    assert rig.sends() == 0


@pytest.mark.parametrize("answer", [False, None, "yes", RuntimeError("database down")])
def test_without_a_confirmed_human_approval_nothing_is_sent(tmp_path: Path, answer: Any) -> None:
    def approved(account: str) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    fake = FakeGoogle(tmp_path)
    guard = Guard(CONFIG, fake, tmp_path, approved)
    refused(lambda: guard.request("POST", SEND, headers=AUTH, body=email()))
    assert ("POST", SEND) not in fake.calls and not (tmp_path / "send-claimed").exists()


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", f"{gmail.API}/drafts"),
        ("POST", f"{gmail.API}/watch"),
        ("POST", f"{gmail.API}/stop"),
        ("POST", f"{gmail.API}/messages"),
        ("POST", f"{gmail.API}/messages/m1/trash"),
        ("DELETE", f"{gmail.API}/messages/m1"),
        ("GET", f"{gmail.API}/messages/m1/attachments/a1"),
        ("GET", f"{gmail.API}/settings/forwardingAddresses"),
        ("GET", f"{gmail.API}/history"),
        ("GET", "https://www.googleapis.com/drive/v3/files"),
        ("GET", "https://evil.example.test/gmail/v1/users/me/profile"),
        ("GET", f"{PROFILE}/../settings"),
        ("PUT", gmail.TOKEN_URL),
    ],
)
def test_everything_outside_the_list_is_refused_before_leaving(rig: Rig, method: str, url: str) -> None:  # fmt: skip
    refused(lambda: rig.guard.request(method, url, headers=AUTH))
    assert rig.fake.calls == [] and rig.guard.tripped


def test_the_allowed_reads_and_revoke_pass(rig: Rig) -> None:
    for url in (PROFILE, f"{gmail.API}/messages"):
        assert rig.guard.request("GET", url, headers=AUTH).status == 200
    assert rig.guard.request("POST", gmail.REVOKE_URL, form={"token": "x"}).status == 200
    assert not rig.guard.tripped


def test_reads_are_bounded(rig: Rig) -> None:
    for _ in range(MAX_GETS):
        rig.guard.request("GET", PROFILE, headers=AUTH)
    refused(lambda: rig.guard.request("GET", PROFILE, headers=AUTH))


def exchange(**change: str) -> dict[str, str]:
    return {"grant_type": "authorization_code", "client_id": "client-1", "redirect_uri": REDIRECT_URI, "code": "c", **change}  # fmt: skip


@pytest.mark.parametrize(
    "form",
    [
        exchange(client_id="another-client"),
        exchange(grant_type="client_credentials"),
        exchange(redirect_uri="http://localhost:9999/x"),
    ],
)
def test_another_client_grant_or_redirect_is_refused(rig: Rig, form: dict[str, str]) -> None:
    refused(lambda: rig.guard.request("POST", gmail.TOKEN_URL, form=form))
    assert rig.fake.calls == []


@pytest.mark.parametrize("url", [gmail.TOKEN_URL, PROFILE, f"{gmail.API}/messages", SEND])
def test_another_account_gets_no_token_no_read_and_no_send(rig: Rig, url: str) -> None:
    (rig.folder / "fake-other-account").touch()
    if url == gmail.TOKEN_URL:
        refused(lambda: rig.guard.request("POST", url, form=exchange()))
    elif url == SEND:
        refused(rig.send)
    else:
        refused(lambda: rig.guard.request("GET", url, headers=AUTH))
    assert rig.sends() == 0 and ("GET", f"{gmail.API}/messages") not in rig.fake.calls
    assert rig.guard.tripped


def test_a_failed_identity_lookup_lets_nothing_through(rig: Rig) -> None:
    (rig.folder / "fake-revoked").touch()
    read = rig.guard.request("GET", f"{gmail.API}/messages", headers=AUTH)
    assert read.status == 401 and ("GET", f"{gmail.API}/messages") not in rig.fake.calls
    assert not rig.guard.tripped  # removed access is an expected S6-T10 step
    refused(rig.send)
    assert rig.sends() == 0


def test_removed_access_still_reaches_the_app_as_a_refresh_refusal(rig: Rig) -> None:
    (rig.folder / "fake-revoked").touch()
    form = {"grant_type": "refresh_token", "client_id": "client-1", "refresh_token": "r"}
    assert rig.guard.request("POST", gmail.TOKEN_URL, form=form).status == 400
    assert "guard_refused" not in REFRESH_REFUSALS  # a guard refusal never marks a connection


def test_a_missing_token_is_refused(rig: Rig) -> None:
    refused(lambda: rig.guard.request("GET", f"{gmail.API}/messages"))
    assert rig.fake.calls == []


def test_the_log_holds_no_secret_address_or_text(rig: Rig) -> None:
    rig.guard.request("POST", gmail.TOKEN_URL, form=exchange(code="CODE-VALUE", client_secret="secret-1"))  # fmt: skip
    rig.send()
    log = (rig.folder / "requests.log").read_text()
    for secret in ("CODE-VALUE", "secret-1", "some-token", "fake-access", FAKE_ACCOUNT, TEXT):
        assert secret not in log


@pytest.mark.parametrize("drop", ["GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "NEXORO_TEST_ACCOUNT"])  # fmt: skip
def test_startup_refuses_missing_settings(tmp_path: Path, drop: str) -> None:
    values = {"GOOGLE_OAUTH_CLIENT_ID": "i", "GOOGLE_OAUTH_CLIENT_SECRET": "s", "NEXORO_TEST_ACCOUNT": "a@example.test"}  # fmt: skip
    path = tmp_path / "settings.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if k != drop))
    with pytest.raises(GuardConfigError, match=drop):
        load_config(path)


def test_startup_refuses_a_missing_file_a_bad_account_or_no_state_folder(tmp_path: Path) -> None:
    with pytest.raises(GuardConfigError):
        load_config(tmp_path / "absent.env")
    path = tmp_path / "settings.env"
    path.write_text("GOOGLE_OAUTH_CLIENT_ID=i\nGOOGLE_OAUTH_CLIENT_SECRET=s\nNEXORO_TEST_ACCOUNT=a@x.io,b@x.io\n")  # fmt: skip
    with pytest.raises(GuardConfigError):
        load_config(path)
    with pytest.raises(GuardConfigError):
        Guard(CONFIG, FakeGoogle(tmp_path), tmp_path / "absent", lambda account: True)


def test_the_network_lock_resolves_only_loopback_and_the_named_hosts(monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    asked: list[object] = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: asked.append(host) or [])
    lock_network(())
    for host in ("accounts.google.com", "gmail.googleapis.com", "93.184.216.34", b"evil.test"):
        with pytest.raises(OSError, match="blocked"):
            socket.getaddrinfo(host, 443)
    socket.getaddrinfo("127.0.0.1", 80)
    assert asked == ["127.0.0.1"]
