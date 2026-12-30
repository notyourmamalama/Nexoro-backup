# ruff: noqa: E501 - prose docstrings
"""``/opt/nexoro/bin/act``: the command the E2B backend runs for every action. It forwards ONE request
from stdin to the daemon and prints the reply. It holds no key, makes no decision and reads no file.

Exit status 0 with ``{"ok": ...}``; 1 with ``{"error": "<fixed code>"}``. Nothing else is ever written
to stdout, and nothing at all to stderr."""

import json
import socket
import sys
from typing import IO, Any

from app.sandbox.driver_runtime.config import MAX_REQUEST, SOCKET_PATH

CONNECT_TIMEOUT = 5.0
REPLY_TIMEOUT = 35.0  # below the backend's 40 s command timeout
MAX_REPLY = 1_000_000  # a screenshot; see ``E2BSettings.max_reply_bytes``


def _connect(address: Any) -> socket.socket:
    family = socket.AF_UNIX if isinstance(address, str) else socket.AF_INET  # type: ignore[attr-defined,unused-ignore]
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(CONNECT_TIMEOUT)
    sock.connect(address)
    sock.settimeout(REPLY_TIMEOUT)
    return sock


def exchange(payload: bytes, address: Any = SOCKET_PATH) -> dict[str, Any]:
    if len(payload) > MAX_REQUEST:
        return {"error": "request_too_large"}
    try:
        with _connect(address) as sock:
            sock.sendall(payload.rstrip(b"\n") + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
                if len(data) > MAX_REPLY:
                    return {"error": "reply_too_large"}
    except TimeoutError:
        return {"error": "driver_timeout"}
    except OSError:
        return {"error": "driver_unavailable"}
    try:
        reply = json.loads(data.split(b"\n", 1)[0])
    except ValueError:
        return {"error": "reply_invalid"}
    return reply if isinstance(reply, dict) else {"error": "reply_invalid"}


def main(
    stdin: IO[bytes] | None = None, stdout: IO[str] | None = None, address: Any = SOCKET_PATH
) -> int:
    source = stdin if stdin is not None else sys.stdin.buffer
    payload = source.read(MAX_REQUEST + 1)
    reply = exchange(payload, address)
    (stdout if stdout is not None else sys.stdout).write(
        json.dumps(reply, ensure_ascii=False) + "\n"
    )
    return 0 if "ok" in reply else 1


if __name__ == "__main__":
    raise SystemExit(main())
