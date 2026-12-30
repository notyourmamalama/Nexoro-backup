# ruff: noqa: E501 - prose docstrings
"""The E2B environment backend (Stage 3 M2, S4): one Firecracker microVM per task attempt, behind the
existing ``EnvironmentBackend`` interface.

What it does, and what it deliberately does not:

- ``isolation = "microvm"`` is a DECLARATION resting on E2B's own statement that each sandbox is its own
  Firecracker microVM. The SDK reports nothing that proves it, and a dedicated guest kernel is not stated
  in those words: confirm in writing before relying on it (SECURITY_PLAN 4.8.1). ``profile`` is ``local``
  unless a composition root says otherwise; the worker's (``app.execution.runtime``) passes ``production``
  only when ``NEXORO_SANDBOX_BACKEND=e2b`` is set; the default stays the in-process backend.
- Egress is deny-all unless the resolved policy names hosts. Each host is resolved HERE, every address
  must be public (a private, loopback, link-local, shared or reserved answer fails the whole provision:
  rebinding-style answers never reach the environment), and the pinned addresses are written to the
  sandbox's ``/etc/hosts``. The firewall is told ``dns_servers = []`` so no resolver is reachable (no DNS
  exfiltration channel) and allows the hosts BY NAME (SNI / Host). Only IPv4 is pinned and denied; whether
  IPv6 egress exists is a live question. None of this is verified against the real service yet.
- No secret is ever placed in a sandbox environment variable or command line. The per-environment key is
  derived from the master key (which stays in the worker) and written, with the identities and policy the
  driver must check each credential against, to a file only the driver user can read; each action's
  credential and body travel on the command's stdin.
- Vendor metadata is the task id, the attempt and the policy digest, nothing else.
- Every SDK failure becomes an ``EnvironmentFault`` with a FIXED code. SDK exception text (which can echo
  a response body or a command's stderr) is never kept, logged or propagated.
- The SDK is imported lazily and only by ``E2BSdk``. The API key is passed explicitly on every call; the
  ambient ``E2B_API_KEY`` is never used. ``debug`` is forced off (in debug mode the SDK's ``kill`` does
  nothing), the API URL is pinned, and the process refuses to start if the ambient ``E2B_DEBUG``,
  ``E2B_API_URL``, ``E2B_SANDBOX_URL`` or ``E2B_DOMAIN`` is set.

The template (S5) must provide the two entry points named below and the two unprivileged users. That
contract is stated here because the adapter depends on it; nothing here builds or tests a template."""

import ipaddress
import json
import logging
import os
import re
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from app.sandbox.backend import Profile
from app.sandbox.egress import EgressPolicy
from app.sandbox.environment import environment_key
from app.sandbox.isolation import meets
from app.sandbox.models import SandboxSpec

if TYPE_CHECKING:  # the SDK stays a lazy runtime import; the types are checked, never executed
    from e2b import Sandbox

logger = logging.getLogger("nexoro.sandbox.e2b")

API_KEY_VARIABLE = "NEXORO_E2B_API_KEY"
TEMPLATE_VARIABLE = "NEXORO_E2B_TEMPLATE"
# the SDK reads these on its own; any of them set means the SDK could be pointed somewhere we did not choose
AMBIENT_OVERRIDES = ("E2B_DEBUG", "E2B_API_URL", "E2B_SANDBOX_URL", "E2B_DOMAIN")
DOMAIN = "e2b.app"

# the template contract (S5): who runs what inside the environment
DRIVER_USER = "nexoro-driver"  # owns the key file; runs the driver entry point
DETAIL_KEEP = 4096  # bytes of a failed setup step's output kept on the fault, for diagnostics only
STDERR_HEAD, STDERR_TAIL = (
    2048,
    2048,
)  # bytes of a command's stderr kept for diagnosis (first + last)
START_COMMAND = "/opt/nexoro/bin/start"  # starts the browser (unprivileged); must detach fully, then exit 0 when ready
ACT_COMMAND = "/opt/nexoro/bin/act"  # reads ONE JSON object on stdin: {"credential", "action"}; prints {"ok"|"error"}
CONFIG_PATH = (
    "/etc/nexoro/env.json"  # key + the identities the driver checks; readable by the driver only
)
HOSTS_PATH = "/etc/hosts"

_TEMPLATE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,60}$")
MAX_ADDRESSES = 4  # pinned per host


