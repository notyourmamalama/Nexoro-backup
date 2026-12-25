"""Stage 1.2b read-only inspection of nexoro-test (and only nexoro-test).

    python -m app.db.inspection settings     --env test
    python -m app.db.inspection roles        --env test
    python -m app.db.inspection dependencies --env test
    python -m app.db.inspection tls          --env test
    python -m app.db.inspection event-triggers --env test
    python -m app.db.inspection all          --env test

Target: ``--env`` is required and its only accepted value is ``test``; argparse rejects anything
else (including ``dev``) before any configuration is read or any connection is opened. The library
API has no target parameter at all: settings come only from ``require_test_database`` (the Part C
guard), which reads ``backend/.env.test`` and refuses unless it is provably the test project. This
module never reads ``backend/.env`` itself (the guard reads only the dev project *ref*, to prove the
two projects differ).

Read-only: connections are raw psycopg connections with ``autocommit=False`` and
``read_only=True``, so psycopg opens every transaction with ``BEGIN READ ONLY`` (the first SQL
statement on the wire). The first query confirms ``transaction_read_only = on`` and the inspection
aborts otherwise. Every inspection query is a fixed ``SELECT`` (``app.db.inspection_sql``) calling
only allow-listed, side-effect-free ``pg_catalog`` functions; each runs inside a savepoint so one
refused query cannot hide the others. The transaction is always rolled back and the connection
closed. TLS settings are the production ones (verify-full, Supabase root CA, TLSv1.2+, no GSSAPI);
the libpq-environment guard runs before every connection.

Output contains only allow-listed setting values, role/catalog names, counts and statuses: never
hosts, IP addresses, project refs, credentials or raw driver error text. ``event-triggers``
(finding M-3) reports function definitions only as SHA-256 fingerprints, sizes and keyword flags,
never as text, and its summary stays BLOCKED until approvals are added by a reviewed commit.
"""

import argparse
import contextlib
import ipaddress
import logging
import os
import socket
import tempfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Final, Literal, cast

import psycopg
from psycopg.rows import dict_row

from app.core.env_files import BACKEND_DIR, EnvFileMissingError
from app.db.approval_records import PolicyEnv, validated_policy
from app.db.ddl_hook_policy import (
    BOOTSTRAP_PINNED_SEARCH_PATH,
    RLS_AUTO_ENABLE,
    ROLE_SEMANTICS_REVIEWED_MAJORS,
)
from app.db.engine import (
    MIN_TLS_VERSION,
    REQUIRED_AUTH,
    TLS_MODE,
    check_libpq_environment,
    connect_args,
)
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.guard import require_test_database
from app.db.inspection_checks import (
    Finding,
    QueryResult,
    RoleEvidence,
    Unavailable,
    apply_dispositions,
    ddl_hooks_summary,
    evaluate_approval_records,
    evaluate_dependencies,
    evaluate_event_triggers,
    evaluate_hook_roles,
    evaluate_rls_auto_enable,
    evaluate_roles,
    evaluate_session,
    evaluate_settings,
    exit_status,
    search_path_schemas,
    server_major,
)
from app.db.inspection_sql import (
    INSPECTION_QUERIES,
    Q_CONNECTIONS,
    Q_DATABASE_OWNER,
    Q_DATABASE_PRIVILEGES,
    Q_EVENT_TRIGGERS,
    Q_EXISTING_ROLES,
    Q_EXISTING_SCHEMAS,
    Q_EXTENSIONS,
    Q_FUNCTION_DEPENDENCIES,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_MEMBERSHIP_EDGES,
    Q_MEMBERSHIPS,
    Q_OVERRIDES,
    Q_POOLER_HOP_TLS,
    Q_ROLE_ATTRIBUTES,
    Q_ROLE_CAPABILITIES,
    Q_ROLE_SNAPSHOT,
    Q_SCHEMA_CREATE_PRIVILEGES,
    Q_SESSION,
    Q_SETTINGS,
    Q_SETTINGS_VISIBILITY,
    Q_SHDEPEND_BASELINE,
    RELEASE_SQL,
    ROLLBACK_TO_SQL,
    SAVEPOINT_SQL,
    SETTING_NAMES,
    SETTING_PATTERNS,
)
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, SUPABASE_API_ROLES
from app.db.settings import DatabaseSettings
from app.db.tls_probe import (
    NEGATIVE_REQUIRE_AUTH,
    ProbeMode,
    check_probe_environment,
    classify_connection_error,
    libpq_supports_require_auth,
    probe_connect_kwargs,
    scram_requirement_refused,
)
from app.db.url import build_admin_url

