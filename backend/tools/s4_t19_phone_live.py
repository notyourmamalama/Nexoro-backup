# ruff: noqa: E501 - operator messages
"""S4-T19a: the owner's own hand on the live inbound-phone test, against the LOCAL dev stack only.

Run by the OWNER in their own shell, one stage at a time (packet:
docs/evidence/s4-t19a-live-approval-packet-2026-12-04.md). Running a provider stage needs the written approval
first. Each stage says what it will do and waits for ``yes``. Keys are typed at a hidden prompt, sent only to
the local API, and never printed or saved. A stage that was started is NEVER repeated: after any failure,
check the provider console before deciding anything.

    python tools/s4_t19_phone_live.py preflight
    python tools/s4_t19_phone_live.py check-tunnel --webhook-base-url https://<public host>   (before any purchase)
    python tools/s4_t19_phone_live.py connect-org
    python tools/s4_t19_phone_live.py provision --identity-id <provider identity id> [--us-state NY]
    python tools/s4_t19_phone_live.py connect-agent
    python tools/s4_t19_phone_live.py link --webhook-base-url https://<public host>
    python tools/s4_t19_phone_live.py unsigned --webhook-base-url https://<public host>
    python tools/s4_t19_phone_live.py status
    python tools/s4_t19_phone_live.py release
    python tools/s4_t19_phone_live.py stop        (revoke the phone connection: nothing more is accepted)
"""

import argparse
import getpass
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # `app` and `tools` when run as a script

API, ISSUER = (
    "http://127.0.0.1:8000",
    "http://127.0.0.1:8001",
)  # loopback only: no option changes them
STATE = Path(tempfile.gettempdir()) / "nexoro-s4-t19-live.json"  # ids only, never a key


class Stop(Exception):  # noqa: N818 - a stop, not an error
    pass


