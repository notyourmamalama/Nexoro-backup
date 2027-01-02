# Staging: apply `tk1_0001`, `ev2_0001` and `pl2_0001` (prepared 2027-01-01)

**Status: applied to staging by the owner on 2027-01-02 and tested in part (results at the end). Step 6 is open.**
Target: Supabase staging `duddzxdyknwjbxcfnhwr`, made-up data only. Code: commit `914bc9c`. No AI call, no cost.

## What changes
| Change | What it adds |
|---|---|
| `tk1_0001` | A task can be paused; the history can say who paused it or used the agent's computer |
| `ev2_0001` | A table for pictures of an agent's work, kept 14 days. It stays empty: `NEXORO_TASK_EVIDENCE` stays off |
| `pl2_0001` | Studio can read a client's plan and the plan list; a client suspended by hand stays suspended |

All three are 72 statements in one transaction: all of them happen, or none.

## Rehearsal (local PostgreSQL 17, login without superuser rights as on Supabase, 0.15 s added per statement)
| Check | Result |
|---|---|
| Cut just before the last statement | nothing changed |
| Rollback to `pl1_0001` | structure, rights and every row identical to the start |
| Applied while three callers worked | 11.5 s; waits up to 5 s; 6 of 86 calls failed with a short error; no task lost |
| Suspended by hand, then contract set to active | stays suspended |
| Contract ended after the change, then active | closes, then opens |
| **Contract ended BEFORE the change, then active** | **stays closed: open it by hand in Studio** |
| Rollback while an ended contract keeps a client closed | refused on purpose; works after the contract is active again |

Not rehearsed: Supabase's own DDL hooks. The runner checks them first and refuses, changing nothing, if one differs from its approval.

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

Expected: `pl1_0001`, 55 tables, 224 policies, 49 functions. **Stop if one differs, or if `open_tasks` is not 0.** Note `ended_contracts`.

## Step 2: safety copy (read-only for staging)
From `C:\Nexoro-worktrees\prototype\backend` in PowerShell. Use a folder that does not exist yet:

```powershell
& .\.venv\Scripts\python.exe -m tools.restore_hosted dump --pg-bin C:\Nexoro-tools\postgresql-17.11-2\pgsql\bin --out C:\Nexoro-scratch\before-pl2
```

Expected: `copied: ... bytes with the sign-in accounts`. The folder holds secrets: never share it, and delete it in step 6.

## Step 3: apply
Nobody should use staging for a minute.

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate apply --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from pl1_0001 --to pl2_0001
```

Expected: `Migrations applied to staging: 72 statements, one tx`. An `ERROR` line: stop, run the query of step 1 again, do not retry.

## Step 4: check
The query of step 1 again. Expected: `pl2_0001`, 56 tables, 230 policies, 52 functions. Then `/health` of the API answers 200, `/ready` shows `database: true` (it answers 503 on staging because the API has no model key, as before), and the worker is Live in Render.

## Step 5: test on staging with a made-up client (no AI)
1. Studio shows the client's present plan and the plan list.
2. Contract active: the client's workspace opens. Ended: it closes. Active again: it opens.
3. Suspend the client by hand, set the contract to active: it stays suspended. Open it by hand.
4. Plan with at most 1 agent: adding one more agent is refused. This is the API's half of S8-T03.
5. The worker's half of S8-T03: a plan with 1 task at a time makes the second task wait. Use tasks without AI.

Then record the results. The owner decides on S8-T01 and S8-T03.

## Way back
- **Error during step 3:** nothing to do, it undoes itself.
- **Problem afterwards:** the command below. It refuses once a task was paused, a picture or action was stored, or an ended contract keeps a client closed.

```powershell
& .\.venv\Scripts\python.exe -m app.db.migrate rollback --env staging --confirm-ref duddzxdyknwjbxcfnhwr --from pl2_0001 --to pl1_0001
```

- **Last resort:** restore the copy of step 2 into a new Supabase project (`docs/evidence/S8-T08.md`, Part 3).

## Step 6: clean up
After step 5 passed: delete `C:\Nexoro-scratch\before-pl2` and empty the Recycle Bin.

## Results, 2027-01-02 (web and API at commit `6548023`)
| Step | Result |
|---|---|
| 1 | `pl1_0001`, 55 tables, 224 policies, 49 functions, 0 open tasks, 0 ended contracts (owner's output) |
| 2 | `copied: 740462 bytes with the sign-in accounts`; the copy was read from start to end, 55 tables with data. Not restored |
| 3 | `Migrations applied to staging: 72 statements, one tx` (owner's output) |
| 4 | Numbers match (reported by the owner). API: `/health` 200, `/ready` has `database: true`. Client pages open |

**Step 5,** in the browser with the admin's own demo client `030dbfe0`, which had no plan, contract or limits before. No AI call:

| Check | Result |
|---|---|
| New plan "Test plan", contract active | Studio shows the plan, the contract and the limits; the workspace opens |
| Contract ended (needs the typed word END) | Studio says "Closed because its contract ended"; the client cannot open the workspace |
| Contract active again | the workspace opens |
| Suspended by hand, then contract set to active | stays suspended and closed; opens after "Reactivate" |

**Left behind:** "Test plan" (no longer offered), and an active contract without limits on that demo client. Neither can be deleted in Studio.

**Not tested on staging:** the limit on agents (an owner has no button for it), mailboxes switched off (needs a real mail account), and the worker
holding back a second task. So S8-T03 stays open there.

**Seen:** the owner of a closed workspace reads "You are not a member of it, or the address is wrong", which does not say that it is closed.