ONLY_TARGET: Final = "test"
SCRAM_STATUS_LINE: Final = (
    "SCRAM verifier logging: BLOCKED. This inspection cannot clear it; a separately authorized "
    "live canary is still required."
)
Command = Literal[
    "settings",
    "roles",
    "dependencies",
    "tls",
    "tls-negative",
    "tls-capability",
    "event-triggers",
    "all",
]
COMMANDS: Final[tuple[Command, ...]] = (
    "settings",
    "roles",
    "dependencies",
    "tls",
    "tls-negative",
    "tls-capability",
    "event-triggers",
    "all",
)

TLS_ONLY_COMMANDS: Final = ("tls", "tls-negative", "tls-capability")

Connect = Callable[..., Any]  # psycopg.connect-compatible
Resolve = Callable[[str, int], list[str]]


class InspectionError(RuntimeError):
    """The inspection refused or failed. Messages never contain hosts, refs or credentials."""


# ---------------------------------------------------------------- logging and connections


@contextlib.contextmanager
def _quiet_driver_logs() -> Iterator[None]:
    """Hold psycopg loggers at WARNING or above: driver text may name hosts and users."""
    loggers = [logging.getLogger("psycopg")] + [
        item
        for name, item in list(logging.root.manager.loggerDict.items())
        if isinstance(item, logging.Logger) and name.startswith("psycopg.")
    ]
    saved = [(logger, logger.level) for logger in loggers]
    for logger, level in saved:
        logger.setLevel(max(level, logging.WARNING))
    try:
        yield
    finally:
        for logger, level in saved:
            logger.setLevel(level)


def _checked_tls(
    kwargs: dict[str, Any], *, expect_ca: bool = True, require_auth: str = REQUIRED_AUTH
) -> dict[str, Any]:
    """Refuse unless the production TLS and authentication arguments are present and unweakened.

    Every authenticated connection must require SCRAM-SHA-256. Only the password-free negative
    probes pass ``require_auth=NEGATIVE_REQUIRE_AUTH`` ("none").
    """
    if require_auth not in (REQUIRED_AUTH, NEGATIVE_REQUIRE_AUTH):
        raise InspectionError("Refusing: unexpected authentication requirement")
    if kwargs.get("require_auth") != require_auth:
        raise InspectionError("Refusing: the authentication requirement is not the expected one")
    if kwargs.get("sslmode") != TLS_MODE:
        raise InspectionError("Refusing: sslmode is not verify-full")
    if kwargs.get("ssl_min_protocol_version") != MIN_TLS_VERSION:
        raise InspectionError("Refusing: minimum TLS version is not TLSv1.2")
    if kwargs.get("gssencmode") != "disable":
        raise InspectionError("Refusing: GSSAPI encryption is not disabled")
    if expect_ca and not kwargs.get("sslrootcert"):
        raise InspectionError("Refusing: no root certificate configured")
    return kwargs


def connection_kwargs(settings: DatabaseSettings, backend_dir: Path) -> dict[str, Any]:
    """psycopg.connect arguments for nexoro-test through the validated shared pooler."""
    admin = build_admin_url(settings)
    return _checked_tls(
        {
            "host": admin.host,
            "port": admin.port,
            "dbname": admin.database,
            "user": admin.username,
            "password": admin.password,
            **connect_args(settings, backend_dir),
        }
    )


