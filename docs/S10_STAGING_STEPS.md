# Staging: apply `wn1_0001` to `ch1_0001` (prepared 2027-01-02)

**Status: all five changes are on staging since 2027-01-02, run by the owner one at a time. The first try, all five at once, failed and undid itself
(see "First try"). Results are at the end.**
Target: Supabase staging `duddzxdyknwjbxcfnhwr`, now at `pl2_0001`, made-up data only. The code that uses these changes is already live
(`6548023`), so nothing has to be deployed. No AI call, no cost.

## What changes
| Change | Task | What it adds | Statements |
|---|---|---|---|
| `wn1_0001` | S10-T01, S9-T07 | Names for workspaces; Studio lists every client | 41 |
| `tm1_0001` | S10-T02 | Owners invite, change and remove people; a history of it | 46 |
| `ac1_0001` | S10-T03 | A name for each person | 28 |
| `nt1_0001` | S10-T04 | What a person has read, and which notifications they want | 22 |
| `ch1_0001` | S9-T04 | A chat can be renamed | 7 |

Each change is one transaction: it happens completely, or not at all. Existing rows keep their values; nobody has a name yet.

## Rehearsal (local PostgreSQL 17, login without superuser rights as on Supabase, 0.15 s added per statement)
| Check | Result |
|---|---|
| Starting numbers | the same as staging now: 56 tables, 230 policies, 52 functions |
| Cut just before the last statement | nothing changed |
| Rollback to `pl2_0001` | structure, rights and every row identical to the start |
| Applied while three callers worked | 21 s; waits up to 5 s; 9 of 155 calls failed with a short error, over about 10 s; no task lost |
| Rollback once a person has a name | refused on purpose; works when no name is stored |

Not rehearsed: Supabase's own DDL hooks. The runner checks them first and refuses, changing nothing, if one differs from its approval. It accepted them
for `pl2_0001` on 2027-01-02.

## First try, 2027-01-02: all five at once
`ERROR: Step 52 (member policy: tm1_memberships_select) failed (sqlstate=40P01); the transaction was rolled back`

`40P01` is a deadlock. `wn1_0001` locks `tenants` until the end of the transaction, then `tm1_0001` wants `memberships`. Every sign-in check of the running
app reads `memberships` first and `tenants` second, so each waited for the other. The rehearsal had no such reader and missed it. With them, locally:

| Way | Result |
|---|---|
| All five in one transaction | failed 3 of 3 times with the same error; structure and rights identical to the start |
| One change at a time | worked 4 of 4 times, 1 to 5 s each; waits up to 3.6 s; 0 of about 6,300 calls failed |

**Rule for later, production too: one change per command while the app runs,** and sign-in checks belong in every rehearsal.

## Step 1: look first (read-only)
In Supabase, staging project, SQL Editor:

```sql
SELECT (SELECT version_num FROM nexoro_migrations.alembic_version) AS version,
  (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname LIKE 'nexoro%' AND c.relkind = 'r') AS tables,
  (SELECT count(*) FROM pg_policies WHERE schemaname LIKE 'nexoro%') AS policies,
  (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname LIKE 'nexoro%') AS functions,
  (SELECT count(*) FROM nexoro.tasks WHERE status IN ('queued', 'running', 'retrying')) AS open_tasks,
  (SELECT count(*) FROM nexoro.subscriptions WHERE state = 'canceled') AS ended_contracts;
```

Expected: `pl2_0001`, 56 tables, 230 policies, 52 functions. **Stop if one differs, or if `open_tasks` is not 0.**

## Step 2: safety copy (read-only for staging)
From `C:\Nexoro-worktrees\prototype\backend` in PowerShell. Use a folder that does not exist yet:

```powershell
& .\.venv\Scripts\python.exe -m tools.restore_hosted dump --pg-bin C:\Nexoro-tools\postgresql-17.11-2\pgsql\bin --out C:\Nexoro-scratch\before-ch1
```

