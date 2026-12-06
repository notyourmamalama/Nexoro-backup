"""Log redaction (SEC-C4): Authorization headers, bearer tokens, JWT-shaped strings, cookies."""

import io
import logging
from collections.abc import Iterator

import pytest

from app.core.security import redaction
from app.core.security.redaction import (
    REDACTED,
    RedactionFilter,
    install_redaction,
    redact_text,
    uninstall_redaction,
)
from tests.auth_support import LEAK_MARKER, fake_jwt

JWT = fake_jwt()
SECRET = "S3cr3t-Value-" + LEAK_MARKER


# ------------------------------------------------------------------ redact_text


@pytest.mark.parametrize(
    "text",
    [
        f"Authorization: Bearer {JWT}",
        f"authorization: bearer {JWT}",
        f"AUTHORIZATION=Bearer {JWT}",
        f"Authorization: Basic {SECRET}",
        f"Proxy-Authorization: Basic {SECRET}",
        f"request headers {{'Authorization': 'Bearer {JWT}', 'accept': '*/*'}}",
        f'{{"Authorization": "Bearer {JWT}"}}',
        f"raw_headers=[(b'host', b'x'), (b'authorization', b'Bearer {JWT}')]",
        f"Cookie: a=1; sb-abc-auth-token={SECRET}; theme=dark",
        f"Set-Cookie: session={SECRET}; HttpOnly; Secure",
        f"headers={{'cookie': 'sid={SECRET}; other=2'}}",
        f"X-Api-Key: {SECRET}",
        f"got Bearer {JWT} from client",
        f"opaque credential Bearer {SECRET} was sent",
        f"token was {JWT} today",
        f"the sb-synthetic-auth-token.0={SECRET} cookie",
        f"GET /path?access_token={SECRET}&x=1",
        f"refresh_token={SECRET}",
        f'{{"password": "{SECRET}"}}',
        f"password: {SECRET}",
        f"client_secret={SECRET}",
    ],
)
def test_credentials_are_removed(text: str) -> None:
    cleaned = redact_text(text)

    assert REDACTED in cleaned
    for part in (*JWT.split("."), SECRET, LEAK_MARKER):
        assert part not in cleaned, (part, cleaned)


def test_jwt_shaped_strings_are_removed_with_or_without_a_signature() -> None:
    header, payload, _signature = JWT.split(".")
    for shaped in (JWT, f"{header}.{payload}.", f"{header}.{payload}"):
        cleaned = redact_text(f"x {shaped} y")
        assert header not in cleaned
        assert payload not in cleaned


def test_text_without_credentials_is_unchanged() -> None:
    for text in (
        "User 42 logged in from 10.0.0.1",
        "WWW-Authenticate: Bearer",
        "Authorization failed for the request",
        "cookies enabled: 3",
        "Token expired",
        "GET /api/v1/me 200",
        "module app.core.security.claims loaded",
        "",
    ):
        assert redact_text(text) == text


def test_redaction_is_idempotent() -> None:
    once = redact_text(f"Authorization: Bearer {JWT}; Cookie: a={SECRET}; password={SECRET}")

    assert redact_text(once) == once


def test_header_name_is_kept_so_the_log_stays_readable() -> None:
    assert redact_text(f"Authorization: Bearer {JWT}") == f"Authorization: {REDACTED}"


# ------------------------------------------------------------------ the filter on a handler


@pytest.fixture
def captured() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger("auth_test.filter")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(handler)
    yield logger, stream
    logger.removeHandler(handler)


def test_filter_scrubs_the_message(captured: tuple[logging.Logger, io.StringIO]) -> None:
    logger, stream = captured

    logger.info("auth header was Authorization: Bearer %s", JWT)
    logger.warning(f"bad token {JWT}")

    output = stream.getvalue()
    assert JWT.split(".")[1] not in output and LEAK_MARKER not in output
    assert output.count(REDACTED) == 2


def test_filter_scrubs_non_string_arguments(
    captured: tuple[logging.Logger, io.StringIO],
) -> None:
    logger, stream = captured

    logger.error("failed: %s", ValueError(f"token {JWT}"))
    logger.error("headers: %s", {"authorization": f"Bearer {JWT}"})
    logger.error("tuple %s %d", (JWT,), 5)

    output = stream.getvalue()
    assert JWT.split(".")[1] not in output


def test_filter_scrubs_exception_tracebacks(
    captured: tuple[logging.Logger, io.StringIO],
) -> None:
    logger, stream = captured

    try:
        raise ValueError(f"cannot verify {JWT} password={SECRET}")
    except ValueError:
        logger.exception("verification crashed")

    output = stream.getvalue()
    assert "verification crashed" in output and "ValueError" in output
    assert JWT.split(".")[1] not in output and SECRET not in output