class E2BConfigError(Exception):
    """The configuration is unusable. ``code`` is fixed; no value is echoed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EnvironmentFault(Exception):  # noqa: N818 - a fixed-code fault, not a plain error
    """Anything that went wrong with the environment. ``code`` is fixed: no SDK text, no payload.

    ``detail`` is for the operator's diagnostics ONLY (bounded output of our own ``start`` command). It is
    in neither ``str()`` nor ``repr()`` and no production code reads it; the live test records it."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail[:DETAIL_KEEP]


@dataclass(frozen=True)
class E2BSettings:
    api_key: SecretStr
    template: str
    timeout_margin: int = (
        60  # seconds the provider keeps a sandbox beyond the wall limit: its own kill
    )
    max_timeout: int = (
        3600  # the plan's ceiling (Hobby); a longer request is clamped, never refused
    )
    # a desktop may wait 15 minutes for a person's approval and then go on working (``PARK_SECONDS``)
    desktop_timeout: int = 1800
    ping_timeout: int = 10
    action_timeout: int = 40  # seconds one action may take at the provider
    setup_timeout: int = 60  # seconds one bootstrap step may take
    # `start` alone: it waits up to 30 s (browser) + 30 s (daemon) + 5 s (ping), so its failure report must
    # arrive before this limit cuts the command off (a test holds the margin)
    start_timeout: int = 90
    max_reply_bytes: int = (
        1_000_000  # a screenshot; the daemon keeps every other reply under 60 000
    )

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> "E2BSettings":
        _refuse_ambient(environ)
        key = environ.get(API_KEY_VARIABLE, "").strip()
        template = environ.get(TEMPLATE_VARIABLE, "").strip()
        if not key:
            raise E2BConfigError("e2b_api_key_missing")
        if not _TEMPLATE.match(template):
            raise E2BConfigError("e2b_template_invalid")
        return cls(SecretStr(key), template)


def _refuse_ambient(environ: Mapping[str, str]) -> None:
    for name in AMBIENT_OVERRIDES:
        value = environ.get(name, "").strip().lower()
        if value and not (name == "E2B_DEBUG" and value == "false"):
            raise E2BConfigError("e2b_ambient_override")


# ---------------------------------------------------------------------------- the SDK port


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    stdout: str
    overflow: bool  # the output exceeded ``max_output`` and was cut
    stderr: str = ""  # bounded; for diagnostics only: never put in a reply, a code or a log line


class Sdk(Protocol):
    """The few SDK operations the backend needs. ``E2BSdk`` is the real one; tests pass a recording
    double to this port, never a substitute for the backend itself."""

    def create(
        self,
        *,
        template: str,
        timeout: int,
        metadata: dict[str, str],
        network: dict[str, Any],
        allow_internet_access: bool | None,
        idempotency_key: str,
    ) -> str: ...

    def run(
        self,
        sandbox_id: str,
        cmd: str,
        *,
        user: str,
        timeout: float,
        stdin_data: str | None,
        max_output: int,
    ) -> RunResult: ...

    def kill(self, sandbox_id: str) -> bool: ...

    def list_running(self, task_id: str) -> list[tuple[str, dict[str, str]]]:
        """(sandbox id, our metadata) of the RUNNING sandboxes of one task, as the provider lists them."""
        ...