Expected: `copied: ... bytes with the sign-in accounts`. The folder holds secrets: never share it. After this copy, `before-pl2` can be deleted.

## Step 3: apply (own approval)
One at a time, in this order. Go on only after the line `Migrations applied to staging: ... statements, one tx`:

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from pl2_0001 --to wn1_0001
```

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from wn1_0001 --to tm1_0001
```

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from tm1_0001 --to ac1_0001
```

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from ac1_0001 --to nt1_0001
```

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from nt1_0001 --to ch1_0001
```

Expected statements: 41, 46, 28, 22, 7. An `ERROR` line: stop, run the query of step 1 again, do not retry. The changes before it stay, and
the app works with each of them.

## Step 4: check
The query of step 1 again. Expected: `ch1_0001`, 58 tables, 243 policies, 63 functions. `/health` of the API answers 200, `/ready` shows
`database: true` (it answers 503 on staging because the API has no model key), and the worker is Live in Render.

Members and viewers that were added by hand are not shown on the page "Members". This counts them (read-only):

```sql
SELECT m.role, count(*) FROM nexoro.memberships m
WHERE m.role <> 'owner' AND NOT EXISTS (SELECT 1 FROM nexoro.member_events e WHERE e.tenant_id = m.tenant_id AND e.user_id = m.user_id)
GROUP BY m.role;
```

Expected: the one viewer that serves incoming mail for the test client. More than that: look at them before the first client.

## Step 5: test on staging (no AI, no email)
As the owner of the test client:
1. Name the workspace; the name stays after a reload, and "First steps" is complete.
2. Members: the page opens and shows the owner.
3. My account: save a name; it shows on the members page.
4. Notifications: open the bell, mark as read, switch one kind off; all of it stays after a reload.
5. Chats: rename one; the name stays after a reload.

As the admin: Studio lists every client with its name, and a search finds it.

One real invitation sends an email and needs its own approval. Only addresses of the Supabase project team receive it.

## Way back
- **Error during step 3:** nothing to do, it undoes itself.
- **Problem before anyone used it:** the command below, also one change at a time (next: `--from nt1_0001 --to ac1_0001`, and so on). Not
  rehearsed while the app is in use. It refuses once a workspace or person has a name or a member was changed.
  **So step 5 makes going back with this command impossible.** What was read and the chat names do not stop it.

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate rollback --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from ch1_0001 --to nt1_0001
```

- **Last resort:** restore the copy of step 2 into a new Supabase project (`docs/evidence/S8-T08.md`, Part 3).

## Step 6: clean up
After step 5 passed: delete `C:\Nexoro-scratch\before-ch1` and `before-pl2`, and empty the Recycle Bin.

## Results on 2027-01-02
- **Applied:** the owner reported `ch1_0001`, 58 tables, 243 policies, 63 functions: as rehearsed. `/health` answers 200; `/ready` shows `database: true`.
- **Tested with the admin account** in Studio and, as its owner, in the demo client's workspace `030dbfe0-...`. No AI call, no email:

| Check | Result |
|---|---|
| Studio lists every client | 7 clients; the filter "Active" shows 2 |
| Name a client in Studio | saved, shown in the list after a reload and in the client's settings |
| Members page | shows the owner; it took 6 s to load |
| Own name | saved, shown on the members page |
| Notification choice | still off after a reload; switched on again afterwards |
| Bell | opens, shows the old results as read |
| Rename a chat | the new name stays after a reload |
| The test client's owner names the workspace | saved; "First steps" becomes "You are ready" |

- **Tested later the same day:** inviting, changing and removing a person (`docs/S10-T02_TEAM_MEMBERS_DESIGN.md`).
- **Not tested on staging:** a number on the bell; the count of members added by hand (step 4); the worker in Render.
- **Noticed:** the search in Studio covers only the list "Opened in this browser", not "All workspaces".
- **Left behind:** the names "Demo Salon (test)", "Test Barber (test)", "Test Admin" and "Hello test, renamed". So the rollback command now refuses.
