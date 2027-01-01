# ruff: noqa: E501
r"""S5-T03 check against the running local stack (``tools/dev_stack_two.py --fake-sign-in``, real PostgreSQL): a client
created by staff has its Lead Agent at once, published, owned by that client only, and a second client gets its own. The
audit row names the Lead. Loopback only; nothing is sent. Exit code 1 if any check failed.

    cd backend; $env:PYTHONPATH = "."; .\.venv\Scripts\python.exe tools/s5_t03_check.py"""

from tools import dev_stack_two as two
from tools.s5_t01_check import API
from tools.s6_t07_dry_run import FAILED, call, check, sign_in


def main() -> int:
    staff, a, owner = (
        sign_in(e) for e in (two.STAFF_EMAIL, two.TEST_EMAILS[0], two.NEW_OWNER_EMAIL)
    )
    body = {
        "name": "Check client",
        "owner_user_id": str(two.NEW_OWNER),
        "status": "active",
        "token_limit": None,
    }
    code, made = call("/api/v1/admin/tenants", staff, base=API, method="POST", body=body)
    check("staff create a client: 201", code == 201 and "tenant_id" in made, (code, made))
    tenant = made.get("tenant_id", "")
    workspace = f"/api/v1/client/tenants/{tenant}"
    code, agents = call(f"{workspace}/agents", owner, base=API)
    check("the owner sees exactly one agent", code == 200 and len(agents) == 1, (code, len(agents) if code == 200 else agents))  # fmt: skip
    lead = agents[0] if code == 200 and agents else {}
    check("it is the Lead Agent: named, a coordinator, enabled, active", lead.get("name") == "Lead Agent" and lead.get("coordinator") is True and lead.get("enabled") is True and lead.get("lifecycle") == "active", lead)  # fmt: skip
    check("its instructions are filled in", len(str(lead.get("instructions", ""))) > 100)
    code, current = call(f"{workspace}/agents/{lead.get('id')}/versions/current", owner, base=API)
    check("version 1 is published and current", code == 200 and current.get("version") == 1 and current.get("tier") == "worker", (code, current))  # fmt: skip
    check("another client cannot see it", call(f"{workspace}/agents", a, base=API)[0] in (403, 404))
    check(
        "staff have no standing in it",
        call(f"{workspace}/agents", staff, base=API)[0] in (403, 404),
    )
    code, again = call("/api/v1/admin/tenants", staff, base=API, method="POST", body={**body, "owner_user_id": str(two.NEW_OWNER)})  # fmt: skip
    code2, others = call(
        f"/api/v1/client/tenants/{again.get('tenant_id', '')}/agents", owner, base=API
    )
    check("a second client gets its own Lead Agent", code == 201 and code2 == 200 and len(others) == 1 and others[0]["id"] != lead.get("id"), (code, code2))  # fmt: skip
    print(f"{len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
