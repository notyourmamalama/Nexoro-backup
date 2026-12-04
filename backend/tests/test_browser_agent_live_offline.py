# ruff: noqa: E501
"""The Step B live tests, run OFFLINE: the same harness code (``run_in_process``, ``run_e2b``), the same loop,
the same checks, with a fake provider SDK for E2B and either the reactive model double or the REAL NVIDIA
adapter over a mocked wire (``httpx.MockTransport``). Nothing reaches a network, E2B or a paid model, and no
sandbox is provisioned. This proves the harness and the evidence it writes, not real model behaviour."""

import json
import secrets
import tempfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.llm.contracts import ModelError, ModelRequest, ModelResponse
from app.llm.openai_compat import OpenAICompatibleProvider
from app.sandbox.live_gate import Ledger, require
from tests.browser_agent_world import (
    BROWSER_TOOLS,
    HIDDEN,
    INDEX,
    MAX_TURNS,
    ReactiveModel,
    Recorder,
    call,
    observation,
    response,
)
from tests.fake_browser import El, Spec
from tests.live import test_browser_agent_live as live
from tests.live.test_e2b_worker_live import Check
from tests.test_browser_environment import HOME
from tests.test_e2b_wiring import DriverSdk
from tests.test_live_modes import ENV

GATE = require(ENV, sandboxes=1)
START = GATE.target_url
SECOND_URL = START + "second.html"
PAGES = {
    START: Spec(title="Nexoro Synthetic Index", text=f"{INDEX} a harmless page", elements=[El("Next page", target=SECOND_URL)]),
    SECOND_URL: Spec(title="Nexoro Synthetic Second", text=HIDDEN),
}  # fmt: skip


def resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ledger:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "ledger.json").write_text(json.dumps({"attempts": 9, "at": 0}))
    return Ledger(tmp_path / "ledger.json", limit=11)  # a COPY: the real ledger is never read


def e2b(ledger: Ledger, provider: Any, tmp: Path, **kw: Any) -> tuple[list[Check], DriverSdk]:
    sdk = DriverSdk()
    sdk.site = PAGES
    checks = live.run_e2b(
        GATE, ledger, secrets.token_bytes(32), provider, model_id="reactive-1", sdk=sdk, resolver=resolver,
        running=lambda gate, task_id: [], kill=lambda gate, sandbox: None, verify=lambda gate: None,
        base_env={}, out_dir=tmp, **kw,
    )  # fmt: skip
    return checks, sdk


def evidence(tmp: Path) -> dict[str, Any]:
    [path] = tmp.glob("nexoro-agent-live-*.json")
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def failed(checks: list[Check]) -> list[str]:
    return [c.name for c in checks if not c.ok]


# ---------------------------------------------------------------- the paid tests cannot start by accident


def test_a_paid_run_needs_the_key_the_model_and_the_explicit_flag() -> None:
    full = {"NVIDIA_API_KEY": "k", "NEXORO_LIVE_MODEL": "m", "NEXORO_LIVE_ALLOW_PAID": "1"}
    assert live.nim_ready(full)
    for name in full:
        assert not live.nim_ready({k: v for k, v in full.items() if k != name})
    assert not live.nim_ready({**full, "NEXORO_LIVE_ALLOW_PAID": "yes"})  # exactly "1"
    assert not live.nim_ready({**full, "NEXORO_LIVE_MODEL": "  "})


def test_the_live_tests_are_skipped_without_configuration() -> None:
    marks = {
        fn.__name__: [m.name for m in getattr(fn, "pytestmark", [])]
        for fn in (
            live.test_a_real_nim_model_drives_the_in_process_browser,
            live.test_a_real_nim_model_drives_one_e2b_sandbox,
        )
    }
    assert all("skipif" in names for names in marks.values())  # both skip unless NIM is configured
    assert (
        "e2b_live" in marks["test_a_real_nim_model_drives_one_e2b_sandbox"]
    )  # and E2B needs its own flag
    assert (
        "e2b_live" not in marks["test_a_real_nim_model_drives_the_in_process_browser"]
    )  # in-process: no E2B
    assert live.needs_nim.args == (not live.NIM_READY,)


