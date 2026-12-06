# ruff: noqa: E501, S105, S106
"""A FAKE Google for the S6-T07 dry run: an in-memory token service and mailbox. It opens no connection.

Files in the state folder switch behaviour from outside the running process: ``fake-revoked`` (the account removed
the app's access), ``fake-send-unclear`` (the email is accepted, then the answer is an error) and ``fake-other-account``
(the tokens belong to somebody else). Every accepted email is appended to ``fake-mailbox.jsonl``."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.connectors import gmail
from app.connectors.http import HttpResponse

FAKE_ACCOUNT = "throwaway@example.test"
SCOPES = f"{gmail.READONLY} {gmail.COMPOSE} {gmail.SEND}"


def _answer(status: int = 200, **body: Any) -> HttpResponse:
    return HttpResponse(status, json.dumps(body).encode())


class FakeGoogle:
    def __init__(self, state_dir: Path) -> None:
        self._dir = state_dir
        self._issued = 0
        self.calls: list[tuple[str, str]] = []

    def _on(self, switch: str) -> bool:
        return (self._dir / f"fake-{switch}").exists()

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
        self.calls.append((method, url))
        if url == gmail.TOKEN_URL:
            grant = (form or {}).get("grant_type")
            if grant == "authorization_code":  # a new consent restores access
                (self._dir / "fake-revoked").unlink(missing_ok=True)
            elif self._on("revoked"):
                return _answer(400, error="invalid_grant")
            self._issued += 1
            return _answer(access_token=f"fake-access-{self._issued}", refresh_token="fake-refresh", expires_in=3600, scope=SCOPES)  # fmt: skip
        if url == gmail.REVOKE_URL:
            (self._dir / "fake-revoked").touch()
            return _answer()
        if self._on("revoked"):
            return _answer(401)
        if url == f"{gmail.API}/profile":
            return _answer(emailAddress="somebody@example.test" if self._on("other-account") else FAKE_ACCOUNT)  # fmt: skip
        if method == "GET" and url == f"{gmail.API}/messages":
            return _answer(messages=[], resultSizeEstimate=0)
        if method == "POST" and url == f"{gmail.API}/messages/send":
            with (self._dir / "fake-mailbox.jsonl").open("a", encoding="utf-8") as box:
                box.write((body or b"").decode() + "\n")
            if self._on("send-unclear"):
                return _answer(503)
            return _answer(id="fake-message-1", threadId="fake-thread-1")
        return _answer(404)
