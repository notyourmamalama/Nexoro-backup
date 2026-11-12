"""LIVE Stage 1.2b checks against nexoro-test. Marked ``db``: skipped unless ``--run-db`` is given.

Running these requires separate director authorization. ``--run-db`` first runs the Part C guard
(conftest), and every test also requests the guarded ``test_database_settings`` fixture, which
fails outright if the ``db`` marker or ``--run-db`` is missing.

What they do, all against nexoro-test only, all through ``app.db.inspection`` (fixed read-only
SELECTs inside ``BEGIN READ ONLY``, always rolled back):
- the read-only inspections (settings, roles, dependencies);
- DBT-T5 / B2: the control connection succeeds; wrong hostname and wrong CA are refused, and the
  negative probes are password-free (``require_auth=none``, nonexistent ``passfile``);
- V10 / DBT-T6 and L-3: channel-binding and SCRAM-only support are recorded (never enforced);
- the full CLI output contains no credential, project ref, host or IP address;
- M-3: the event-trigger / ``public.rls_auto_enable`` inspection completes and stays BLOCKED
  (approvals are empty by policy; definitions are reported only as SHA-256 fingerprints).

Removed (Stage 1.2b security review, finding M5): an earlier version attempted ``CREATE TEMP TABLE``
inside the read-only transaction to prove the server rejects writes. It was removed and is not
replaced by any other write attempt, because:
- it was a deliberate change attempt in a stage whose rule is that nothing is changed;
- its DDL text would reach the server log (``log_statement=ddl`` logs a statement when it is
  received, even if it is then rejected) and any DDL audit class;
- it added only marginal assurance: every inspection session already proves the server considers
  the transaction read-only (``transaction_read_only = on``, checked before any inspection query),
  and PostgreSQL's rejection of writes in a read-only transaction is documented core behaviour;
- had read-only mode ever been broken, it would really have created an object (session-local and
  rolled back, but still a change).

No secret value is ever held in a test function's locals or passed to ``assert``: secret
comparison happens inside a helper that returns only a count (finding H1).
"""

import contextlib
import io
from urllib.parse import unquote, urlsplit

import pytest

from app.core.env_files import read_env_file
from app.db.inspection import main, run
from app.db.inspection_checks import Finding
from app.db.settings import DatabaseSettings
from tests.synthetic import count_sensitive_patterns

pytestmark = pytest.mark.db


def _status(findings: list[Finding], name: str) -> str:
    return str(next(f.status for f in findings if f.name == name))


def _run_cli_and_count_sensitive_values() -> tuple[int, int]:
    """Run the CLI; return (exit code, number of sensitive values found in its output).

    Only integers leave this function, so pytest's assertion introspection and ``--showlocals``
    of the calling test can never display a secret.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(["all", "--env", "test"])
    values = read_env_file("test")
    parsed = urlsplit(values.get("DATABASE_ADMIN_URL", ""))
    candidates = (
        values.get("SUPABASE_PROJECT_REF", ""),
        values.get("NEXORO_APP_DB_PASSWORD", ""),
        values.get("TENANT_CONTEXT_KEY", ""),
        values.get("SUPABASE_PUBLISHABLE_KEY", ""),
        parsed.password or "",
        unquote(parsed.password or ""),
        parsed.hostname or "",
    )
    output = buffer.getvalue()
    count = sum(1 for value in set(candidates) if len(value) >= 6 and value in output)
    # Shapes that must never appear at all (L-6): IP addresses, pooler usernames, hosts, URLs.
    count += count_sensitive_patterns(output)
    return code, count


def test_live_session_is_read_only_postgres_over_tls(
    test_database_settings: DatabaseSettings,
) -> None:
    findings = run("roles")
    for name in (
        "transaction is read-only",
        "connected as postgres",
        "client connection uses TLS (verify-full, TLSv1.2+)",
    ):
        assert _status(findings, name) == "OK", name


def test_live_settings_inspection_completes_and_stays_blocked(
    test_database_settings: DatabaseSettings,
) -> None:
    findings = run("settings")
    overall = next(f for f in findings if f.section == "scram-logging" and f.name == "overall")
    assert overall.detail.startswith("BLOCKED")


def test_live_no_nexoro_role_or_dependency_exists_before_bootstrap(
    test_database_settings: DatabaseSettings,
) -> None:
    roles = run("roles")
    assert _status(roles, "no Nexoro role exists yet") == "OK"
    assert _status(roles, "no Nexoro schema exists yet") == "OK"
    dependencies = run("dependencies")
    assert _status(dependencies, "no Nexoro role has shared dependencies") == "OK"


def test_live_tls_control_succeeds_and_wrong_host_and_ca_are_refused(
    test_database_settings: DatabaseSettings,
) -> None:
    statuses = {f.name: f.status for f in run("tls")}
    for name in (
        "pooler address resolution",
        "control connection with the Supabase root CA",
        "wrong hostname is refused",
        "wrong CA is refused",
    ):
        assert statuses[name] == "OK", name
    # Capability checks are recorded either way (supported or not); only inconclusive fails.
    for name in (
        "channel binding supported (channel_binding=require; V10 / DBT-T6)",
        "SCRAM-only authentication supported (require_auth=scram-sha-256)",
    ):
        assert statuses[name] == "INFO", name


def test_live_event_trigger_inspection_completes_and_stays_blocked(
    test_database_settings: DatabaseSettings,
) -> None:
    findings = run("event-triggers")
    assert _status(findings, "transaction is read-only") == "OK"
    assert _status(findings, "server version") == "OK"
    assert "event triggers" in {f.name for f in findings}
    summary = next(f for f in findings if f.section == "ddl-hooks")
    assert summary.status != "OK"
    assert summary.detail.startswith("BLOCKED")


def test_live_cli_output_contains_no_secrets(test_database_settings: DatabaseSettings) -> None:
    code, sensitive_count = _run_cli_and_count_sensitive_values()
    assert code in (0, 1)
    assert sensitive_count == 0, "sensitive value(s) found in CLI output (values not shown)"