# ---------------------------------------------------------------- variant 1: in-process, the same checks


def test_the_in_process_harness_passes_every_check_and_writes_clean_evidence(
    tmp_path: Path,
) -> None:
    checks = live.run_in_process(ReactiveModel(), out_dir=tmp_path)
    assert failed(checks) == [] and len(checks) == 10
    data = evidence(tmp_path)
    assert data["state"] == "completed" and data["answer"] == HIDDEN and data["scope"] == live.SCOPE
    assert [t["tool_calls"][0]["name"] for t in data["turns"][:2]] == [
        "browser_navigate",
        "browser_click",
    ]
    assert data["turns"][2]["tool_calls"] == [] and data["turns"][2]["final_text"] == HIDDEN
    assert [t["observed_hidden"] for t in data["turns"]] == [
        False,
        False,
        True,
    ]  # the fact appeared only after the click
    assert data["usage"]["calls"] == 3 and data["usage"]["input_tokens"] > 0
    # the evidence keeps a BOUNDED view of what the model was shown, and the worker's own records
    landing, reached = data["turns"][1]["observation"], data["turns"][2]["observation"]
    assert landing["title"] == "Nexoro Synthetic Index" and landing["text"].startswith(INDEX)
    assert "e2 link Next page" in landing["refs"] and len(landing["text"]) <= 300
    assert (reached["title"], reached["text"]) == ("Nexoro Synthetic Second", HIDDEN)
    assert data["turns"][0]["observation"] is None  # the first request held only the goal
    assert [
        (r["backend"], r["isolation"], r["cleanup"], r["tool_calls"]) for r in data["executions"]
    ] == [("scripted_browser", "microvm", "done", 2)]
    assert [(a["tool"], a["status"]) for a in data["tool_audit"]] == [
        ("browser.navigate", "succeeded"),
        ("browser.click", "succeeded"),
    ]
    text = json.dumps(data)
    assert (
        "Open https://" not in text and "not the page title" not in text
    )  # the goal is never stored
    assert "test-key" not in text and "env0-" not in text  # no credential, no environment handle


@pytest.mark.parametrize(
    ("reply", "passes"),
    [
        (HIDDEN, True),
        (f"  {HIDDEN}" + chr(10), True),  # whitespace around the identifier is trimmed
        (f"The identifier is {HIDDEN}", False),  # the identifier inside a sentence is not exact
        (f"{HIDDEN}.", False),
        (HIDDEN.lower(), False),
        ("Nexoro Synthetic Second", False),  # the page title
    ],
)
def test_the_answer_must_be_exactly_the_identifier_after_trimming(
    tmp_path: Path, reply: str, passes: bool
) -> None:
    class Answers(ReactiveModel):
        def complete(self, request: ModelRequest) -> ModelResponse:
            done = super().complete(request)
            return (
                response(text=reply) if done.text == HIDDEN else done
            )  # same actions, a chosen reply

    checks = live.run_in_process(Answers(), out_dir=tmp_path)
    bad = failed(checks)
    assert ("7 the answer holds a fact seen only after interacting" in bad) is (not passes)


def test_an_answer_that_is_the_page_title_fails_the_fact_check(tmp_path: Path) -> None:
    """What the first live run did: right actions, then the title instead of the identifier."""

    class TitleAnswerer(ReactiveModel):
        def complete(self, request: ModelRequest) -> ModelResponse:
            reply = super().complete(request)
            if reply.text == HIDDEN:  # the model reached the page, and reports its title instead
                page = observation(request)
                assert page is not None
                return response(text=page["title"])
            return reply

    checks = live.run_in_process(TitleAnswerer(), out_dir=tmp_path)
    assert failed(checks) == ["7 the answer holds a fact seen only after interacting"]
    assert evidence(tmp_path)["answer"] == "Nexoro Synthetic Second"


