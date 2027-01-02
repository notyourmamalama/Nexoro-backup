# S10-T01 Workspace name, with S9-T07 the client list in Studio (design, 2027-01-01)

**Status: D1 to D5 approved by the owner and built on 2027-01-01. On staging since 2027-01-02 (`docs/S10_STAGING_STEPS.md`).** Only made-up data until production.

## Today
- A workspace has an id, a state and a date (`nexoro.tenants`). No name is stored anywhere.
- Clients see `Workspace 030dbfe0` in the account menu and the workspace chooser, and the full id in Settings. Studio shows ids in about ten lists.
- Studio knows only workspaces opened in the same browser. The list function for all clients is designed and was tried out, not built
  (`STUDIO_WORKSPACE_LIST_DESIGN.md`).

## What people get
- **Client:** the company name in the account menu, the chooser and Settings. An owner changes it in Settings.
- **Staff:** a name field when creating a client, "Change name" on the client's page, and a list of all clients with name, state and date.
- **No name yet:** the short id, as today. Existing clients keep working.

## Decisions for the owner
| | Question | Proposal | Why |
|---|---|---|---|
| D1 | Who may change the name? | The workspace's owner, and Nexoro staff. Members and viewers only see it. | The client knows its name best; staff set it on day one. |
| D2 | Is a name needed to create a client? | Yes, for new clients. | Otherwise the list fills with ids again. |
| D3 | May two clients have the same name? | Yes. Studio shows the short id beside the name. | Two companies can share a name. Refusing it would also tell one client that the other exists. |
| D4 | Is the old name kept? | Yes: who changed it and when. Staff changes are also in the audit log. | Helps with mix-ups and disputes. |
| D5 | Build the client list (S9-T07) together with it? | Yes, in one database change. | Both need the same staff read; one staging step instead of two. |

## How it is built
**Database, one migration `wn1_0001` after `pl2_0001`:**
- New table `nexoro.workspace_names`: workspace, name, who, when. Rows are only added; the newest one is the name, so the history comes free.
- The usual protection: forced row security on the signed context. Every active member reads its own workspace's rows; only role `owner` adds
  one; the application can change or delete none.
- `nexoro_admin.set_workspace_name(tenant, name)`: staff, with the usual signed one-use claim, active-admin check and audit row.
- `nexoro_admin.list_tenants(...)`: as in its design, plus the name and an optional single id for the client's own page.
  This is the first staff rule that sees all workspace rows; the conditions in that design stay.
- Rollback refuses while a name is stored.

**API:**
- `GET` and `PUT /api/v1/client/tenants/{id}/profile` (name only). `/me` is a frozen contract and is not changed; the chooser asks for each of
  the person's own workspaces.
- `PUT /api/v1/admin/tenants/{id}/name`, `GET /api/v1/admin/tenants`, and a required `name` when creating or inviting. The name is stored right
  after the client is created: if that fails, the client exists without a name and Studio says so.

**Name rules, checked by the API and the database:** 1 to 80 characters after trimming, no line breaks, control characters or hidden direction marks.
It is shown as plain text, never written to logs, and **not given to the AI**, so a name cannot carry instructions to an agent.

## Not in it
A logo; the name in the invite email (comes with the own email service); search by name (the list has pages of 50).

## Checks
1. Real PostgreSQL: a second client cannot read or set the name; member and viewer cannot set it; old rows cannot be changed; staff calls
   refuse a non-admin, a disabled admin, a changed or reused claim; upgrade, rollback, upgrade.
2. API and web tests, including hostile names, and a client without a name.
3. Browser on this computer: staff create a client with a name, the owner renames it, Studio shows the new name.

## Result on this computer (2027-01-01)
- Real PostgreSQL: 21 tests for this change and the neighbouring suites (catalog, plans, staff creation, role rules, onboarding) pass. The catalog
  snapshot was regenerated; its difference holds only the additions named above.
- API and migration tests, 246 web tests, types, style checks and the production build pass. The full backend suite was not run again.
- Browser: an owner was refused `!!!`, then saved a name with HTML in it (shown as plain text); staff created a named client and renamed it; the
  chooser, account menu, Settings, Studio list and client page showed the names; both staff changes were in the audit log.
- The same pages on a database without `wn1_0001`: short ids, the list says the service is unavailable, the rest of each page works.
- Known limits: Studio loads the names of the newest 100 clients when it opens, an older client shows its id until its own page or list page was
  read; the number of renames is not limited.
- `tools/staging_smoke.py` and `tools/staging_load.py` now send a name when they create a client: use them only after the new API is live.

## Order on staging (own approval)
First the prepared changes up to `pl2_0001`, then `wn1_0001`, then the new version of API and web. If the code arrives first, name and list show
"not available" and everything else works.