def test_filter_scrubs_extra_attributes() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s | %(authorization)s | %(note)s"))
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger("auth_test.extra")
    logger.propagate = False
    logger.addHandler(handler)
    try:
        logger.warning(
            "hello", extra={"authorization": f"Bearer {JWT}", "note": f"cookie: sid={SECRET}"}
        )
    finally:
        logger.removeHandler(handler)

    output = stream.getvalue()
    assert JWT.split(".")[1] not in output and SECRET not in output
    assert output.startswith("hello | [REDACTED] |")


def test_filter_never_drops_a_record_and_leaves_clean_records_untouched() -> None:
    record = logging.LogRecord("n", logging.INFO, "f", 1, "GET %s %d", ("/me", 200), None)

    assert RedactionFilter().filter(record) is True
    assert record.msg == "GET %s %d" and record.args == ("/me", 200)


def test_string_arguments_keep_their_structure_when_that_is_safe() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "f",
        1,
        '%s - "%s %s"',
        ("1.2.3.4", "GET", f"/x?token={JWT}"),
        None,
    )

    RedactionFilter().filter(record)

    assert isinstance(record.args, tuple) and len(record.args) == 3
    assert JWT.split(".")[1] not in record.getMessage()


def test_unformattable_message_is_replaced_not_raised() -> None:
    record = logging.LogRecord("n", logging.INFO, "f", 1, f"bad {JWT} %s %s", ("only-one",), None)

    assert RedactionFilter().filter(record) is True
    assert JWT.split(".")[1] not in record.getMessage()


# ------------------------------------------------------------------ install_redaction


@pytest.fixture
def clean_install() -> Iterator[None]:
    original = logging.getLogRecordFactory()
    yield
    uninstall_redaction(("auth_test.install",))
    logging.setLogRecordFactory(original)


@pytest.mark.usefixtures("clean_install")
def test_install_covers_handlers_added_after_it_and_every_logger() -> None:
    install_redaction(("auth_test.install",))
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)  # added AFTER install: no filter on it
    handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
    child = logging.getLogger("auth_test.install.child")
    child.propagate = False
    child.addHandler(handler)
    try:
        child.error("Authorization: Bearer %s", JWT)
        child.error("crash", exc_info=ValueError(f"password={SECRET}"))
        try:
            raise ValueError(f"password={SECRET}")
        except ValueError:
            child.exception("crashed")
    finally:
        child.removeHandler(handler)

    output = stream.getvalue()
    assert "auth_test.install.child" in output
    assert JWT.split(".")[1] not in output and SECRET not in output


@pytest.mark.usefixtures("clean_install")
def test_install_is_idempotent_and_filters_existing_handlers_once() -> None:
    logger = logging.getLogger("auth_test.install")
    handler = logging.StreamHandler(io.StringIO())
    logger.addHandler(handler)
    try:
        install_redaction(("auth_test.install",))
        factory = logging.getLogRecordFactory()
        install_redaction(("auth_test.install",))

        assert logging.getLogRecordFactory() is factory
        assert sum(isinstance(f, RedactionFilter) for f in handler.filters) == 1
    finally:
        logger.removeHandler(handler)


def test_uninstall_restores_the_original_factory() -> None:
    # Integration: ``create_app()`` now installs redaction globally (it is idempotent), so another
    # test module may have left the redacting factory in place. Remember that state to restore it,
    # then start from the plain factory; the assertions are unchanged.
    before = logging.getLogRecordFactory()
    uninstall_redaction(("auth_test.install",))
    original = logging.getLogRecordFactory()
    try:
        install_redaction(("auth_test.install",))
        assert logging.getLogRecordFactory() is not original
        uninstall_redaction(("auth_test.install",))
        assert logging.getLogRecordFactory() is original
    finally:
        logging.setLogRecordFactory(before)


def test_default_loggers_include_the_root_and_uvicorn() -> None:
    assert {"", "uvicorn", "uvicorn.access", "uvicorn.error"} <= set(redaction._DEFAULT_LOGGERS)


def test_oauth_callback_values_never_reach_a_captured_access_log() -> None:
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    logger = logging.getLogger("uvicorn.access")
    logger.addHandler(handler)
    level, logger.level = logger.level, logging.INFO
    install_redaction()
    try:
        path = "/oauth/callback?state=ST-1.x&code=4%2F0A-secret&scope=gmail.readonly"
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", path, "1.1", 200)
    finally:
        uninstall_redaction()
        logger.removeHandler(handler)
        logger.level = level
    line = out.getvalue()
    assert "ST-1" not in line and "0A-secret" not in line
    assert '"GET /oauth/callback?state=[REDACTED]&code=[REDACTED]&scope=gmail.readonly' in line
    assert line.rstrip().endswith("200")  # still a usable request line
    assert redact_text("error_code=provider_error status=400") == (
        "error_code=provider_error status=400"
    )
