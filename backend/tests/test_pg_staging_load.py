# ruff: noqa: E501, F811
"""The S8-T08 load tool end to end on a throwaway PostgreSQL: the real API, real worker processes that find
their clients in the database, and the tool's own verdict. Both runs, one worker then two."""

import json
import time
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from tests.pg_support import Cluster, Member, rows
from tests.test_pg_admin_tenant import Staff
from tests.test_pg_integration import Stack
from tests.test_pg_staging_workflow import Api, api, cluster, stack, workers  # noqa: F401
from tools import staging_load as load
from tools.staging_smoke import SmokeError

pytestmark = pytest.mark.pgreal


def test_both_runs_pass_and_a_misplaced_note_or_missing_worker_fails(
    stack: Stack,
    cluster: Cluster,
    api: Api,
    workers: Any,
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff = Staff(cluster)
    headers = api.auth(Member(staff.user, staff.user, "owner"))

    def call(base: str, method: str, path: str, token: str, body: Any = None) -> tuple[int, Any]:
        reply = api.client.request(method, path, headers=headers, json=body)
        return reply.status_code, reply.json() if reply.content else None

    state = tmp_path / "state.json"
    clients = load.ensure_clients("", "t", str(staff.user), call, state)
    assert load.ensure_clients("", "t", str(staff.user), call, state) == clients  # never made twice
    assert len({c["tenant"] for c in clients}) == load.CLIENTS

    monkeypatch.setenv("NEXORO_DISPATCH_SOURCE", "database")
    anyone = Member(staff.user, staff.user, "member")  # replaced by the database source
    workers(anyone, "load-1", 0)
    with cluster.admin(autocommit=True) as conn, cluster.admin(autocommit=True) as reader:
        reader.read_only = True  # as ``connect`` sets it
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            load._read(reader, "DELETE FROM nexoro.memories RETURNING id")
        for run, count in (("A", 1), ("B", 2)):
            if count == 2:
                workers(anyone, "load-2", 0)
                time.sleep(4)  # both processes are up before the work arrives
            load.queue_tasks("", "t", run, clients, call)
            most = load.watch(reader, run, poll=0.2, stall=60)
            assert load.judge(reader, run, clients, count, most), capsys.readouterr().out
        assert not load.judge(reader, "B", clients, 3, 0)  # a worker that did nothing is noticed

        # one note under another client: the verdict must change
        conn.execute(
            "UPDATE nexoro.memories SET content = replace(content, 'load A c1 t1 n1', 'load A c2 t1 n1') WHERE content LIKE '%load A c1 t1 n1%'"
        )
        assert not load.judge(reader, "A", clients, 1, 0)
        assert "[FAIL] each note once, in its own client" in capsys.readouterr().out
    assert rows(
        cluster, "SELECT count(*) FROM nexoro.usage_records WHERE category LIKE '%%token%%'"
    ) == [(0,)]

    load.suspend("", "t", json.loads(state.read_text()), call)
    assert rows(
        cluster,
        "SELECT DISTINCT status FROM nexoro.tenants WHERE id = ANY(%s::uuid[])",
        [[c["tenant"] for c in clients]],
    ) == [("suspended",)]


def test_a_failed_creation_stops_the_tool(tmp_path: Path) -> None:
    with pytest.raises(SmokeError, match="create a test client"):
        load.ensure_clients("", "t", "u", lambda *a: (403, None), tmp_path / "s.json")
    assert not (tmp_path / "s.json").exists()


def test_the_admin_signs_in_with_password_and_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "admin@example.test")
    monkeypatch.setattr(load, "getpass", lambda ask: "123456" if "code" in ask else "x")
    factors: list[dict[str, str]] = []

    def post(url: str, **sent: Any) -> httpx.Response:
        if url.endswith("/challenge"):
            return httpx.Response(200, json={"id": "c-1"})
        if url.endswith("/factors/f-1/verify"):
            right = sent["json"] == {"challenge_id": "c-1", "code": "123456"}
            return httpx.Response(200 if right else 422, json={"access_token": "both-steps"})
        user = {"id": "u-1", "factors": factors}
        return httpx.Response(200, json={"access_token": "password-only", "user": user})

    with pytest.raises(SmokeError, match="no sign-in code yet"):
        load.sign_in(post)
    factors.append({"id": "f-1", "status": "verified"})
    assert load.sign_in(post) == ("both-steps", "u-1")
    monkeypatch.setattr(load, "getpass", lambda _: "000000")
    with pytest.raises(SmokeError, match="code refused"):
        load.sign_in(post)
