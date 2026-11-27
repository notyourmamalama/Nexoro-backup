# ruff: noqa: F811, E501
"""Staging support of the signing-key tool, offline: its own file, the staging guard, no fallback, no shared
key, no secret in any output. Synthetic files in a temp folder; nothing connects."""

import base64
import secrets
from pathlib import Path
from typing import Any

import pytest

from app.core.env_files import env_file_path, read_env_file
from app.db import context_keys
from app.db.bootstrap import BootstrapError
from app.db.errors import DatabaseConfigError, StagingIsolationError
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE, load_context_key
from tests.synthetic import TEST_REF, admin_url, write_env
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    _hook_gate_passes,
    _no_network,
    backend_dir,
)
from tests.test_context_keys import ENVIRON, SECRET_B64, SECRET_HEX, _answers, _engine
from tests.test_staging_guard import (  # noqa: F401 - fixtures and helpers shared with that module
    STAGING_REF,
    digests,
    never_built,
    staged,
    staging_values,
)


def staging_has_key(folder: Path, kid: str = "stg-1", secret: str = SECRET_B64) -> None:
    path = env_file_path("staging", folder)
    path.write_text(
        path.read_text(encoding="utf-8") + f"{KEY_ID_VARIABLE}={kid}\n{KEY_VARIABLE}={secret}\n",
        encoding="utf-8",
    )


def other_secret() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


# ---------------------------------------------------------------- selection


@pytest.mark.parametrize("env", ["dev", "development", "production", "prod", "Staging", ""])
def test_only_test_and_staging_can_be_named(env: str) -> None:
    for argv in (
        ["load", "--env", env, "--confirm-ref", "r"],
        ["generate", "--env", env],
        ["render", "load", "--env", env, "--kid", "k"],
    ):
        with pytest.raises(SystemExit):
            context_keys._parser().parse_args(argv)
    assert context_keys._parser().parse_args(["generate", "--env", "staging"]).env == "staging"


def test_the_environment_must_be_named() -> None:
    with pytest.raises(SystemExit):
        context_keys._parser().parse_args(["generate"])


# ---------------------------------------------------------------- generate


