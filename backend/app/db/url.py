"""Validation of the Supabase admin connection string and conversion to a SQLAlchemy ``URL``.

The raw string is checked *before* it is parsed, because SQLAlchemy's ``make_url`` (like libpq)
silently accepts an unencoded ``@`` inside a password and then splits the string in the wrong place.
That exact failure leaked a password fragment in Stage 1.0.

Rules: exactly one structural ``@``; username exactly ``postgres.<SUPABASE_PROJECT_REF>`` (no
encoding); password fully percent-encoded, decoding to valid UTF-8 with no control characters (so
no ``%00``); host is a Supabase **shared pooler** host (direct-database hosts are not supported);
explicit port 1-65535; database ``postgres``; no query parameters (TLS is configured centrally).

The result is rebuilt with ``URL.create`` (SQLAlchemy helper); connection URLs are never assembled
by string concatenation. Every failure raises ``DatabaseConfigError`` without values and without a
chained exception.
"""

import re
from urllib.parse import unquote

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.db.bootstrap_config import AppRoleSettings
from app.db.errors import DatabaseConfigError
from app.db.names import APP_ROLE
from app.db.settings import DatabaseSettings

DRIVERNAME = "postgresql+psycopg"
_ALLOWED_SCHEMES = {"postgres", "postgresql", "postgresql+psycopg"}
# RFC 3986 userinfo characters that are unambiguous in a password; all else must be %XX-encoded.
_SAFE_PASSWORD = re.compile(r"(?:[A-Za-z0-9\-._~!$&'()*+,;=]|%[0-9A-Fa-f]{2})+")
_POOLER_HOST = re.compile(r"^[a-z0-9-]+\.pooler\.supabase\.com$")
_PORT = re.compile(r"^[0-9]{1,5}$")


def _fail(rule: str) -> DatabaseConfigError:
    return DatabaseConfigError(f"DATABASE_ADMIN_URL rejected: {rule}")


def _decoded_password(raw_password: str) -> str:
    """Strictly percent-decode the password; reject invalid UTF-8 and control characters."""
    if not raw_password or _SAFE_PASSWORD.fullmatch(raw_password) is None:
        raise _fail("password must be non-empty and fully percent-encoded")
    try:
        decoded = unquote(raw_password, errors="strict")
    except UnicodeDecodeError:
        raise _fail("password percent-encoding is not valid UTF-8") from None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        raise _fail("password must not contain control characters (e.g. %00)")
    return decoded


def build_admin_url(settings: DatabaseSettings) -> URL:
    """Validate ``DATABASE_ADMIN_URL`` against the project ref; return a psycopg ``URL``."""
    raw = settings.database_admin_url.get_secret_value()

    scheme, sep, rest = raw.partition("://")
    if not sep or scheme not in _ALLOWED_SCHEMES:
        raise _fail("scheme must be postgres, postgresql or postgresql+psycopg")
    if rest.count("@") != 1:
        raise _fail(
            "must contain exactly one structural '@' (percent-encode '@' in the password as %40)"
        )
    userinfo, hostinfo = rest.split("@", 1)
    if userinfo.count(":") != 1:
        raise _fail("credentials must be 'user:password' with exactly one ':' (encode ':' as %3A)")
    raw_user, raw_password = userinfo.split(":", 1)

    expected_user = f"postgres.{settings.supabase_project_ref}"
    if raw_user != expected_user:
        raise _fail("username must be postgres.<SUPABASE_PROJECT_REF> (project reference mismatch)")
    password = _decoded_password(raw_password)

    authority = hostinfo.split("/", 1)[0]
    host_part, colon, port_part = authority.rpartition(":")
    if not colon or _PORT.fullmatch(port_part) is None or not 1 <= int(port_part) <= 65535:
        raise _fail("port must be explicit and between 1 and 65535")

    try:
        parsed = make_url(raw)
    except (ArgumentError, ValueError):
        raise _fail("not a parseable connection URL") from None

    if parsed.username != expected_user or parsed.password != password:
        raise _fail("credential parsing is inconsistent")
    if (
        parsed.host is None
        or parsed.host != host_part
        or _POOLER_HOST.fullmatch(parsed.host) is None
    ):
        raise _fail("host must be a Supabase shared-pooler host (*.pooler.supabase.com)")
    if parsed.port != int(port_part):
        raise _fail("port parsing is inconsistent")
    if parsed.database != "postgres":
        raise _fail("database name must be 'postgres'")
    if parsed.query:
        raise _fail("query parameters (including TLS options) are not allowed in the URL")

    return URL.create(
        drivername=DRIVERNAME,
        username=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port,
        database=parsed.database,
    )


def build_app_url(settings: DatabaseSettings, app_settings: AppRoleSettings) -> URL:
    """URL for the ``nexoro_app`` login role through the same validated shared pooler.

    Host, port and database are taken from the fully validated admin URL; the username is the
    pooler form ``nexoro_app.<SUPABASE_PROJECT_REF>`` and the password comes from
    ``NEXORO_APP_DB_PASSWORD``. Built with ``URL.create``, never by string concatenation.
    """
    admin = build_admin_url(settings)
    return URL.create(
        drivername=DRIVERNAME,
        username=f"{APP_ROLE}.{settings.supabase_project_ref}",
        password=app_settings.app_db_password.get_secret_value(),
        host=admin.host,
        port=admin.port,
        database=admin.database,
    )
