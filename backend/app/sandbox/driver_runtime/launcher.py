# ruff: noqa: E501 - prose docstrings
"""How the browser is started: pure functions, so the decisions are testable without a browser.

The browser runs as its own unprivileged user, headless (or, on a desktop, in a window that fills the
virtual screen), with no proxy, no extensions, no sync and no
background networking, and with a resolver rule that makes EVERY name unresolvable except the allowed
hosts (which resolve from the pinned hosts file). There is deliberately no ``--no-sandbox``: if
Chromium's own sandbox cannot start inside the environment, startup fails and says so; it is never
silently switched off."""

import glob
import json
import os
from collections.abc import Sequence
from pathlib import Path

from app.sandbox.driver_runtime.config import (
    BROWSERS_PATH,
    CDP_HOST,
    CDP_PORT,
    DISPLAY,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
)

PROFILE_DIR = "/home/nexoro-browser/profile"
# the first is read by the shipped build (Chrome for Testing), the second by a plain Chromium
POLICY_DIRS = ("/etc/opt/chrome_for_testing/policies/managed", "/etc/chromium/policies/managed")


def managed_policy() -> dict[str, object]:
    """Chromium enterprise policy: no downloads, no file chooser, no popups, no DoH, no sync."""
    return {
        "DownloadRestrictions": 3,  # block all downloads
        "AllowFileSelectionDialogs": False,
        "DefaultPopupsSetting": 2,
        "DnsOverHttpsMode": "off",
        "BuiltInDnsClientEnabled": False,
        "SyncDisabled": True,
        "BrowserSignin": 0,
        "PasswordManagerEnabled": False,
        "AutofillAddressEnabled": False,
        "AutofillCreditCardEnabled": False,
        "DefaultGeolocationSetting": 2,
        "DefaultNotificationsSetting": 2,
        "DefaultSensorsSetting": 2,
        "URLBlocklist": ["file://*", "ftp://*", "chrome://*", "devtools://*", "view-source:*"],
        "ProxySettings": {"ProxyMode": "direct"},
        # hides the "only for automated testing" bar, which covers the top of every page of a desktop
        "CommandLineFlagSecurityWarningsEnabled": False,
    }


def policy_json() -> str:
    return json.dumps(managed_policy(), indent=2, sort_keys=True)


def write_policy() -> None:
    for directory in POLICY_DIRS:
        os.makedirs(directory, exist_ok=True)
        Path(directory, "nexoro.json").write_text(policy_json())


def resolver_rules(hosts: Sequence[str]) -> str:
    """Every name is NOTFOUND unless explicitly excluded: DNS is never consulted for anything else."""
    return ", ".join(["MAP * ~NOTFOUND", *(f"EXCLUDE {h}" for h in sorted(hosts))])


def display_args() -> list[str]:
    """The virtual screen. No network listener; ``-ac``: any user of this one-agent machine may connect, which
    is the browser user that owns it and the driver that takes the screenshots."""
    size = f"{SCREEN_WIDTH}x{SCREEN_HEIGHT}x24"
    return ["/usr/bin/Xvfb", DISPLAY, "-screen", "0", size, "-nolisten", "tcp", "-ac", "-noreset"]


def chromium_args(binary: str, hosts: Sequence[str], desktop: bool = False) -> list[str]:
    size = f"--window-size={SCREEN_WIDTH},{SCREEN_HEIGHT}"
    window = ["--kiosk", size, "--window-position=0,0"]
    return [
        binary,
        *(window if desktop else ["--headless=new"]),
        f"--remote-debugging-address={CDP_HOST}",
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={PROFILE_DIR}",
        f"--host-resolver-rules={resolver_rules(hosts)}",
        "--no-proxy-server",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-extensions",
        "--disable-sync",
        "--disable-back-forward-cache",  # a page restored from bfcache never fires domcontentloaded: go_back would time out (Playwright disables it in the browsers it launches; we launch our own)
        "--disable-dev-shm-usage",  # a small /dev/shm in a microVM
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=AsyncDns,DnsOverHttps,Translate,MediaRouter",
        "--deny-permission-prompts",
        "about:blank",
    ]


def find_chromium(root: str = BROWSERS_PATH) -> str | None:
    """The browser Playwright installed into the template (None when it is not there)."""
    for pattern in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-linux/headless_shell"):
        found = sorted(glob.glob(f"{root}/{pattern}"))
        if found:
            return found[-1]
    return None