class E2BSdk:
    """The real SDK (``e2b`` 2.64.0). Every failure is a fixed-code ``EnvironmentFault``."""

    def __init__(self, api_key: SecretStr, domain: str = DOMAIN) -> None:
        self._key = api_key
        self._domain = domain
        self._lock = threading.Lock()
        self._boxes: dict[str, Sandbox] = {}  # typed: mypy enforces the SDK's own overloads

    def _params(self) -> dict[str, Any]:
        return {
            "api_key": self._key.get_secret_value(),  # explicit: the ambient E2B_API_KEY is never read
            "domain": self._domain,
            "api_url": f"https://api.{self._domain}",  # pinned: an ambient E2B_API_URL cannot redirect us
            "debug": False,  # in debug mode the SDK's kill() does nothing
        }

    def create(
        self,
        *,
        template: str,
        timeout: int,
        metadata: dict[str, str],
        network: dict[str, Any],
        allow_internet_access: bool | None,
        idempotency_key: str,
    ) -> str:
        from e2b import Sandbox

        try:
            box = Sandbox.create(
                template=template,
                timeout=timeout,
                metadata=metadata,
                allow_internet_access=allow_internet_access,
                network=network,  # type: ignore[arg-type]
                lifecycle={
                    "on_timeout": "kill"
                },  # the provider's own backstop: dead worker, dead sandbox
                idempotency_key=idempotency_key,
                **self._params(),
            )
        except Exception as error:
            raise _fault(error, "environment_provision_failed") from None
        with self._lock:
            self._boxes[box.sandbox_id] = box
        return str(box.sandbox_id)

    def run(
        self,
        sandbox_id: str,
        cmd: str,
        *,
        user: str,
        timeout: float,
        stdin_data: str | None,
        max_output: int,
    ) -> RunResult:
        from e2b import CommandExitException

        with self._lock:
            box = self._boxes.get(sandbox_id)
        if box is None:
            raise EnvironmentFault("environment_unknown")
        chunks: list[str] = []
        size = 0
        overflow = False

        def collect(text: str) -> None:  # bounded: a hostile reply cannot fill our memory
            nonlocal size, overflow
            room = max_output - size
            if len(text.encode()) > room:
                overflow = True
                text = text.encode()[: max(room, 0)].decode(errors="ignore")
            size += len(text.encode())
            chunks.append(text)

        head, tail, dropped = bytearray(), bytearray(), 0

        def collect_err(text: str) -> None:
            """Bounded in BYTES: the first and the last part are kept (a traceback ends with its cause)."""
            nonlocal dropped
            data = text.encode()
            room = STDERR_HEAD - len(head)
            if room > 0:
                head.extend(data[:room])
                data = data[room:]
            tail.extend(data)
            if len(tail) > STDERR_TAIL:
                dropped += len(tail) - STDERR_TAIL
                del tail[:-STDERR_TAIL]

        def stderr_text() -> str:
            middle = f"\n[... {dropped} bytes omitted ...]\n" if dropped else ""
            return head.decode(errors="ignore") + middle + tail.decode(errors="ignore")

        try:
            if stdin_data is None:
                result = box.commands.run(
                    cmd, user=user, timeout=timeout, on_stdout=collect, on_stderr=collect_err,
                    retain_output=False,
                )  # fmt: skip
            else:
                handle = box.commands.run(
                    cmd, background=True, stdin=True, user=user, timeout=timeout,
                    retain_output=False,
                )  # fmt: skip
                box.commands.send_stdin(
                    handle.pid, stdin_data
                )  # the payload never touches argv or env
                handle.close_stdin()
                # The SDK ignores on_stdout/on_stderr on a background run: only ``wait`` delivers output.
                # (Passing them to ``run`` lost every reply: exit 0 with empty stdout, seen live.)
                result = handle.wait(on_stdout=collect, on_stderr=collect_err)
            return RunResult(int(result.exit_code), "".join(chunks), overflow, stderr_text())
        except CommandExitException as exited:
            return RunResult(int(exited.exit_code), "".join(chunks), overflow, stderr_text())
        except Exception as error:
            raise _fault(error, "environment_error") from None

    def list_running(self, task_id: str) -> list[tuple[str, dict[str, str]]]:
        import e2b

        try:
            found = e2b.Sandbox.list(
                query=e2b.SandboxQuery(
                    metadata={"task": task_id}, state=[e2b.SandboxState.RUNNING]
                ),
                **self._params(),
            ).next_items()
        except Exception as error:
            raise _fault(error, "environment_list_failed") from None
        return [(str(item.sandbox_id), dict(item.metadata or {})) for item in found]

    def kill(self, sandbox_id: str) -> bool:
        from e2b import Sandbox

        with self._lock:
            self._boxes.pop(sandbox_id, None)
        try:
            return bool(Sandbox.kill(sandbox_id, **self._params()))
        except Exception as error:
            raise _fault(error, "environment_cleanup_failed") from None


def _fault(error: Exception, default: str) -> EnvironmentFault:
    """A fixed code for an SDK exception. The exception's own text is never read."""
    import e2b

    table: tuple[tuple[type[BaseException], str], ...] = (
        (e2b.AuthenticationException, "provider_auth"),
        (e2b.RateLimitException, "provider_busy"),
        (e2b.ServiceBusyException, "provider_busy"),
        (e2b.SandboxNotFoundException, "environment_unknown"),
        (e2b.SandboxNotRunningException, "environment_unavailable"),
        (e2b.SandboxUnreachableException, "environment_unavailable"),
        (e2b.TimeoutException, "environment_timeout"),
    )
    for kind, code in table:
        if isinstance(error, kind):
            return EnvironmentFault(code)
    return EnvironmentFault(default)


# ---------------------------------------------------------------------------- egress pinning


Resolver = Callable[[str], list[str]]