def test_generate_for_staging_writes_only_into_the_staging_file(
    staged: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = digests(staged)
    monkeypatch.setattr(context_keys, "BACKEND_DIR", staged)
    kid = context_keys.generate(backend_dir=staged, env="staging")
    after = digests(staged)
    assert kid.startswith("staging-")
    assert {n for n in after if after[n] != before.get(n)} == {
        ".env.staging"
    }  # test and dev files untouched
    stored = read_env_file("staging", staged, (KEY_ID_VARIABLE, KEY_VARIABLE))
    key = load_context_key(stored)
    assert key is not None and key.kid == kid and len(key.secret) == 32
    with pytest.raises(DatabaseConfigError, match="already in backend/.env.staging"):
        context_keys.generate(backend_dir=staged, env="staging")  # never overwritten or duplicated
    assert capsys.readouterr().out == ""


def test_generate_through_the_cli_prints_the_key_id_and_never_the_secret(
    staged: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(context_keys, "BACKEND_DIR", staged)
    assert context_keys.main(["generate", "--env", "staging"]) == 0
    out = capsys.readouterr().out
    secret = read_env_file("staging", staged, (KEY_VARIABLE,))[KEY_VARIABLE]
    assert secret not in out and ".env.staging" in out and "not shown" in out


def test_generate_for_staging_without_a_staging_file_never_writes_the_test_file(
    backend_dir: Path,
) -> None:
    before = digests(backend_dir)
    with pytest.raises(DatabaseConfigError, match="missing"):
        context_keys.generate(backend_dir=backend_dir, env="staging")
    assert digests(backend_dir) == before


def test_generate_for_staging_refuses_a_file_that_is_not_an_isolated_staging_file(
    staged: Path,
) -> None:
    write_env(staged / ".env.staging", staging_values(ENVIRONMENT="test"))
    before = digests(staged)
    with pytest.raises(DatabaseConfigError, match="ENVIRONMENT"):
        context_keys.generate(backend_dir=staged, env="staging")
    write_env(
        staged / ".env.staging",
        staging_values(
            SUPABASE_PROJECT_REF=TEST_REF,
            DATABASE_ADMIN_URL=admin_url(ref=TEST_REF),
        ),
    )
    with pytest.raises(DatabaseConfigError):
        context_keys.generate(
            backend_dir=staged, env="staging"
        )  # the declared ref equals the test ref
    assert {n for n in digests(staged) if digests(staged)[n] != before[n]} == {
        ".env.staging"
    }  # only the file we rewrote


def test_a_duplicated_key_name_in_the_staging_file_is_ambiguous_and_refused(staged: Path) -> None:
    staging_has_key(staged)
    staging_has_key(staged, kid="stg-2", secret=other_secret())
    with pytest.raises(DatabaseConfigError, match="more than once"):
        context_keys.generate(backend_dir=staged, env="staging")


# ---------------------------------------------------------------- load / retire / revoke


def test_load_for_staging_uses_the_staging_project_and_its_own_key_only(staged: Path) -> None:
    seen: list[Any] = []
    conn = FakeConn(_answers())

    def factory(settings: Any, *a: Any, **k: Any) -> Any:
        seen.append(settings)
        return _engine(conn)(settings, *a, **k)

    returned = context_keys.load(
        ENVIRON, confirm_ref=STAGING_REF, backend_dir=staged, engine_factory=factory, env="staging"
    )
    assert returned == "k-2026-11" and [s.supabase_project_ref for s in seen] == [STAGING_REF]
    insert = next(p for sql, p in conn.executed if sql == context_keys.INSERT_KEY)
    assert insert == ("k-2026-11", SECRET_HEX)  # the secret only as a bound parameter


def test_load_through_the_cli_reads_the_staging_file_not_the_test_file(
    staged: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    test_secret = other_secret()
    path = env_file_path("test", staged)
    path.write_text(
        path.read_text(encoding="utf-8")
        + f"{KEY_ID_VARIABLE}=test-key\n{KEY_VARIABLE}={test_secret}\n",
        encoding="utf-8",
    )
    staging_has_key(staged, kid="stg-key")
    seen: dict[str, Any] = {}

    def fake_load(environ: Any, **kwargs: Any) -> str:
        seen["environ"], seen["kwargs"] = dict(environ), kwargs
        return "stg-key"

    monkeypatch.setattr(context_keys, "BACKEND_DIR", staged)
    monkeypatch.setattr(context_keys, "load", fake_load)
    assert context_keys.main(["load", "--env", "staging", "--confirm-ref", STAGING_REF]) == 0
    out = capsys.readouterr().out
    assert seen["environ"] == {
        KEY_ID_VARIABLE: "stg-key",
        KEY_VARIABLE: SECRET_B64,
    }  # not the test file's pair
    assert seen["kwargs"]["env"] == "staging" and "staging" in out
    assert SECRET_B64 not in out and test_secret not in out and SECRET_HEX not in out


def test_a_missing_staging_key_is_never_taken_from_the_test_file(
    staged: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = env_file_path("test", staged)
    path.write_text(
        path.read_text(encoding="utf-8")
        + f"{KEY_ID_VARIABLE}=test-key\n{KEY_VARIABLE}={SECRET_B64}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(context_keys, "BACKEND_DIR", staged)
    assert context_keys.main(["load", "--env", "staging", "--confirm-ref", STAGING_REF]) == 2
    out = capsys.readouterr().out
    assert KEY_VARIABLE in out and SECRET_B64 not in out  # names the variables, never a value


@pytest.mark.parametrize("label", ["test", "dev", "production"])
def test_a_staging_key_equal_to_another_environments_key_is_refused_before_any_engine(
    staged: Path, label: str
) -> None:
    holder = {
        "test": staged / ".env.test",
        "dev": staged / ".env",
        "production": staged / ".env.production",
    }[label]
    if label == "production":
        write_env(
            holder,
            staging_values(
                ENVIRONMENT="production",
                SUPABASE_PROJECT_REF="prodrefdddddddddddddd",
                DATABASE_ADMIN_URL=staging_values()["DATABASE_ADMIN_URL"].replace(
                    STAGING_REF, "prodrefdddddddddddddd"
                ),
            ),
        )
    holder.write_text(
        holder.read_text(encoding="utf-8")
        + f"{KEY_ID_VARIABLE}=other\n{KEY_VARIABLE}={SECRET_B64}\n",
        encoding="utf-8",
    )
    with pytest.raises(DatabaseConfigError, match=f"same as the {label} key") as refused:
        context_keys.load(
            ENVIRON,
            confirm_ref=STAGING_REF,
            backend_dir=staged,
            engine_factory=never_built,
            env="staging",
        )
    assert SECRET_B64 not in str(refused.value) and SECRET_HEX not in str(refused.value)


@pytest.mark.parametrize("ref", [None, "", TEST_REF, STAGING_REF.upper()])
def test_a_wrong_confirmation_is_refused_before_any_engine(staged: Path, ref: str | None) -> None:
    with pytest.raises(BootstrapError, match="confirm-ref"):
        context_keys.load(
            ENVIRON, confirm_ref=ref, backend_dir=staged, engine_factory=never_built, env="staging"
        )
    for call in (context_keys.retire, context_keys.revoke):
        with pytest.raises(BootstrapError, match="confirm-ref"):
            call(
                "k-1",
                confirm_ref=ref,
                backend_dir=staged,
                engine_factory=never_built,
                env="staging",
            )


def test_staging_without_its_file_refuses_every_command_and_never_uses_the_test_project(
    backend_dir: Path,
) -> None:
    for call in (
        lambda: context_keys.load(
            ENVIRON,
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=never_built,
            env="staging",
        ),
        lambda: context_keys.retire(
            "k-1",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=never_built,
            env="staging",
        ),
        lambda: context_keys.revoke(
            "k-1",
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=never_built,
            env="staging",
        ),
    ):
        with pytest.raises(StagingIsolationError, match="missing"):
            call()


def test_an_unknown_environment_value_never_falls_through_to_test(staged: Path) -> None:
    bad: Any = "Staging"
    with pytest.raises(BootstrapError, match="'test' or 'staging'"):
        context_keys.load(
            ENVIRON, confirm_ref=TEST_REF, backend_dir=staged, engine_factory=never_built, env=bad
        )
    with pytest.raises(DatabaseConfigError, match="'test' or 'staging'"):
        context_keys.generate(backend_dir=staged, env=bad)


def test_render_for_staging_reads_nothing_and_shows_no_secret(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, SECRET_B64)
    assert context_keys.main(["render", "load", "--env", "staging", "--kid", "k-1"]) == 0
    out = capsys.readouterr().out
    assert SECRET_B64 not in out and SECRET_HEX not in out and "[REDACTED]" in out


# ---------------------------------------------------------------- the dispatcher's own key


def test_the_dispatcher_key_has_its_own_variables_and_is_selected_explicitly() -> None:
    parser = context_keys._parser()
    assert parser.parse_args(["generate", "--env", "staging"]).key == "api"  # the default
    assert (
        parser.parse_args(
            ["load", "--env", "staging", "--confirm-ref", "r", "--key", "dispatcher"]
        ).key
        == "dispatcher"
    )
    for argv in (
        ["generate", "--env", "staging", "--key", "worker"],
        ["retire", "--env", "staging", "--confirm-ref", "r", "--kid", "k", "--key", "api"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)  # no other name, and retire/revoke name a key id instead


def test_generate_writes_the_dispatcher_pair_beside_the_api_pair_with_a_different_secret(
    staged: Path,
) -> None:
    api_kid = context_keys.generate(backend_dir=staged, env="staging")
    kid = context_keys.generate(backend_dir=staged, env="staging", which="dispatcher")
    assert kid.startswith("staging-dispatcher-") and kid != api_kid
    values = read_env_file(
        "staging",
        staged,
        (KEY_ID_VARIABLE, KEY_VARIABLE, "NEXORO_DISPATCHER_KEY_ID", "NEXORO_DISPATCHER_KEY"),
    )
    assert values[KEY_ID_VARIABLE] == api_kid and values["NEXORO_DISPATCHER_KEY_ID"] == kid
    assert values[KEY_VARIABLE] != values["NEXORO_DISPATCHER_KEY"]
    assert load_context_key(values, "NEXORO_DISPATCHER_KEY_ID", "NEXORO_DISPATCHER_KEY") is not None
    with pytest.raises(DatabaseConfigError, match="NEXORO_DISPATCHER_KEY_ID"):
        context_keys.generate(backend_dir=staged, env="staging", which="dispatcher")  # once only


def test_load_for_the_dispatcher_reads_only_its_own_pair_and_never_the_api_pair(
    staged: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    context_keys.generate(backend_dir=staged, env="staging")
    context_keys.generate(backend_dir=staged, env="staging", which="dispatcher")
    seen: dict[str, Any] = {}

    def fake_load(environ: Any, **kwargs: Any) -> str:
        seen["environ"], seen["kwargs"] = dict(environ), kwargs
        return "staging-dispatcher-x"

    monkeypatch.setattr(context_keys, "BACKEND_DIR", staged)
    monkeypatch.setattr(context_keys, "load", fake_load)
    assert (
        context_keys.main(
            ["load", "--env", "staging", "--confirm-ref", STAGING_REF, "--key", "dispatcher"]
        )
        == 0
    )
    assert set(seen["environ"]) == {
        "NEXORO_DISPATCHER_KEY_ID",
        "NEXORO_DISPATCHER_KEY",
    }  # not the API pair
    assert seen["kwargs"]["which"] == "dispatcher" and seen["kwargs"]["env"] == "staging"
    stored = read_env_file("staging", staged, ("NEXORO_DISPATCHER_KEY",))["NEXORO_DISPATCHER_KEY"]
    assert stored not in capsys.readouterr().out


def test_the_dispatcher_and_api_keys_of_one_environment_may_never_share_a_secret(
    staged: Path,
) -> None:
    staging_has_key(staged, kid="stg-api", secret=SECRET_B64)  # the API pair
    path = env_file_path("staging", staged)
    path.write_text(
        path.read_text(encoding="utf-8")
        + f"NEXORO_DISPATCHER_KEY_ID=stg-disp\nNEXORO_DISPATCHER_KEY={SECRET_B64}\n",
        encoding="utf-8",
    )  # the same secret
    environ = {"NEXORO_DISPATCHER_KEY_ID": "stg-disp", "NEXORO_DISPATCHER_KEY": SECRET_B64}
    with pytest.raises(DatabaseConfigError, match="same as the other staging") as refused:
        context_keys.load(
            environ,
            confirm_ref=STAGING_REF,
            backend_dir=staged,
            engine_factory=never_built,
            env="staging",
            which="dispatcher",
        )
    assert SECRET_B64 not in str(refused.value)
    with pytest.raises(DatabaseConfigError, match="same as the other staging"):
        context_keys.load(
            ENVIRON,
            confirm_ref=STAGING_REF,
            backend_dir=staged,
            engine_factory=never_built,
            env="staging",
            which="api",
        )


def test_loading_the_dispatcher_key_through_the_manager_uses_the_staging_project_and_a_bound_secret(
    staged: Path,
) -> None:
    other = other_secret()
    conn = FakeConn(_answers())
    environ = {"NEXORO_DISPATCHER_KEY_ID": "stg-disp", "NEXORO_DISPATCHER_KEY": other}
    kid = context_keys.load(
        environ,
        confirm_ref=STAGING_REF,
        backend_dir=staged,
        engine_factory=_engine(conn),
        env="staging",
        which="dispatcher",
    )
    assert kid == "stg-disp"
    insert = next(p for sql, p in conn.executed if sql == context_keys.INSERT_KEY)
    assert (
        insert[0] == "stg-disp" and other not in str(insert) and len(insert[1]) == 64
    )  # hex of 32 bytes, as a parameter