class ReadOnlySession:
    """One read-only transaction on one connection. Use via ``read_only_session``."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self.info: dict[str, Any] = {}

    @property
    def ssl_in_use(self) -> bool:
        return bool(getattr(self._conn.pgconn, "ssl_in_use", False))

    def _confirm_read_only(self) -> None:
        failure: str | None = None
        try:
            with self._conn.cursor(row_factory=dict_row) as cur:
                cur.execute(Q_SESSION)
                rows = cur.fetchall()
        except psycopg.Error as exc:
            failure = exc.sqlstate or type(exc).__name__
        if failure is not None:
            raise InspectionError(f"Session check failed (sqlstate={failure})")
        if not rows or rows[0].get("read_only") != "on":
            raise InspectionError("Refusing: the transaction is not read-only")
        if rows[0].get("isolation") != "repeatable read":
            raise InspectionError("Refusing: the transaction is not REPEATABLE READ")
        self.info = dict(rows[0])

    def query(self, sql: str, params: Sequence[Any] | None = None) -> QueryResult:
        """Run one fixed SELECT inside a savepoint; a refused query becomes ``Unavailable``.

        Only the exact query constants of ``app.db.inspection_sql`` are accepted (identity, not
        equality): no other SQL text can be executed through a session.
        """
        if not any(sql is allowed for allowed in INSPECTION_QUERIES):
            raise InspectionError("Refusing: not one of the fixed inspection queries")
        failure: str | None = None
        rows: list[dict[str, Any]] = []
        with self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(SAVEPOINT_SQL)
            try:
                cur.execute(sql, params)
                rows = cur.fetchall()
            except psycopg.Error as exc:
                failure = exc.sqlstate or type(exc).__name__
            cur.execute(RELEASE_SQL if failure is None else ROLLBACK_TO_SQL)
        return Unavailable(failure) if failure is not None else rows


def _open(connect: Connect, kwargs: dict[str, Any]) -> Any:
    check_libpq_environment()
    check_probe_environment()
    failure: str | None = None
    conn = None
    try:
        conn = connect(**kwargs)
    except psycopg.Error as exc:
        failure = classify_connection_error(str(exc))
    if failure is not None:
        raise InspectionError(f"Connection failed ({failure})")
    return conn


@contextlib.contextmanager
def _read_only_on(conn: Any) -> Iterator[ReadOnlySession]:
    """On an open connection: force read-only transactions, confirm, always roll back and close."""
    try:
        conn.autocommit = False
        conn.read_only = True  # psycopg begins every transaction with BEGIN READ ONLY
        # One MVCC snapshot for every catalog SELECT of the session (M-3, R6). This does NOT make
        # server role-checking functions (pg_has_role, has_function_privilege) see the same state:
        # they read the system caches, so concurrent role changes surface as model disagreements
        # (UNKNOWN), never as agreement.
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        session = ReadOnlySession(conn)
        session._confirm_read_only()
        yield session
    finally:
        with contextlib.suppress(psycopg.Error):
            conn.rollback()
        with contextlib.suppress(psycopg.Error):
            conn.close()


@contextlib.contextmanager
def read_only_session(connect: Connect, kwargs: dict[str, Any]) -> Iterator[ReadOnlySession]:
    """Connect, force read-only transactions, confirm read-only, always roll back and close."""
    conn = _open(connect, kwargs)
    with _read_only_on(conn) as session:
        yield session


# ---------------------------------------------------------------- inspections


def inspect_settings(session: ReadOnlySession) -> list[Finding]:
    return evaluate_settings(
        session.query(Q_SETTINGS, (list(SETTING_NAMES), list(SETTING_PATTERNS))),
        session.query(Q_OVERRIDES),
        session.query(Q_EXTENSIONS),
    )


def inspect_roles(session: ReadOnlySession) -> list[Finding]:
    return evaluate_roles(
        attributes=session.query(Q_ROLE_ATTRIBUTES),
        privileges=session.query(Q_DATABASE_PRIVILEGES),
        memberships=session.query(Q_MEMBERSHIPS),
        visibility=session.query(Q_SETTINGS_VISIBILITY),
        existing_roles=session.query(Q_EXISTING_ROLES, ([*ALL_NEXORO_ROLES, *SUPABASE_API_ROLES],)),
        existing_schemas=session.query(Q_EXISTING_SCHEMAS, (list(ALL_NEXORO_SCHEMAS),)),
        connections=session.query(Q_CONNECTIONS),
        hop_tls=session.query(Q_POOLER_HOP_TLS),
    )


def inspect_dependencies(session: ReadOnlySession) -> list[Finding]:
    rows = session.query(Q_SHDEPEND_BASELINE, (list(ALL_NEXORO_ROLES),))
    return evaluate_dependencies(rows, str(session.info.get("user_name")))


def _role_name(value: object) -> str | None:
    if isinstance(value, str) and value and not value.startswith("unknown (OID="):
        return value
    return None


def inspect_event_triggers(session: ReadOnlySession, env: PolicyEnv = "test") -> list[Finding]:
    """Event triggers, their functions, ``public.rls_auto_enable`` and the owners' role authority
    (finding M-3), then the BLOCKED/OK summary.

    Role-authority queries run only for a server version whose membership semantics were reviewed;
    otherwise the dependent results are UNKNOWN. Schema privileges are read only for schemas named
    in a SECURITY DEFINER search_path. Every query is a fixed SELECT with bound parameters.
    """
    version = session.info.get("server_version_num")
    roles_reviewed = server_major(version) in ROLE_SEMANTICS_REVIEWED_MAJORS
    triggers = session.query(Q_EVENT_TRIGGERS)
    trigger_rows = [] if isinstance(triggers, Unavailable) else list(triggers)
    functions = {RLS_AUTO_ENABLE}
    owners: set[str] = set()
    for row in trigger_rows:
        schema, name = _role_name(row.get("function_schema")), _role_name(row.get("function_name"))
        if schema and name:
            functions.add((schema, name))
        owners |= {o for o in (_role_name(row.get("trigger_owner")),) if o}
    details = {f: session.query(Q_FUNCTION_DETAILS, f) for f in sorted(functions)}
    dependencies = session.query(Q_FUNCTION_DEPENDENCIES, RLS_AUTO_ENABLE)
    executors = (
        {f: session.query(Q_FUNCTION_EFFECTIVE_EXECUTE, f) for f in sorted(functions)}
        if roles_reviewed
        else {}
    )
    detail_rows = [
        row for result in details.values() if not isinstance(result, Unavailable) for row in result
    ]
    owners |= {o for o in (_role_name(row.get("owner")) for row in detail_rows) if o}
    targets = sorted(owners)
    evidence = (
        RoleEvidence(
            roles=session.query(Q_ROLE_SNAPSHOT),
            edges=session.query(Q_MEMBERSHIP_EDGES),
            database_owner=session.query(Q_DATABASE_OWNER),
            capabilities=session.query(Q_ROLE_CAPABILITIES),
        )
        if roles_reviewed
        else None
    )
    # Every hook function's own search_path (definer and invoker) and the pinned bootstrap path.
    configs = [row.get("function_config") for row in detail_rows]
    if BOOTSTRAP_PINNED_SEARCH_PATH is not None:
        configs.append([f"search_path={BOOTSTRAP_PINNED_SEARCH_PATH}"])
    schemas = sorted({name for config in configs for name in search_path_schemas(config)})
    privileges = session.query(Q_SCHEMA_CREATE_PRIVILEGES, (schemas,)) if schemas else None
    role_findings, roles = evaluate_hook_roles(evidence, version, targets)
    validated = validated_policy(env)  # M3: only approvals backed by valid DECISIONS.md records
    findings = evaluate_event_triggers(
        triggers,
        version,
        privileges,
        details,
        executors,
        roles,
        validated=validated,
    )
    findings += evaluate_rls_auto_enable(
        details[RLS_AUTO_ENABLE],
        dependencies,
        triggers,
        privileges,
        server_version_num=version,
        executors=executors.get(RLS_AUTO_ENABLE),
        roles=roles,
        validated=validated,
    )
    findings += role_findings
    findings += evaluate_approval_records(validated)
    # Per-finding dispositions (default BLOCK), judged on THESE results, before the summary.
    findings = apply_dispositions(findings, validated.dispositions)
    findings.append(ddl_hooks_summary(findings))
    return findings


def resolve_addresses(host: str, port: int) -> list[str]:
    """IP addresses for ``host`` (IPv4 first), de-duplicated. Uses the system resolver."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for family in (socket.AF_INET, socket.AF_INET6):
        for info in infos:
            address = str(info[4][0])
            if info[0] == family and address not in addresses:
                addresses.append(address)
    return addresses


