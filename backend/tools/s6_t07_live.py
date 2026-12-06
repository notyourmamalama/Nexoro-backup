# ruff: noqa: E501, S105, S106
"""S6-T07 / S6-T10 launcher: the local two-workspace stack with Google behind ``tools/s6_t07_guard.py``.

    cd backend; $env:PYTHONPATH = "."; $env:NEXORO_IT_PG_BIN = "<PostgreSQL 17 bin>"
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live.py --fake --state-dir <folder> --stop-file <path>
    .\\.venv\\Scripts\\python.exe tools/s6_t07_live.py --live --settings <file> --state-dir <folder> --stop-file <path>

``--fake`` (the dry run) uses an in-memory Google and resolves no outside name. ``--live`` talks to Google and needs
its own separate approval; it refuses to start without every setting. Throwaway database, stand-in sign-in, a scripted
agent that makes exactly one tool call: no paid model, no E2B. The state folder keeps the send claim: reuse it and no
second email can ever be sent."""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from app.connectors import gmail
from app.connectors.http import UrllibTransport
from app.llm.contracts import ModelRequest, ModelResponse, ToolUse
from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s6_t07_fake_google import FAKE_ACCOUNT, FakeGoogle
from tools.s6_t07_guard import (
    GOOGLE_HOSTS,
    REDIRECT_URI,
    SUBJECT,
    TEXT,
    Guard,
    GuardConfig,
    GuardConfigError,
    load_config,
    lock_network,
)

# One consumed approval of exactly this email, decided by an active human OWNER who is not the requester, in time.
APPROVED = """SELECT count(*) FROM nexoro.approvals AS a
WHERE a.tenant_id = %s AND a.tool_id = 'gmail.send_message' AND a.status = 'consumed' AND a.consumed_at <= a.expires_at
  AND a.decided_by <> a.requested_by
  AND a.payload->'to' = %s::jsonb AND a.payload->>'subject' = %s AND a.payload->>'text' = %s
  AND NOT a.payload ?| ARRAY['thread_id', 'in_reply_to']
  AND EXISTS (SELECT 1 FROM nexoro.memberships AS m WHERE m.tenant_id = a.tenant_id AND m.user_id = a.decided_by
              AND m.role = 'owner' AND m.status = 'active')"""


def scripted(account: str) -> Any:
    """The scripted agent: one tool call chosen by a marker in the task, then a short answer."""
    plain = stack.DevBrain.complete

    def complete(self: Any, request: ModelRequest) -> ModelResponse:
        prompt = request.turns[0].text
        calls = {
            "S6-T07-SEND": ("gmail_send_message", {"to": [account], "subject": SUBJECT, "text": TEXT}),
            # dry run only: a recipient the guard must refuse even after a human approves it
            "S6-T07-OTHER": ("gmail_send_message", {"to": ["other@example.test"], "subject": SUBJECT, "text": TEXT}),
            "S6-T10-READ": ("gmail_list_messages", {}),
        }  # fmt: skip
        for marker, (tool, arguments) in calls.items():
            if marker in prompt and tool in {t.name for t in request.tools}:
                if len(request.turns) > 1:
                    return self._reply("Scripted agent: the one tool call has finished.")
                return self._reply("", (ToolUse(id="one", name=tool, input=arguments),))
        return plain(self, request)

    return complete


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S6-T07 restricted launcher")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--stop-file", type=Path, required=True)
    args = parser.parse_args(argv)
    cluster: dict[str, Any] = {}

    def approved(account: str) -> bool:
        with cluster["it"].admin() as conn:
            found = conn.execute(APPROVED, [stack.TENANT, json.dumps([account]), SUBJECT, TEXT]).fetchone()  # fmt: skip
        return bool(found and found[0] == 1)

    try:  # everything is checked before anything starts
        if args.fake:
            config = GuardConfig("fake-client", "fake-secret", FAKE_ACCOUNT)
            inner: Any = FakeGoogle(args.state_dir)
        else:
            if args.settings is None:
                raise GuardConfigError("--live needs --settings")
            config = load_config(args.settings)
            inner = UrllibTransport()
        guard = Guard(config, inner, args.state_dir, approved)
    except GuardConfigError as refused:
        print(f"refused to start: {refused}", file=sys.stderr)
        return 2
    lock_network(() if args.fake else GOOGLE_HOSTS)
    gmail.UrllibTransport = lambda: guard  # type: ignore[assignment,misc]
    stack.DevBrain.complete = scripted(config.account)  # type: ignore[method-assign]
    runtime_env, provision = stack.runtime_env, stack.provisioned_cluster

    def env_with_google(*a: Any) -> dict[str, str]:
        env = runtime_env(*a)
        env[gmail.CLIENT_ID_VARIABLE] = config.client_id
        env[gmail.CLIENT_SECRET_VARIABLE] = config.client_secret
        env[gmail.REDIRECT_URI_VARIABLE] = REDIRECT_URI
        return env

    def keep_cluster(binaries: Path) -> Any:
        cluster["it"] = provision(binaries)
        return cluster["it"]

    stack.runtime_env, stack.provisioned_cluster = env_with_google, keep_cluster
    for name in (
        "NEXORO_MAILBOX_PULL_SECONDS",
        "NEXORO_WEBHOOK_TARGETS",
    ):  # no background mail work
        os.environ.pop(name, None)
    print(f"S6-T07 launcher: {'FAKE Google, no outside network' if args.fake else 'LIVE Google'}; guard tripped: {guard.tripped}", flush=True)  # fmt: skip
    sys.argv = ["dev_stack_two", "--fake-sign-in", "--stop-file", str(args.stop_file)]
    return two.main()


if __name__ == "__main__":
    raise SystemExit(main())
