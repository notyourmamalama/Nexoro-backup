# M2 backup targets (owner decision 2026-12-25)

Status: **TARGETS CHOSEN; the method behind them is not yet built or tested.** RPO and RTO are the owner's decision
(`SECURITY_PLAN.md` BAK-C7, M2).

## Decision (owner, 2026-12-25)
- **Now (RG0, staging with synthetic data): option A.** Best-effort recovery, on-demand dump and the repeatable drill.
- **Before real customer data (RG1): option B.** RPO 24 hours, RTO 4 hours; Supabase Pro daily backups plus a weekly independent dump
  of all schemas including `auth`, kept encrypted off-platform.
- **Option C (RPO 15 minutes, RTO 2 hours, PITR) is NOT decided.** Revisit before paying clients.
- **Not yet decided or approved:** the Supabase plan for staging and production, any spending, the new-project restore drill, and
  key escrow.
- **B is a target, not a claim.** RG1 stays closed until B's own requirements are met: a tested restore into a new Supabase project
  (including `auth` and the `pg_attver` question), written post-restore revocation steps, a designed and tested key escrow, and a
  dated restore drill. Until then the system has no backup that meets B.

The rest of this file is the original draft of the options.

- **RPO (recovery point objective):** the most data you accept losing, measured in time. "24 hours" means that after a disaster you
  may lose up to the last day of tasks, approvals and conversations.
- **RTO (recovery time objective):** the longest you accept being down while restoring.

## What the drill showed that affects the choice
(`docs/evidence/S8-T08.md`)
- A dump of the `nexoro*` schemas restored cleanly into a clean PostgreSQL once the roles existed, but **a plain dump of a Supabase
  database does not restore on stock PostgreSQL** (597 `pg_attver` column options). The restore target should therefore be a **new
  Supabase project**, not a local or self-hosted database. That path is NOT yet tested.
- **Sign-in accounts are outside the Nexoro dump.** Supabase Auth keeps users and password hashes in its own `auth` schema, which
  my dump did not include. Restoring only the Nexoro data into a new project would leave every client unable to sign in until they
  are re-invited. Supabase's managed backups cover the whole database including `auth`; our manual dump does not. This is a real
  gap in the manual path.
- **A backup holds secrets:** the tenant-context signing keys (regenerable) and, once integrations are connected, encrypted
  credentials. The key that decrypts those credentials (`NEXORO_CREDENTIAL_KEY`, per `app/connectors/crypto.py`) is held in the service configuration, not in the database, so **a database
  restore alone does not make stored credentials usable**: that is the encryption-key escrow item (BAK-C5, BAK-T3), still undesigned.
- Restore order that worked: roles and schemas first (the bootstrap), then the data. A restore revives everything the backup held,
  including revoked keys, so post-restore revocation (BAK-C6) must be a written step.

## What Supabase offers (from its documentation; check the dashboard for the current plan terms and prices)
- Free plan: no automatic backups and no backup downloads. Manual dumps only.
- Pro plan: daily backups kept 7 days. Restore to a new project is a paid feature.
- Point-in-time recovery (PITR): a paid add-on on Pro and above; restore to a chosen second; worst-case recovery point about 2
  minutes per the docs. Enabling PITR turns off the daily backups.
- Sources: https://supabase.com/docs/guides/platform/backups, https://supabase.com/docs/guides/platform/clone-project,
  https://supabase.com/kb/faqs/platform/free-plan-backups
- **Not known:** which plan the staging project is on, and what plan production would use. Please look at **Database → Backups** in the
  dashboard.

## The options

| | A. Staging only (now, RG0) | B. Pilot baseline (RG1) | C. Strong (RG1, paying clients) |
|---|---|---|---|
| Data | Synthetic only | Real pilot customers | Real customers who pay |
| RPO | Best effort (days) | 24 hours | 15 minutes or better |
| RTO | 1 working day | 4 hours | 2 hours |
| Method | On-demand `pg_dump` plus the repeatable drill (done) | Supabase Pro daily backups (7 days) + a weekly independent `pg_dump` of ALL schemas incl. `auth`, kept encrypted off-platform | PITR add-on + a weekly independent `pg_dump` (daily backups are off while PITR is on, so the dump is the second copy) |
| Restore path | Local throwaway (done) | Restore to a new Supabase project, then switch the services | Same, to a chosen point in time |
| Needs from us | Nothing more | Test the new-project restore (incl. `pg_attver` and `auth`); written post-restore revocation steps; key escrow design | B plus a PITR drill and an on-call restore runbook |
| Cost | Free | Supabase Pro plan (check price) | Pro plus the PITR add-on (check price) |
| Drill cadence | Before RG1 | Quarterly, and after any schema change | Monthly |
| Fit | Today | Small pilot where losing a day of work is annoying, not damaging | When losing 15 minutes of approvals or sent-email records would hurt |

## Recommendation
**Choose B for the first pilot, plan C before paying clients, and keep A as today's status.** Reasons: daily backups with a weekly
independent dump are the cheapest setup that survives both a bad migration and a Supabase-side problem. The two jobs that matter
most before any real data are (1) restoring into a new Supabase project including `auth`, and (2) designing the encryption-key
escrow. Neither is done.

## Decisions I need from you
1. Pick A, B or C as the target for each gate (suggest: A now, B for RG1, C when clients pay), or give your own numbers.
2. Confirm which Supabase plan staging is on, and whether you will pay for Pro before real data.
3. Approve, separately and later, the new-project restore drill (it needs a second Supabase project and possibly cost).

## What stays open whatever you choose
BAK-C3 and BAK-C6 on a real new project, BAK-C5 key escrow and BAK-T3 key recovery, BAK-C4 and BAK-T4 (who may read backups),
the isolation suite on a restored database, and the written post-restore checklist.
