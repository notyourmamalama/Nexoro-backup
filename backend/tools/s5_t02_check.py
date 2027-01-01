# ruff: noqa: E501
r"""S5-T02 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL):
staff create a client with its owner; that owner signs in and works in it; nobody else can create one. Loopback only.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t02_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API, status
from tools.s6_t07_dry_run import FAILED, call, check, sign_in

CREATE = f"{API}/api/v1/admin/tenants"


def main() -> int:
    staff, a, owner = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.TEST_EMAILS[0], two.NEW_OWNER_EMAIL)
    )
    check(
        "before: the new owner has no account yet (refused)",
        call("/api/v1/me", owner, base=API)[0] in (401, 403),
    )
    body = {
        "name": "Check client",
        "owner_user_id": str(two.NEW_OWNER),
        "status": "active",
        "token_limit": 5000,
    }
    check("a client owner cannot create a client", call("/api/v1/admin/tenants", a, base=API, method="POST", body=body)[0] == 403)  # fmt: skip
    code, made = call("/api/v1/admin/tenants", staff, base=API, method="POST", body=body)
    check(
        "staff create the client: 201 and its id", code == 201 and "tenant_id" in made, (code, made)
    )
    tenant = made.get("tenant_id", "")
    _, me = call("/api/v1/me", owner, base=API)
    mine = [m for m in me["memberships"] if m["tenant_id"] == tenant]
    check("the owner signs in and is the owner of it", [m["role"] for m in mine] == ["owner"], me)
    workspace = f"{API}/api/v1/client/tenants/{tenant}"
    check("the owner reads their workspace", status(f"{workspace}/agents", owner) == 200)
    check("staff have no standing in it", status(f"{workspace}/agents", staff) in (403, 404))
    check("another client cannot see it", status(f"{workspace}/agents", a) in (403, 404))
    check("a bad body is refused: 422", call("/api/v1/admin/tenants", staff, base=API, method="POST", body={"owner_user_id": "x"})[0] == 422)  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
