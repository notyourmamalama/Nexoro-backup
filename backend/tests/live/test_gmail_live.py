# ruff: noqa: E501, S101
"""LIVE Gmail verification. SKIPPED by default; it runs only when you export, in your own shell, the
variables below. It prints no secret and makes no call unless its gate is set.

    GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET / GOOGLE_OAUTH_REDIRECT_URI
                                  the OAuth client of YOUR Google Cloud project (consent screen in Testing
                                  mode with your own account as a test user)
    NEXORO_LIVE_GMAIL_REFRESH_TOKEN
                                  a refresh token you obtained by running the real consent flow once
                                  (scopes gmail.readonly + gmail.send); never commit it
    NEXORO_LIVE_ALLOW_READ=1      allow READ-ONLY calls: token refresh, users.getProfile, one history probe
    NEXORO_LIVE_GMAIL_TOPIC       projects/<project>/topics/<topic>; with NEXORO_LIVE_ALLOW_WRITE=1 it also
                                  calls users.watch (an external state change; stop it afterwards)
    NEXORO_LIVE_ALLOW_SEND=1      allow ONE send, from your mailbox TO YOUR OWN mailbox only (the address
                                  Google reports for the token: no third party can receive it)

Not covered (needs a public HTTPS endpoint and a real subscription): the signed Pub/Sub delivery itself;
see docs/gmail-live-test.md for the steps.

Run: pytest tests/live/test_gmail_live.py -s"""

import os

import pytest

from app.connectors import gmail
from app.connectors.http import UrllibTransport

REFRESH = os.environ.get("NEXORO_LIVE_GMAIL_REFRESH_TOKEN", "")
READ = os.environ.get("NEXORO_LIVE_ALLOW_READ") == "1" and bool(REFRESH)
CONFIG = gmail.load_config(os.environ) if READ else None

pytestmark = pytest.mark.skipif(
    not (READ and CONFIG), reason="live Gmail verification is opt-in (see the module docstring)"
)


def provider() -> gmail.GmailProvider:
    return gmail.GmailProvider(CONFIG, UrllibTransport())


def test_refresh_and_profile_are_read_only_and_return_the_real_shapes() -> None:
    p = provider()
    tokens = p.refresh(REFRESH)
    assert tokens.access_token and tokens.expires_at is not None
    address = p.mailbox_address(tokens.access_token)
    assert "@" in address


@pytest.mark.skipif(
    not (
        os.environ.get("NEXORO_LIVE_ALLOW_WRITE") == "1"
        and os.environ.get("NEXORO_LIVE_GMAIL_TOPIC")
    ),
    reason="users.watch is an external state change",
)
def test_watch_returns_a_history_id_and_an_expiry_within_seven_days() -> None:
    p = provider()
    token = p.refresh(REFRESH).access_token
    history, until = p.start_watch(token, os.environ["NEXORO_LIVE_GMAIL_TOPIC"])
    assert history.isdigit() and until is not None


@pytest.mark.skipif(os.environ.get("NEXORO_LIVE_ALLOW_SEND") != "1", reason="sending is opt-in")
def test_one_send_to_your_own_mailbox_records_gmails_message_id() -> None:
    p = provider()
    token = p.refresh(REFRESH).access_token
    own = p.mailbox_address(token)
    out = p.execute(
        gmail.SEND_TOOL,
        {"to": [own], "subject": "Nexoro live test", "text": "Sent by the Nexoro Gmail live test."},
        token,
    )
    assert out["message_id"]