_EXPECTED_REFUSAL: Final[dict[ProbeMode, str]] = {
    "wrong_host": "hostname_mismatch",
    "wrong_ca": "certificate_untrusted",
}


_CAPABILITY_LABELS: Final[dict[ProbeMode, str]] = {
    "channel_binding": "channel binding supported (channel_binding=require; V10 / DBT-T6)",
    "require_scram": "SCRAM-only authentication supported (require_auth=scram-sha-256)",
}


def _capability_probe(connect: Connect, kwargs: dict[str, Any], mode: ProbeMode) -> Finding:
    """Record whether the pooler supports an authentication hardening option; never enforce it.

    Supported: the connection succeeds and a read-only transaction is confirmed (INFO).
    Not supported: libpq refuses before sending any authentication proof or password (INFO).
    Anything else is inconclusive (ATTENTION). The raw driver message is never kept.
    """
    label = _CAPABILITY_LABELS[mode]
    check_libpq_environment()
    check_probe_environment()
    outcome = "other"
    scram_refused = False
    conn = None
    try:
        conn = connect(**kwargs)
    except psycopg.Error as exc:
        outcome = classify_connection_error(str(exc))
        scram_refused = scram_requirement_refused(str(exc))
    if conn is not None:
        with _read_only_on(conn) as session:
            over_tls = session.ssl_in_use
        if not over_tls:
            return Finding("tls", label, "ATTENTION", "connected, but not over TLS")
        return Finding("tls", label, "INFO", "yes: connected; read-only transaction confirmed")
    if mode == "channel_binding" and outcome == "channel_binding_unsupported":
        return Finding(
            "tls", label, "INFO", "no: libpq refused before sending any authentication proof"
        )
    if mode == "require_scram" and scram_refused:
        return Finding(
            "tls",
            label,
            "INFO",
            "no: the pooler requested another method; libpq refused before sending the password",
        )
    return Finding("tls", label, "ATTENTION", f"inconclusive: failed with '{outcome}'")


