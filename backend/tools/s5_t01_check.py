# ruff: noqa: E501, S310
"""S5-T01 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL):
who may call the admin route, and what a staff token does NOT get. Loopback only. Exit code 1 if any check failed.

    cd backend; $env:PYTHONPATH = "."; .\\.venv\\Scripts\\python.exe tools/s5_t01_check.py"""

import urllib.error
import urllib.request

from tools import dev_stack as stack
from tools import dev_stack_two as two
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

API = "http://127.0.0.1:8000"
ADMIN = f"{API}/api/v1/admin/me"


def status(url: str, token: str | None, **headers: str) -> int:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", **headers} if token else headers)  # fmt: skip
    try:
        with urllib.request.urlopen(request) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)


def main() -> int:
    staff, a, b = (sign_in(e) for e in (two.STAFF_EMAIL, *two.TEST_EMAILS))
    code, body = call("/api/v1/admin/me", staff, base=API)
    check("staff token: 200 and flagged as staff", code == 200 and body["is_platform_admin"] is True, (code, body))  # fmt: skip
    check("client owner A: 403", status(ADMIN, a) == 403)
    check("client owner B: 403", status(ADMIN, b) == 403)
    check("no token: 401", status(ADMIN, None) == 401)
    check("an unknown token: 401", status(ADMIN, "not-a-token") == 401)
    check("an admin claim in a header or query changes nothing", status(ADMIN, a, **{"X-Is-Platform-Admin": "true", "X-User-Role": "admin"}) == 403 and status(f"{ADMIN}?is_platform_admin=true", a) == 403)  # fmt: skip
    tenant = f"{API}/api/v1/client/tenants/{stack.TENANT}"
    check("staff has no standing in a client's workspace", all(status(f"{tenant}/{p}", staff) in (403, 404) for p in ("agents", "tasks", "approvals")))  # fmt: skip
    check("the client owner still reads its own workspace", status(f"{tenant}/agents", a) == 200)
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