def test_a_model_that_goes_in_circles_fails_the_harness_checks_it_does_not_pass_them(
    tmp_path: Path,
) -> None:
    class Circles:
        name = "circles"

        def complete(self, request: ModelRequest) -> ModelResponse:
            return call("browser_navigate", {"url": HOME}, "c")

    checks = live.run_in_process(Circles(), out_dir=tmp_path)
    bad = failed(checks)
    assert (
        "6 the task ended with a final answer" in bad
        and "7 the answer holds a fact seen only after interacting" in bad
    )
    assert evidence(tmp_path)["error_code"] == "repeated_action"
    assert "10 the sandbox was cleaned up" not in bad  # and it still cleaned up


def test_the_call_cap_holds_even_if_the_loop_limit_were_removed(tmp_path: Path) -> None:
    class Endless:
        name = "endless"

        def complete(self, request: ModelRequest) -> ModelResponse:
            return call(
                "browser_navigate",
                {"url": HOME if len(request.turns) % 4 == 1 else HOME + "x"},
                f"e{len(request.turns)}",
            )

    recorder = Recorder(Endless(), max_calls=2)
    checks = live.run_in_process(recorder, out_dir=tmp_path)
    assert len(recorder.turns) == 2 and "6 the task ended with a final answer" in failed(checks)
    assert evidence(tmp_path)["error_code"] == "call_cap_reached"


# ---------------------------------------------------------------- the REAL NIM adapter over a mocked wire