def resolve_ipv4(host: str) -> list[str]:
    """The IPv4 addresses of ``host`` (standard library; no custom DNS). Empty when it does not resolve."""
    try:
        found = socket.getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return sorted({str(info[4][0]) for info in found})


def pin_hosts(policy: EgressPolicy, resolver: Resolver) -> dict[str, list[str]]:
    """host -> public IPv4 addresses. Any host that does not resolve, or resolves to even ONE address
    that is not globally routable (private, loopback, link-local, shared, reserved), fails the lot."""
    pinned: dict[str, list[str]] = {}
    for host in policy.hosts:
        addresses = resolver(host)
        if not addresses:
            raise EnvironmentFault("egress_unresolvable")
        for text in addresses:
            try:
                address = ipaddress.ip_address(text)
            except ValueError:
                raise EnvironmentFault("egress_destination_not_public") from None
            if (
                address.version != 4 or not address.is_global or address.is_multicast
            ):  # multicast counts as 'global'
                raise EnvironmentFault("egress_destination_not_public")
        pinned[host] = sorted(addresses)[:MAX_ADDRESSES]
    return pinned


def build_network(
    policy: EgressPolicy,
) -> tuple[dict[str, Any], bool | None]:
    """(``network`` options, ``allow_internet_access``). No hosts: deny everything. Hosts: deny
    everything and allow those names; ``dns_servers`` is always empty (no resolver is reachable)."""
    network: dict[str, Any] = {"dns_servers": [], "allow_public_traffic": False}
    if not policy.hosts:
        return network, False  # documented as the same as denying 0.0.0.0/0
    network["allow_out"] = list(policy.hosts)  # by name: matched on Host (80) / SNI (443)
    network["deny_out"] = ["0.0.0.0/0"]  # allow rules take precedence over deny rules
    return network, None


# ---------------------------------------------------------------------------- the backend