def _assert_password_free(kwargs: dict[str, Any]) -> None:
    """Re-verify, immediately before connecting, that a negative probe cannot send a password."""
    passfile = kwargs.get("passfile")
    if (
        "password" in kwargs
        or kwargs.get("require_auth") != NEGATIVE_REQUIRE_AUTH
        or not isinstance(passfile, str)
        or not os.path.isabs(passfile)
        or os.path.lexists(passfile)
    ):
        raise InspectionError("Refusing: a negative TLS probe must be password-free")


def _negative_probe(connect: Connect, kwargs: dict[str, Any], mode: ProbeMode) -> Finding:
    check_libpq_environment()
    check_probe_environment()
    _assert_password_free(kwargs)
    outcome = "connected"
    try:
        conn = connect(**kwargs)
    except psycopg.Error as exc:
        outcome = classify_connection_error(str(exc))
    else:
        with contextlib.suppress(psycopg.Error):
            conn.close()  # no statement is ever sent on a negative probe
    expected = _EXPECTED_REFUSAL[mode]
    label = "wrong hostname is refused" if mode == "wrong_host" else "wrong CA is refused"
    if outcome == expected:
        return Finding("tls", label, "OK", f"refused by certificate verification ({outcome})")
    if outcome == "connected":
        return Finding("tls", label, "ATTENTION", "connection SUCCEEDED: verification not enforced")
    return Finding("tls", label, "ATTENTION", f"inconclusive: failed with '{outcome}'")


def inspect_tls(
    settings: DatabaseSettings, backend_dir: Path, connect: Connect, resolve: Resolve
) -> list[Finding]:
    """DBT-T5 / B2: control succeeds; wrong hostname and wrong CA are refused.

    Every authenticated probe requires SCRAM-SHA-256 (L-3 Phase 2, from ``connect_args``), so if the
    pooler offers no SCRAM the control connection fails closed. Also records (never enforces)
    channel-binding support (V10 / DBT-T6) and, explicitly, SCRAM-only authentication support,
    each over its own verify-full connection.
    """
    admin = build_admin_url(settings)
    try:
        addresses = resolve(str(admin.host), int(admin.port or 0))
    except OSError:
        return [Finding("tls", "pooler address resolution", "ATTENTION", "DNS lookup failed")]
    addresses = [a for a in addresses if _is_ip(a)]
    if not addresses:
        return [Finding("tls", "pooler address resolution", "ATTENTION", "no address found")]
    address = addresses[0]
    findings = [Finding("tls", "pooler address resolution", "OK", f"{len(addresses)} address(es)")]

    control = _checked_tls(
        probe_connect_kwargs(settings, address, mode="control", backend_dir=backend_dir)
    )
    with read_only_session(connect, control) as session:
        findings.append(
            Finding(
                "tls",
                "control connection with the Supabase root CA",
                "OK" if session.ssl_in_use else "ATTENTION",
                "verify-full succeeded; read-only transaction confirmed",
            )
        )
    binding = _checked_tls(
        probe_connect_kwargs(settings, address, mode="channel_binding", backend_dir=backend_dir)
    )
    findings.append(_capability_probe(connect, binding, "channel_binding"))
    if not libpq_supports_require_auth():
        findings.append(
            Finding(
                "tls",
                "negative probes",
                "ATTENTION",
                "not run (nor the SCRAM-only check): the installed libpq does not support "
                "require_auth",
            )
        )
        return findings
    scram_only = _checked_tls(
        probe_connect_kwargs(settings, address, mode="require_scram", backend_dir=backend_dir)
    )
    findings.append(_capability_probe(connect, scram_only, "require_scram"))
    return findings + _negative_findings(settings, address, backend_dir, connect)


