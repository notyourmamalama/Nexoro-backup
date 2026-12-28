# S8-T10: automatic backups (OPTIONS, 2026-12-27)

Status: **D1 to D4 approved by the owner (2026-12-27); built and tested on this computer; the read-only login exists on staging. Nothing bought, deployed or switched on.** Prices and limits were read from the providers' pages on 2026-12-27.

**Must prove:** "Backups run automatically and one of them restores successfully." Needed before the first real client.
**Targets already chosen for real clients** (`docs/M2_BACKUP_TARGETS_OPTIONS.md`, B): lose at most 24 hours of work, be back within 4 hours.

## Today
- No backup runs by itself. Supabase's free plan includes none.
- A copy made by hand was restored into a new Supabase project, including sign-in accounts (2026-12-26). That tool can be reused.

## What can go wrong, and what helps
| Event | Supabase's own backups | Our own copy, kept elsewhere |
|---|---|---|
| Bad change or deleted rows | yes | yes |
| Supabase project deleted, by mistake or by a thief | **no: its backups are deleted too** | yes |
| Supabase account closed or locked | no | yes |
| The copy itself is stolen | depends on Supabase | the thief gets a locked file |

## Options
| | 1. Supabase Pro only | 2. Our own copy only | 3. Both |
|---|---|---|---|
| Cost a month | from $25; $35 with a second small project | about $1 | about $26 to $36 |
| How often | daily, kept 7 days | we choose; every 6 hours costs about the same as daily | both |
| Survives losing the Supabase project | **no** | yes | yes |
| Work to build | almost none | a small job, storage, an alert and a restore test | same as 2 |
| Restore | from the dashboard, into the same or a new project | our tool, into a new project | either |
| Not included | uploaded files, passwords of our own database roles | the same (uploads are off today) | the same |

**Not offered now:** restore to any chosen minute (point-in-time recovery). It adds $100 a month and replaces Supabase's daily backups. Look again when clients pay.

## Recommendation: 2 now on staging, 3 when the first real client starts
- Option 2 can prove the task for about $1, and it covers the worst case, a lost project.
- Add Supabase Pro for production just before the first client. It is a second, independent backup, and paid projects are never paused; free ones pause after a week without use.
- After the staging test the job can be removed until the first client, so nothing keeps costing money.

## How option 2 would work
1. **Every 6 hours** a scheduled job on Render copies the Nexoro data and the sign-in accounts. It only reads.
2. **It locks the copy** with a public key. The matching private key opens it and is never on Render: it stays in your password manager, plus a sealed paper copy for production. **If that key is lost, the copies are useless.**
3. **It stores the copy at Backblaze B2**, outside Supabase and Render, with a lock that nobody can remove for 30 days, not even you. The job's access key may only add files.
4. **It reports to Healthchecks.io**, as the worker does. If a report is missing, you get an email.
5. **Restore test:** download a copy the job made, open it on your computer, restore it into a new empty Supabase project, compare every table and sign in. Then again every 3 months.

### Where it runs
| | Render scheduled job | GitHub Actions | Your computer |
|---|---|---|---|
| Cost | $1 a month minimum | not checked | free |
| Reliability | made for this | runs can be late or dropped | only when switched on |
| Who else gets the database password | nobody new | GitHub | nobody |

**Choose Render.** The price table does not say which regions offer it; check when setting it up.

### Where it is stored
| | Backblaze B2 | Cloudflare R2 |
|---|---|---|
| Cost | first 10 GB free, then about $7 per 1,000 GB a month | first 10 GB free, then $15 to $18.50 per 1,000 GB |
| Lock against deletion | yes, a mode no user can remove | yes, but the rule itself can be removed |
| A key that can only add files | yes | no |

**Choose Backblaze B2.** Staging's copy was about 0.7 MB, so 30 days of copies is under 100 MB: free.

## Built (local tests)
- **Job:** `backend/app/backup/job.py`, image `backend/Dockerfile.backup` (not built yet: there is no Docker on this computer).
- **Your side:** `backend/tools/backup_open.py` makes the key pair and opens a stored copy; `tools/restore_hosted.py` restores it.
- **Tests:** `backend/tests/test_backup_job.py`, on a local PostgreSQL with a stand-in for Backblaze:
  - copy, lock, store, open and restore into a second database, every compared line equal;
  - the login reads everything and is refused every write tried;
  - a copy is one single moment while people keep adding data;
  - a storage key that can read, delete or unlock files is refused; a failure is reported without details.
- **Changed from the plan:** the job cannot compare its size with the last copy, because its storage key may not read. It refuses an empty copy and
  reports the size with each run instead.

## Proved on staging
- **The read-only login (2026-12-28).** The owner created `backup_reader` with `tools/backup_login.py` and pasted the check's result:
  `PASS: one full copy made, 736387 bytes, and deleted`. The check passes only if the login holds no right to change the Nexoro, sign-in,
  storage or public tables. It reads the whole database, so its password is as sensitive as a backup. To undo: `DROP ROLE backup_reader;`

## Still to prove, on the real services
- That Backblaze's key and 30-day lock work as documented, and that locked copies are cleaned up after 30 days (a rule set on the bucket).
- The image, the schedule, the missed-backup email, and a restore of a copy the job made by itself: only that meets the task.
- **Being back within 4 hours.** The data load took 12 minutes for a tiny database; the steps after it were never practised.

## Things you should know
- **A copy holds personal data and password hashes.** Before real clients, the contract and privacy text must name the storage company, its country and the 30 days.
- **Deleted data stays in the copies** for up to 30 days, and a restore brings it back, so deletions must be applied again.
- **Connected accounts** open after a restore only with the original `NEXORO_CREDENTIAL_KEY`. Keep an old key until the last copy made with it is gone.
- Healthchecks.io's terms for commercial use are still to be confirmed.

## Decisions
| | Question | Recommended |
|---|---|---|
| D1 | Which option? | 2 now, 3 at the first real client |
| D2 | How often, and kept how long? | every 6 hours, 30 days |
| D3 | Where does it run and where is it stored? | Render and Backblaze B2 |
| D4 | After the staging test: keep the job or remove it? | remove it until the first client |

Approving these allows building and testing on this computer only. Creating the Backblaze account, the staging login and the paid Render job each needs its own yes.

## Sources
Supabase: https://supabase.com/docs/guides/platform/backups, https://supabase.com/pricing, https://supabase.com/docs/guides/platform/clone-project,
https://supabase.com/docs/guides/platform/manage-your-usage/point-in-time-recovery. Render: https://render.com/docs/cronjobs, https://render.com/pricing.
Backblaze: https://www.backblaze.com/cloud-storage/pricing, https://www.backblaze.com/docs/cloud-storage-object-lock,
https://www.backblaze.com/docs/cloud-storage-application-keys. Cloudflare: https://developers.cloudflare.com/r2/pricing/,
https://developers.cloudflare.com/r2/buckets/bucket-locks/, https://developers.cloudflare.com/r2/api/tokens/. GitHub:
https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