class Driver:
    def __init__(
        self,
        client: Any,
        tenant: str,
        token: str,
        state: Path = STATE,
        ask: Callable[[str], str] = input,
        secret: Callable[[str], str] = getpass.getpass,
        post: Callable[..., Any] = httpx.post,
        out: Callable[[str], None] = print,
        get: Callable[..., Any] = httpx.get,
    ) -> None:
        self.get = get
        self.client, self.base = client, f"/api/v1/client/tenants/{tenant}"
        self.tenant, self.headers = tenant, {"Authorization": f"Bearer {token}"}
        self.path, self.ask, self.secret, self.post, self.out = state, ask, secret, post, out
        self.state: dict[str, Any] = json.loads(state.read_text()) if state.exists() else {}
        if self.state.setdefault("tenant", tenant) != tenant:
            raise Stop(f"{state} belongs to another stack: move it away first")

    # ------------------------------------------------------------------ plumbing

    def call(self, method: str, path: str, body: object = None) -> Any:
        response = self.client.request(method, self.base + path, headers=self.headers, json=body)
        if response.status_code >= 300:
            raise Stop(f"{method} {path} answered {response.status_code}: {response.text[:200]}")
        return response.json()

    def save(self, **values: Any) -> None:
        self.state.update(values)
        self.path.write_text(json.dumps(self.state))

    def need(self, name: str) -> str:
        if name not in self.state:
            raise Stop(f"an earlier stage has not finished ({name} is missing)")
        return str(self.state[name])

    def confirm(self, what: str, word: str = "yes") -> None:
        if self.ask(f"{what}\nType {word} to continue: ").strip() != word:
            raise Stop("not confirmed: nothing was done")

    def once(self, stage: str, what: str) -> None:
        """Mark the stage BEFORE it runs: an interrupted or failed stage cannot be run again by accident."""
        if stage in self.state.get("started", []):
            raise Stop(
                f"{stage} was already started: it is never repeated. Check the provider console."
            )
        self.confirm(what)
        self.save(started=[*self.state.get("started", []), stage])

    def key(self, prompt: str) -> str:
        value = self.secret(prompt).strip()
        if len(value) < 8:
            raise Stop("no key entered: nothing was sent")
        return value

    def connect(self, stage: str, connector: str, prompt: str, what: str) -> None:
        self.once(stage, what)
        made = self.call(
            "POST",
            "/connections/api-key",
            {"connector_id": connector, "label": f"S4-T19 {stage}", "api_key": self.key(prompt)},
        )
        self.save(**{stage: made["id"]})
        self.out(f"connected: {made['id']} ({made['status']})")

    # ------------------------------------------------------------------ stages

    def preflight(self, agent_name: str) -> None:
        """Local reads only: no provider request."""
        found = [a for a in self.call("GET", "/agents") if a["name"] == agent_name]
        if len(found) != 1:
            raise Stop(f"expected exactly one agent named {agent_name}, found {len(found)}")
        self.save(agent_id=found[0]["id"])
        self.out(f"tenant {self.tenant}\nagent  {agent_name} {found[0]['id']}")

    def check_tunnel(self, base_url: str) -> None:
        """From outside: the rest of the API is not reachable (404), and the webhook path reaches this
        app, which refuses an unsigned delivery (401; 503 means NEXORO_WEBHOOK_TARGETS is not set)."""
        base = base_url.rstrip("/")
        self.state.pop("tunnel", None)  # a failed re-check withdraws an earlier pass
        self.save()
        hidden = self.get(f"{base}/api/v1/me", timeout=10).status_code
        hook = f"{base}/api/v1/webhooks/channels/{self.tenant}/{uuid4()}"
        refused = self.post(hook, content=b"{}", timeout=10).status_code
        self.out(
            f"/api/v1/me answered {hidden} (want 404); unsigned delivery answered {refused} (want 401)"
        )
        if (hidden, refused) != (404, 401):
            raise Stop("the tunnel check FAILED: stop the tunnel and buy nothing")
        self.save(tunnel=base)
        self.out("tunnel check PASS")

    def connect_org(self) -> None:
        self.connect(
            "org",
            "agentidentity",
            "Organisation key (hidden): ",
            "Connect the ORGANISATION key. Provider requests: 1.",
        )

    def provision(self, identity_id: str, us_state: str | None) -> None:
        body = {
            "connection_id": self.need("org"),
            "agent_id": self.need("agent_id"),
            "identity_id": identity_id,
        }
        if us_state:
            body["state"] = us_state
        self.need("tunnel")  # nothing is bought before the public endpoint is proven
        self.once(
            "provision",
            "BUY one US phone number for this identity and set it to decline with voicemail. This can cost money. Provider requests: 4.",
        )
        made = self.call("POST", "/phone/numbers", body)
        self.save(number_id=made["id"], number=made["number"])
        self.out(f"number {made['number']} state {made['state']}")
        if made["state"] != "active":
            raise Stop(
                "the number is NOT confirmed to decline: stop here and check the provider console"
            )

    def connect_agent(self) -> None:
        self.need("number_id")
        self.connect(
            "agent",
            "agentidentity_phone",
            "Agent key of that identity (hidden): ",
            "Connect the AGENT key. Provider requests: 1.",
        )

    def link(self, base_url: str) -> None:
        body = {"connection_id": self.need("agent"), "webhook_base_url": base_url}
        number_id = self.need("number_id")
        if base_url.rstrip("/") != self.need("tunnel"):
            raise Stop("that is not the address that passed check-tunnel")
        self.once(
            "link",
            f"Link the number and have call events delivered to {base_url}. Provider requests: 3.",
        )
        channel = self.call("POST", f"/phone/numbers/{number_id}/link", body)
        self.save(channel_id=channel["id"])
        self.out(f"linked: channel {channel['id']}")

    def unsigned(self, base_url: str) -> None:
        """Our own public endpoint must refuse an unsigned delivery."""
        url = f"{base_url.rstrip('/')}/api/v1/webhooks/channels/{self.tenant}/{self.need('agent')}"
        status = self.post(url, content=b"{}", timeout=10).status_code
        self.out(f"unsigned delivery answered {status}: {'PASS' if status == 401 else 'FAIL'}")
        if status != 401:
            raise Stop(
                "an unsigned delivery was not refused: run `stop` and close the public endpoint"
            )

    def status(self) -> None:
        """Local reads only. Prints no transcript."""
        number = self.call("GET", f"/phone/numbers/{self.need('number_id')}")
        self.out(f"number {number['number']} state {number['state']}")
        calls = self.call("GET", "/phone/calls")
        self.out(f"call records: {len(calls)}")
        for c in calls:
            self.out(
                f"  {c['id']} status={c['status']} seconds={c['duration_seconds']} voicemail={c['has_voicemail']} task={c['task_id']}"
            )
        for c in calls:
            if c["task_id"]:
                task = self.call("GET", f"/tasks/{c['task_id']}")
                self.out(
                    f"  task {task['id']} agent={task['agent_id']} tools={task['tool_scope']} status={task['status']}"
                )

    def release(self) -> None:
        number_id, number = self.need("number_id"), self.need("number")
        self.once("release", f"Ask to release {number}. Releasing cannot be undone.")
        asked = self.call("POST", f"/phone/numbers/{number_id}/release-request")
        self.confirm(f"APPROVE releasing {number}? Provider requests: 1.", word=number)
        self.call(
            "POST",
            f"/approvals/{asked['approval_id']}/approve",
            {"payload_digest": asked["payload_digest"]},
        )
        done = self.call(
            "POST", f"/phone/numbers/{number_id}/release", {"approval_id": asked["approval_id"]}
        )
        self.out(
            f"number {done['number']} state {done['state']}\nNow delete the webhook at the provider and revoke your test keys."
        )

    def stop(self) -> None:
        connection = self.need("agent")
        self.confirm("Revoke the phone connection: no more deliveries are accepted.")
        self.call("POST", f"/connections/{connection}/revoke")
        self.out("revoked")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S4-T19a live inbound phone test (owner only)")
    parser.add_argument(
        "stage",
        choices=(
            "preflight",
            "check-tunnel",
            "connect-org",
            "provision",
            "connect-agent",
            "link",
            "unsigned",
            "status",
            "release",
            "stop",
        ),
    )
    parser.add_argument("--agent", default="Research Agent")
    parser.add_argument("--identity-id")
    parser.add_argument("--us-state")
    parser.add_argument("--webhook-base-url")
    args = parser.parse_args(argv)
    if args.stage == "provision" and not args.identity_id:
        parser.error("provision needs --identity-id")
    public = ("check-tunnel", "link", "unsigned")
    if args.stage in public and not str(args.webhook_base_url).startswith("https://"):
        parser.error(f"{args.stage} needs --webhook-base-url https://...")
    from tools.dev_stack import TENANT

    try:
        token = httpx.post(f"{ISSUER}/token", json={}, timeout=10).json()["access_token"]
        with httpx.Client(base_url=API, timeout=60) as client:
            driver = Driver(client, str(TENANT), token)
            {
                "preflight": lambda: driver.preflight(args.agent),
                "check-tunnel": lambda: driver.check_tunnel(args.webhook_base_url),
                "connect-org": driver.connect_org,
                "provision": lambda: driver.provision(args.identity_id, args.us_state),
                "connect-agent": driver.connect_agent,
                "link": lambda: driver.link(args.webhook_base_url),
                "unsigned": lambda: driver.unsigned(args.webhook_base_url),
                "status": driver.status,
                "release": driver.release,
                "stop": driver.stop,
            }[args.stage]()
    except Stop as stopped:
        print(f"STOPPED: {stopped}")
        return 2
    except httpx.HTTPError:
        print(
            "STOPPED: the local dev stack did not answer. If a provider stage was running, check the provider console."
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