def _negative_findings(
    settings: DatabaseSettings, address: str, backend_dir: Path, connect: Connect
) -> list[Finding]:
    """The wrong-hostname and wrong-CA probes: password-free, refused before authentication."""
    findings: list[Finding] = []
    negative_modes: tuple[ProbeMode, ...] = ("wrong_host", "wrong_ca")
    with tempfile.TemporaryDirectory(prefix="nexoro-probe-") as scratch:
        missing_passfile = os.path.join(scratch, "no-pgpass.conf")  # never created
        for probe_mode in negative_modes:
            kwargs = _checked_tls(
                probe_connect_kwargs(
                    settings,
                    address,
                    mode=probe_mode,
                    backend_dir=backend_dir,
                    missing_passfile=missing_passfile,
                ),
                require_auth=NEGATIVE_REQUIRE_AUTH,
            )
            findings.append(_negative_probe(connect, kwargs, probe_mode))
    return findings


def inspect_tls_negative(
    settings: DatabaseSettings, backend_dir: Path, connect: Connect, resolve: Resolve
) -> list[Finding]:
    """DBT-T5 negative half only (``tls-negative``): no authenticated connection is ever made.

    Each probe is refused by the client's certificate verification during the TLS handshake, before
    any authentication and with no password available (``_assert_password_free``). Nothing here
    needs, or replaces, the positive control of ``inspect_tls``.
    """
    address, findings = _resolve_pooler(settings, resolve)
    if address is None:
        return findings
    if not libpq_supports_require_auth():
        findings.append(
            Finding(
                "tls",
                "negative probes",
                "ATTENTION",
                "not run: the installed libpq does not support require_auth",
            )
        )
        return findings
    return findings + _negative_findings(settings, address, backend_dir, connect)


def _resolve_pooler(
    settings: DatabaseSettings, resolve: Resolve
) -> tuple[str | None, list[Finding]]:
    """The first IP address of the pooler and the resolution finding (no address: ATTENTION)."""
    admin = build_admin_url(settings)
    try:
        addresses = resolve(str(admin.host), int(admin.port or 0))
    except OSError:
        return None, [Finding("tls", "pooler address resolution", "ATTENTION", "DNS lookup failed")]
    addresses = [a for a in addresses if _is_ip(a)]
    if not addresses:
        return None, [Finding("tls", "pooler address resolution", "ATTENTION", "no address found")]
    return addresses[0], [
        Finding("tls", "pooler address resolution", "OK", f"{len(addresses)} address(es)")
    ]


