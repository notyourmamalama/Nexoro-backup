# S8-T08: finishing backup, recovery and load (PLAN, 2026-12-26)

Status: **Step 1 done 2026-12-26 (evidence, Part 3); Steps 2 to 4 not started; nothing bought.** Results so far: `docs/evidence/S8-T08.md`. Targets: `docs/M2_BACKUP_TARGETS_OPTIONS.md`.

Criterion: "Automated backups restore successfully; the worker pool handles concurrent tenants."

| Part | Done | Missing |
|---|---|---|
| Restore | manual copy into a new Supabase project, with sign-in accounts | rehearsing the after-restore steps |
| Automated | nothing | a backup that runs by itself, and a restore of one |
| Load | 6 clients, 30 tasks, 3 workers, offline | the same on hosted staging |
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

## Step 2. Load run on hosted staging (free, no AI, no email)
Several synthetic clients, each with small fixed tasks, run at the same time by the staging worker. Pass: every task completes once, none mixes clients,
no alert except the queue alert if tasks wait over 10 minutes. The task and client numbers are proposed after reading the staging limits
(one small worker, 10 database connections). Creates synthetic clients on staging; needs its own approval.

## Step 3. Automated backups (owner's choice)
| | Supabase Pro | Own scheduled dump |
|---|---|---|
| Cost | from $25 a month; about $35 with a second small project running | $0 to a few dollars a month, depending on where it runs |
| Covers | whole database daily, kept 7 days; sign-in data not stated outright in its guide | what we choose, including sign-in accounts |
| Work | almost none | build, encrypt, store, watch and test it |
| Restore | to a new project from the dashboard (paid plans only) | the Step 1 script |

Recommended: Supabase Pro shortly before the first real client, which matches target B. Until then the "automated" half stays open and S8-T08 stays
IN PROGRESS. File storage and custom role passwords are not in Supabase's daily backups.

## Step 4. Key safekeeping (design first)
`NEXORO_CREDENTIAL_KEY` lives only in the service settings. Without it, restored client connections cannot be read. Needs a short design, then a drill.

## Decisions
- D1: do Step 1 now, in a new free project.
- D2: do Step 2 after it.
- D3: when to pay for automated backups.

Sources: https://supabase.com/docs/guides/platform/backups, https://supabase.com/docs/guides/platform/migrating-within-supabase/backup-restore,
https://supabase.com/docs/guides/platform/clone-project, https://supabase.com/docs/guides/platform/billing-on-supabase, https://supabase.com/pricing