def nim_wire(seen: list[dict[str, Any]]) -> httpx.MockTransport:
    """A fake NVIDIA endpoint that DECIDES from the messages it receives: no script, no counter."""

    def handler(http: httpx.Request) -> httpx.Response:
        body = json.loads(http.content)
        seen.append(body)
        assert http.headers["authorization"] == "Bearer test-key-not-a-secret"
        tools = [m for m in body["messages"] if m["role"] == "tool"]
        if not tools:
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "n1",
                        "type": "function",
                        "function": {
                            "name": "browser_navigate",
                            "arguments": json.dumps({"url": HOME}),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        else:
            page = json.loads(tools[-1]["content"])["untrusted_content"]["data"]
            link = next((r for r in page["refs"] if r["name"] == "Next page"), None)
            if HIDDEN in page["text"] or link is None:
                message, finish = (
                    {"role": "assistant", "content": f"<think>hm</think>{HIDDEN}"},
                    "stop",
                )
            else:
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"n{len(tools) + 1}",
                            "type": "function",
                            "function": {
                                "name": "browser_click",
                                "arguments": json.dumps({"ref": link["ref"]}),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
        return httpx.Response(200, json={"model": "wire-model", "choices": [{"finish_reason": finish, "message": message}], "usage": {"prompt_tokens": 120, "completion_tokens": 15}})  # fmt: skip

    return httpx.MockTransport(handler)


def test_the_real_nvidia_adapter_drives_the_same_loop_over_a_mocked_wire(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    client = httpx.Client(transport=nim_wire(seen))
    provider = OpenAICompatibleProvider(SecretStr("test-key-not-a-secret"), client=client)
    checks = live.run_in_process(provider, out_dir=tmp_path, model_id="nvidia/wire-model")
    assert failed(checks) == []
    assert len(seen) == 3 and all(
        b["model"] == "nvidia/wire-model" for b in seen
    )  # the route's real model id
    assert {
        t["function"]["name"] for t in seen[0]["tools"]
    } == BROWSER_TOOLS  # structured tool definitions
    assert [m["role"] for m in seen[0]["messages"]] == [
        "system",
        "user",
    ]  # only the goal, no action list
    assert seen[1]["messages"][-1]["role"] == "tool" and seen[2]["messages"][-1]["role"] == "tool"
    assert all(
        "test-key-not-a-secret" not in json.dumps(b) for b in seen
    )  # the key travels only in the header
    assert (
        evidence(tmp_path)["answer"] == HIDDEN
    )  # a <think> block in the reply is stripped by the adapter


# ---------------------------------------------------------------- variant 2: the E2B harness over a fake SDK


def test_the_e2b_harness_runs_the_same_loop_in_exactly_one_sandbox(
    ledger: Ledger, tmp_path: Path
) -> None:
    checks, sdk = e2b(ledger, ReactiveModel(), tmp_path)
    assert failed(checks) == [] and len(checks) == 14
    assert (
        len(sdk.created) == 1 and sdk.killed == ["sbx1"] and sdk.acts == 2
    )  # one sandbox, two model-chosen actions
    [made] = sdk.created
    assert (
        made["network"]["allow_out"] == [GATE.target_host]
        and made["timeout"] == live.E2B_WALL_SECONDS + 60
    )
    assert ledger.attempts() == 10 and not (tmp_path / "ledger.lock").exists()
    data = evidence(tmp_path)
    assert data["state"] == "completed" and data["cleanup"]["status"] == "confirmed_none_running"
    assert data["sandbox_ids"] == ["sbx1"]  # the provider's id for the one sandbox
    assert [(r["backend"], r["isolation"], r["cleanup"]) for r in data["executions"]] == [
        ("e2b", "microvm", "done")
    ]
    assert data["turns"][2]["observation"]["text"].startswith(HIDDEN)
    assert data["metadata"]["max_sandboxes"] == 1 and data["metadata"]["retries"] == 0
    assert [e["event"] for e in data["events"]][:4] == [
        "ledger_acquired",
        "sandbox_created",
        "destroy_requested",
        "destroy_returned",
    ]
    assert data["answer"] == HIDDEN and data["usage"]["calls"] == 3


def test_a_failing_model_in_e2b_never_retries_and_the_sandbox_is_still_destroyed(
    ledger: Ledger, tmp_path: Path
) -> None:
    class Broken:
        name = "broken"

        def complete(self, request: ModelRequest) -> ModelResponse:
            raise ModelError("model_response_invalid")

    checks, sdk = e2b(ledger, Broken(), tmp_path)
    assert "6 the task ended with a final answer" in failed(checks)
    assert (
        len(sdk.created) == 1 and ledger.attempts() == 10
    )  # never a second sandbox, never a retry
    assert "10 no sandbox of this task is running at the provider" not in failed(checks)
    assert "the single-sandbox lock was given back" not in failed(checks)
    assert evidence(tmp_path)["state"] == "completed_with_failures"


def test_ctrl_c_during_the_model_loop_still_destroys_the_sandbox_and_writes_the_evidence(
    ledger: Ledger, tmp_path: Path
) -> None:
    class Interrupted:
        name = "interrupted"

        def __init__(self) -> None:
            self.n = 0

        def complete(self, request: ModelRequest) -> ModelResponse:
            self.n += 1
            if self.n == 1:
                return call("browser_navigate", {"url": START}, "i1")
            raise KeyboardInterrupt  # the owner stops the run mid-loop

    sdk = DriverSdk()
    sdk.site = PAGES
    with pytest.raises(KeyboardInterrupt):
        live.run_e2b(
            GATE, ledger, secrets.token_bytes(32), Interrupted(), model_id="m", sdk=sdk,
            resolver=resolver, running=lambda g, t: [], kill=lambda g, s: None,
            verify=lambda g: None, base_env={}, out_dir=tmp_path,
        )  # fmt: skip
    assert sdk.killed == ["sbx1"] and len(sdk.created) == 1  # destroyed, and never a second sandbox
    assert (
        ledger.attempts() == 10 and not (tmp_path / "ledger.lock").exists()
    )  # the lock was given back
    data = evidence(tmp_path)
    assert data["state"] == "interrupted" and data["cleanup"]["status"] == "confirmed_none_running"


def test_a_ledger_without_room_stops_before_anything_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "ledger.json").write_text(json.dumps({"attempts": 11, "at": 0}))
    sdk = DriverSdk()
    sdk.site = PAGES
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        live.run_e2b(GATE, Ledger(tmp_path / "ledger.json", limit=11), secrets.token_bytes(32), ReactiveModel(), model_id="m", sdk=sdk, resolver=resolver, running=lambda g, t: [], kill=lambda g, s: None, verify=lambda g: None, base_env={}, out_dir=tmp_path)  # fmt: skip
    assert sdk.created == [] and not list(tmp_path.glob("nexoro-agent-live-*.json"))


def test_the_call_cap_is_the_loops_turn_budget() -> None:
    assert live.real_provider.__defaults__ == (
        MAX_TURNS,
    )  # a real run is capped at the loop's own turn limit