def inspect_tls_capability(
    settings: DatabaseSettings, backend_dir: Path, connect: Connect, resolve: Resolve
) -> list[Finding]:
    """DBT-T6 with ONE authenticated login (``tls-capability``), also the DBT-T5 positive control.

    ``inspect_tls`` logs in twice with identical enforced arguments (the control and the SCRAM-only
    probe both carry ``require_auth=scram-sha-256`` and ``verify-full``). One successful SCRAM-only
    connection already shows both, so this runs the channel-binding probe (refused by libpq before
    any proof is sent when unsupported: no login) and a single SCRAM-only probe. A connection
    without TLS is ATTENTION. Nothing is enforced or changed.
    """
    address, findings = _resolve_pooler(settings, resolve)
    if address is None:
        return findings
    binding = _checked_tls(
        probe_connect_kwargs(settings, address, mode="channel_binding", backend_dir=backend_dir)
    )
    binding_result = _capability_probe(connect, binding, "channel_binding")
    findings.append(binding_result)
    scram_label = _CAPABILITY_LABELS["require_scram"]
    if binding_result.detail.startswith("yes"):
        # The channel-binding login already carried require_auth=scram-sha-256 over verify-full
        # (``_checked_tls``), so a second login would add nothing: at most ONE login in total.
        findings.append(
            Finding(
                "tls",
                scram_label,
                "INFO",
                "yes: the channel-binding connection (same login) also required SCRAM",
            )
        )
        return findings
    if not libpq_supports_require_auth():
        findings.append(
            Finding(
                "tls",
                scram_label,
                "ATTENTION",
                "not run: the installed libpq does not support require_auth",
            )
        )
        return findings
    scram_only = _checked_tls(
        probe_connect_kwargs(settings, address, mode="require_scram", backend_dir=backend_dir)
    )
    findings.append(_capability_probe(connect, scram_only, "require_scram"))
    return findings


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def run(
    command: Command,
    *,
    backend_dir: Path | None = None,
    connect: Connect | None = None,
    resolve: Resolve | None = None,
) -> list[Finding]:
    """Run one inspection against nexoro-test. There is no parameter that selects another target."""
    if command not in COMMANDS:
        raise InspectionError("Unknown inspection command")
    check_probe_environment()  # before configuration is read or any connection is opened
    bdir = backend_dir or BACKEND_DIR
    settings = require_test_database(bdir)  # Part C guard: nexoro-test or refusal
    connect_fn = connect or psycopg.connect
    findings: list[Finding] = []
    failure: str | None = None
    try:
        with _quiet_driver_logs():
            if command not in TLS_ONLY_COMMANDS:  # these open no database session of their own
                with read_only_session(connect_fn, connection_kwargs(settings, bdir)) as session:
                    findings += evaluate_session(session.info, session.ssl_in_use)
                    if command in ("settings", "all"):
                        findings += inspect_settings(session)
                    if command in ("roles", "all"):
                        findings += inspect_roles(session)
                    if command in ("dependencies", "all"):
                        findings += inspect_dependencies(session)
                    if command in ("event-triggers", "all"):
                        findings += inspect_event_triggers(session)
            if command in ("tls", "all"):
                findings += inspect_tls(settings, bdir, connect_fn, resolve or resolve_addresses)
            if command == "tls-negative":
                findings += inspect_tls_negative(
                    settings, bdir, connect_fn, resolve or resolve_addresses
                )
            if command == "tls-capability":
                findings += inspect_tls_capability(
                    settings, bdir, connect_fn, resolve or resolve_addresses
                )
    except psycopg.Error as exc:
        failure = exc.sqlstate or type(exc).__name__
    if failure is not None:
        raise InspectionError(f"Inspection failed ({failure}); the transaction was rolled back")
    return findings


# ---------------------------------------------------------------- command line


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.db.inspection",
        description="Stage 1.2b read-only inspection of nexoro-test.",
        allow_abbrev=False,
    )
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument(
        "--env",
        required=True,
        choices=(ONLY_TARGET,),
        help="Target project. Only 'test' (nexoro-test) is accepted.",
    )
    return parser


def format_finding(finding: Finding) -> str:
    detail = f" - {finding.detail}" if finding.detail else ""
    return f"[{finding.status}] {finding.section}: {finding.name}{detail}"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)  # exits with status 2 on any other target or command
    if args.env != ONLY_TARGET:  # defence in depth; argparse already restricts the choice
        print("ERROR: Refusing: only --env test is accepted")
        return 2
    try:
        findings = run(cast(Command, args.command))
    except (
        InspectionError,
        DatabaseConfigError,
        TestIsolationError,
        EnvFileMissingError,
    ) as exc:
        print(f"ERROR: {exc}")
        print(SCRAM_STATUS_LINE)
        return 2
    for finding in findings:
        print(format_finding(finding))
    code = exit_status(findings)
    print(f"Inspection of nexoro-test finished: {'no' if code == 0 else 'some'} items need review.")
    print(SCRAM_STATUS_LINE)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
