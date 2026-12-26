# S8-T08: finishing backup, recovery and load (PLAN, 2026-12-26)

Status: **Step 1 done 2026-12-26 (evidence, Part 3); Step 2: run A passed, run B skipped; Steps 3 and 4 not started; nothing bought.** Results so far: `docs/evidence/S8-T08.md`. Targets: `docs/M2_BACKUP_TARGETS_OPTIONS.md`.

Criterion: "Automated backups restore successfully; the worker pool handles concurrent tenants."

| Part | Done | Missing |
|---|---|---|
| Restore | manual copy into a new Supabase project, with sign-in accounts | rehearsing the after-restore steps |
| Automated | nothing | a backup that runs by itself, and a restore of one |
| Load | 6 clients, 30 tasks, 3 workers, offline; 5 clients, 20 tasks, 1 worker on hosted staging | two workers on hosted staging |
| Keys (not in the criterion, needed for RG1/RG2) | nothing | where encryption keys are kept, and a recovery drill |

## Step 1. Restore into a new Supabase project (free)
The free plan allows two active projects per owner; paused ones do not count. The owner checks there is room.
1. Assistant writes one restore script and tests it on the local throwaway database. It refuses to run if the target is the staging project.
2. Owner creates an empty project (same region as staging) and types its password only at hidden prompts.
3. Owner takes a fresh dump of staging: the `nexoro*` schemas, plus the data of Supabase's `auth` schema. Read-only on staging.
4. Restore: Nexoro roles first, then the data, then the sign-in accounts.
5. Check: fingerprint equal to staging; an existing test user signs in on the new project; the isolation tests that can run there pass; time taken.
6. Write the after-restore steps: new context keys, sessions ended, revoked keys and integrations checked.
7. Owner deletes the project and the dump. The dump holds password hashes, email addresses and signing keys, so it never leaves the computer.

Open questions this answers: does Supabase accept the `pg_attver` lines, and do sign-in accounts survive a manual restore? (Its guide does not say.)

## Step 2. Load run on hosted staging (no AI, no email) - run A PASSED 2026-12-26, run B skipped by the owner (evidence, Part 4)
**Facts read (code and staging, read-only):** one worker instance; it takes one task at a time, at most 3 per client before the next client. A process may
open 4 database connections (`DATABASE_POOL_SIZE` 2 + `DATABASE_MAX_OVERFLOW` 2); `nexoro_app` is limited to 10, so API + 2 workers could want 12 at worst.
Queue alert after 10 minutes. Staging has 2 clients, 24 finished tasks and an empty queue.

**Work:** 5 new test clients, 4 tasks each = 20 tasks. Each task has 4 `proposal` steps, and the last 3 make the worker store a short synthetic note marked with its own client
and task. That step type calls no model, tool or outside service, and uses the same claim, lease, isolation and usage path as other tasks.

| Run | Workers | Shows |
|---|---|---|
| A | 1, as deployed | clients take turns; baseline time |
| B | 2 instances for the test only | two workers never take the same task; whether 10 connections are enough |

**Pass, for each run:** 20 of 20 completed; 1 attempt each; no claim left; 60 notes, each once and only in its own client; no client left resting; no failure alert.
In B, both workers did some of the work. Record the total time, longest wait and most connections in use.

**Expected time:** 3 to 7 minutes for A (a guess at 8 to 20 s a task; no task of this kind has run on staging). **Stop** if nothing finishes for 3 minutes
or any task fails.

**Creates:** 5 clients (owner: the platform admin account), 5 Lead Agents, 5 worker service users, 40 tasks, 120 notes, audit rows. **Afterwards** the 5 clients are
suspended. Nothing deletes a client today, so the rows stay on staging.

## Step 3. Automated backups (owner's choice)
| | Supabase Pro | Own scheduled dump |
|---|---|---|
| Cost | from $25 a month; about $35 with a second small project running | $0 to a few dollars a month, depending on where it runs |
| Covers | whole database daily, kept 7 days; sign-in data not stated outright in its guide | what we choose, including sign-in accounts |
| Work | almost none | build, encrypt, store, watch and test it |
| Restore | to a new project from the dashboard (paid plans only) | the Step 1 script |

Recommended: Supabase Pro shortly before the first real client, which matches target B. Since 2026-12-26 this step is its own task,
S8-T10; S8-T08 is VERIFIED without it. File storage and custom role passwords are not in Supabase's daily backups.

## Step 4. Key safekeeping (design first)
`NEXORO_CREDENTIAL_KEY` lives in the service settings, never in the database. Without it, restored client connections cannot be read.
**Done for staging (2026-12-26):** design approved (`docs/S8-T08_KEY_SAFEKEEPING_DESIGN.md`), drill passed (evidence, Part 5). Still open: the re-lock
tool before the first real client, and the production key's own copies and drill.

## Decisions
- D1: do Step 1 now, in a new free project.
- D2: do Step 2 after it.
- D3: when to pay for automated backups.

Sources: https://supabase.com/docs/guides/platform/backups, https://supabase.com/docs/guides/platform/migrating-within-supabase/backup-restore,
https://supabase.com/docs/guides/platform/clone-project, https://supabase.com/docs/guides/platform/billing-on-supabase, https://supabase.com/pricing
