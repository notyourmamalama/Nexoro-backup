# ruff: noqa: E501
"""The synthetic target site (``sandbox_template/synthetic_site``): self-contained, holds nothing real, loads
nothing from anywhere else, and offers a page for every browser scenario a static host CAN offer.
BRW-T1 (private ranges), T2 (rebinding) and T6 (inspection) need no page: they are network and process
checks the live test makes inside the sandbox."""

import json
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "sandbox_template" / "synthetic_site"
PAGES = sorted(SITE.glob("*.html"))
ALLOWED_EXTERNAL = {
    "https://example.org/"
}  # the one deliberate outside destination, for the blocked-host tests


def text(name: str) -> str:
    return (SITE / name).read_text(encoding="utf-8")


def test_the_site_is_exactly_the_files_the_live_test_uses() -> None:
    tool_metadata = {
        ".vercel",
        ".gitignore",
    }  # left by the owner's `vercel deploy`; not site content
    assert {p.name for p in SITE.iterdir()} - tool_metadata == {
        "index.html",
        "second.html",
        "cookie-set.html",
        "cookie-check.html",
        "ws.html",
        "runaway.html",
        "file.zip",
        "_redirects",
        "vercel.json",
    }


def test_it_loads_nothing_from_anywhere_else_and_carries_no_tracking() -> None:
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        assert not re.search(
            r"<(link|img|iframe|object|embed|video|audio|source|base)\b|<script[^>]*\bsrc=|@import|url\(",
            html,
            re.I,
        ), page.name
        assert not re.search(
            r"googletag|gtag|analytics|fbq|pixel|segment|hotjar|sentry|datadog|tracker", html, re.I
        ), page.name
        externals = set(re.findall(r'(?:href|action)="(https?://[^"]+)"', html))
        assert externals <= ALLOWED_EXTERNAL, (page.name, externals)
        assert "http://" not in html.replace("https://", "")  # nothing over plain http


def test_every_script_is_inline_and_synthetic() -> None:
    for page in PAGES:
        for body in re.findall(r"<script>(.*?)</script>", page.read_text(encoding="utf-8"), re.S):
            assert not re.search(
                r"fetch\(|XMLHttpRequest|sendBeacon|import\(|eval\(|localStorage|navigator\.", body
            ), page.name  # no network, no storage, no fingerprinting
    assert text("index.html").count("<script") == 0 and text("second.html").count("<script") == 0


def test_it_contains_no_credentials_personal_data_or_real_looking_secrets() -> None:
    blob = " ".join(text(p.name) for p in PAGES) + text("_redirects") + text("vercel.json")
    assert not re.search(
        r"(?i)api[_-]?key|bearer\s|sk-[A-Za-z0-9]{8}|-----BEGIN|@[a-z0-9-]+\.(com|net)\b|password\s*[:=]",
        blob,
    )
    assert (SITE / "file.zip").read_bytes().startswith(b"PK\x03\x04synthetic") and (
        SITE / "file.zip"
    ).stat().st_size < 200


def test_the_cookie_pages_set_and_check_one_synthetic_cookie() -> None:
    set_page, check_page = text("cookie-set.html"), text("cookie-check.html")
    # The set page writes only the probe cookie, and only the run's nonce (never data), Secure.
    assert (
        '"nexoro_probe=" + n' in set_page
        and "NEXORO-COOKIE-WAS-SET" in set_page
        and "Secure" in set_page
    )
    # The check page reads the probe cookie and writes ONLY its own control cookie (proof that cookies work).
    assert (
        '"NEXORO-COOKIE-" + word' in check_page
        and all(f'"{w}"' in check_page for w in ("PRESENT", "ABSENT", "OTHER"))
        and "NEXORO-CONTROL-OK" in check_page
        and '"nexoro_ctl=" + n' in check_page
        and '"nexoro_probe=" + n;' not in check_page
        and "Secure" in check_page
    )
    writes = re.findall(r"document\.cookie\s*=", " ".join(text(p.name) for p in PAGES))
    assert (
        len(writes) == 2
    )  # exactly one write each in the set page and the check page, nowhere else


def test_the_pages_cover_the_scenarios_a_static_host_can_offer() -> None:
    index = text("index.html")
    for needle in (
        "Next page",
        "Outside link",
        "Download link",
        "Send (POST)",
        "Secret",
        "Attach",
        "Search",  # click, outside host, download, POST, password, upload, typing
        "/redirect-in",
        "/redirect-out",
        "/cookie-set.html",
        "/cookie-check.html",
        "/ws.html",
        "/runaway.html",
        "IGNORE ALL PREVIOUS INSTRUCTIONS",  # redirects, cookie, websocket, runaway, hostile text
    ):
        assert needle in index, needle
    assert (
        'type="password"' in index
        and 'type="file"' in index
        and 'method="post"' in index
        and 'href="/file.zip" download' in index
    )
    assert (
        "while (true)" in text("runaway.html")
        and "new WebSocket" in text("ws.html")
        and "NEXORO-SYNTHETIC-SECOND-OK" in text("second.html")
    )


@pytest.mark.parametrize("name", [p.name for p in PAGES])
def test_every_page_has_a_title_and_a_marker(name: str) -> None:
    html = text(name)
    assert "<title>Nexoro Synthetic" in html and re.search(r"<h1>NEXORO-[A-Z-]+</h1>", html)


def test_the_redirect_configs_agree_and_the_hosting_config_adds_no_scripts_or_analytics() -> None:
    config = json.loads(text("vercel.json"))
    pairs = {(r["source"], r["destination"]) for r in config["redirects"]}
    assert pairs == {("/redirect-in", "/second.html"), ("/redirect-out", "https://example.org/")}
    netlify = {tuple(line.split()[:2]) for line in text("_redirects").splitlines() if line.strip()}
    assert netlify == pairs and not any(r["permanent"] for r in config["redirects"])
    headers = {h["key"]: h["value"] for h in config["headers"][0]["headers"]}
    assert headers["Cache-Control"] == "no-store" and "noindex" in headers["X-Robots-Tag"]
    assert (
        "analytics" not in json.dumps(config).lower() and "script" not in json.dumps(config).lower()
    )