class E2BBackend:
    name = "e2b"
    isolation = (
        "microvm"  # E2B's statement, not something the SDK can prove: see the module docstring
    )

    def __init__(
        self,
        settings: E2BSettings,
        master: bytes,
        *,
        sdk: Sdk | None = None,
        resolver: Resolver = resolve_ipv4,
        profile: Profile = "local",
        environ: Mapping[str, str] | None = None,
    ) -> None:
        _refuse_ambient(os.environ if environ is None else environ)
        environment_key(master, "probe")  # a master that is too short stops us here
        self.profile: Profile = profile
        self._settings = settings
        self._master = master
        self._sdk: Sdk = sdk if sdk is not None else E2BSdk(settings.api_key)
        self._resolver = resolver
        self._lock = threading.Lock()
        self._live: set[str] = set()

    def __repr__(self) -> str:  # no key, no master
        return "<E2BBackend>"

    # ------------------------------------------------------------------ provision

    def provision(self, spec: SandboxSpec) -> str:
        if not meets(self.isolation, spec.isolation_required):
            raise EnvironmentFault("isolation_unavailable")
        policy = EgressPolicy(spec.egress_allow)
        if policy.digest != spec.egress_digest and (spec.egress_allow or spec.egress_digest):
            raise EnvironmentFault("egress_policy_mismatch")  # the spec and its digest must agree
        pinned = pin_hosts(policy, self._resolver)  # before anything is created
        network, internet = build_network(policy)
        wanted = spec.limits.wall_seconds + self._settings.timeout_margin
        if spec.desktop:
            wanted = max(wanted, self._settings.desktop_timeout)
        timeout = min(wanted, self._settings.max_timeout)
        handle = self._sdk.create(
            template=self._settings.template,
            timeout=timeout,
            metadata=_metadata(spec.task_id, spec.attempt, policy.digest),
            network=network,
            allow_internet_access=internet,
            idempotency_key=str(uuid4()),  # lets the SDK's own retries reuse one create, never two
        )
        with self._lock:
            self._live.add(handle)
        try:
            self._bootstrap(handle, spec, pinned)
        except BaseException:
            self._quiet_destroy(handle)  # nothing is left running behind a failed provision
            raise
        return handle

    def _bootstrap(self, handle: str, spec: SandboxSpec, pinned: dict[str, list[str]]) -> None:
        step = self._settings.setup_timeout
        if pinned:
            lines = "".join(f"{ip} {host}\n" for host, ips in pinned.items() for ip in ips)
            self._setup(handle, f"cat >> {HOSTS_PATH}", "root", lines, step)
        config = json.dumps(
            {
                "key": environment_key(self._master, handle).hex(), "handle": handle,
                "tenant": str(spec.tenant_id), "agent": str(spec.agent_id), "task": str(spec.task_id),
                "attempt": spec.attempt, "policy": spec.egress_digest, "hosts": list(spec.egress_allow),
                # only when asked for: a template built before desktops refuses the field, never ignores it
                **({"desktop": True} if spec.desktop else {}),
            }
        )  # fmt: skip
        self._setup(
            handle,
            f"mkdir -p -m 755 /etc/nexoro && (umask 277 && cat > {CONFIG_PATH}) && chown {DRIVER_USER} {CONFIG_PATH}",
            "root", config, step,
        )  # fmt: skip
        self._setup(handle, START_COMMAND, "root", None, self._settings.start_timeout)

    def _setup(self, handle: str, cmd: str, user: str, stdin: str | None, timeout: int) -> None:
        result = self._sdk.run(
            handle, cmd, user=user, timeout=timeout, stdin_data=stdin, max_output=4096
        )
        if result.exit_code != 0:
            raise EnvironmentFault(
                "environment_bootstrap_failed",
                detail=f"exit={result.exit_code} stderr={result.stderr}",
            )

    # ------------------------------------------------------------------ execute

    def execute(self, handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            known = handle in self._live
        if not known:
            raise EnvironmentFault("environment_unknown")
        payload = json.dumps({"credential": credential, "action": action})  # stdin only
        result = self._sdk.run(
            handle, ACT_COMMAND, user=DRIVER_USER, timeout=self._settings.action_timeout,
            stdin_data=payload, max_output=self._settings.max_reply_bytes,
        )  # fmt: skip
        if result.overflow:
            raise EnvironmentFault("environment_reply_too_large")
        try:
            reply = json.loads(result.stdout)
        except ValueError:
            raise EnvironmentFault(
                "environment_error" if result.exit_code else "environment_reply_invalid"
            ) from None
        if isinstance(reply, dict) and isinstance(reply.get("ok"), dict):
            ok: dict[str, Any] = reply["ok"]
            return ok
        code = reply.get("error") if isinstance(reply, dict) else None
        if isinstance(code, str) and _CODE.match(code):
            raise EnvironmentFault(code)  # the driver's own fixed refusal code, passed through
        raise EnvironmentFault("environment_reply_invalid")

    def ping(self, handle: str) -> bool:
        """Does the daemon in this environment still answer? Any fault is a no."""
        try:
            result = self._sdk.run(
                handle, ACT_COMMAND, user=DRIVER_USER, timeout=self._settings.ping_timeout,
                stdin_data='{"ping": true}', max_output=4096,
            )  # fmt: skip
            return bool(json.loads(result.stdout) == {"ok": {"ready": True}})
        except (EnvironmentFault, ValueError):
            return False

    # ------------------------------------------------------------------ destroy

    def destroy(self, handle: str) -> None:
        """Kill the sandbox. Safe to call twice; "not found" is success."""
        with self._lock:
            self._live.discard(handle)
        self._sdk.kill(handle)  # EnvironmentFault("environment_cleanup_failed") on a provider error

    def destroy_task(self, task_id: UUID, attempts_before: int) -> int:
        """Destroy every sandbox of ``task_id`` from an attempt earlier than ``attempts_before``, found by the
        task metadata we put on each one (so ANOTHER process can do it, with no handle). Tries every one, then
        raises if any kill failed: the caller must not call the cleanup done."""
        found = self._sdk.list_running(str(task_id))
        failed = 0
        count = 0
        for sandbox_id, metadata in found:
            try:
                attempt = int(metadata.get("attempt", "0"))
            except ValueError:
                attempt = 0  # not ours to reason about: treated as the oldest attempt
            if attempt >= attempts_before:
                continue
            try:
                self.destroy(sandbox_id)
                count += 1
            except EnvironmentFault:
                failed += 1
        if failed:
            raise EnvironmentFault("environment_cleanup_failed")
        return count

    def _quiet_destroy(self, handle: str) -> None:
        try:
            self.destroy(handle)
        except (
            Exception
        ):  # the provision error is the one that matters; the timeout is the backstop
            logger.warning(
                "e2b cleanup after a failed provision did not complete (details withheld)"
            )

    def live(self) -> int:
        with self._lock:
            return len(self._live)


def _metadata(task: UUID, attempt: int, digest: str) -> dict[str, str]:
    """Everything the provider is told about the workload: nothing that names a tenant or an agent."""
    return {"task": str(task), "attempt": str(attempt), "policy": digest}
