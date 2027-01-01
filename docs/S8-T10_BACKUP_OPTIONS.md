# S8-T10: automatic backups (OPTIONS, 2026-12-27)

Status: **D1 to D4 approved by the owner (2026-12-27); storage changed to Amazon S3 by the owner (2026-12-29); built and tested on this computer; the read-only login exists on staging. Nothing bought, deployed or switched on.** Prices and limits were read from the providers' pages on 2026-12-27.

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
3. **It stores the copy at Amazon S3**, outside Supabase and Render, with a lock that nobody can remove for 30 days, not even you. The job's access key may only add files.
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

Backblaze B2 was chosen on 2026-12-27. Its sign-up kept failing for the owner, so on 2026-12-29 the owner switched to **Amazon S3**:
- **Cost:** $0.025 per GB a month in Singapore and $0.005 per 1,000 uploads (AWS price list, 2026-12-29). Staging needs under 0.1 GB: about one cent a month.
- **Lock:** "compliance mode". Nobody can delete a locked copy, not even the account's owner. Closing the whole AWS account is the only exception.
- **Key that can only add files:** yes, `backend/app/backup/backup_store_policy.json`. Amazon does not tell the job what its key may do, so the job tests one thing itself:
  after storing, it tries to read the copy back, and the run fails if that works. A key that could delete is not noticed, but the lock still protects the copies.
- **Choose the Paid plan at sign-up.** The Free plan closes the account after six months, and its data is erased 90 days later.

## PAUSED by the owner on 2026-12-29
The code is ready and tested locally. An AWS account exists on the **Free plan** ($100 credits, about 183 days left on 2026-12-29); no bucket or key was made.
It is AWS's new sign-up, managed at https://settings.aws.com, so the steps below differ from it in these ways:
- **Region:** AWS sets one per project from the country, and it cannot be changed. Singapore is not offered; expect Mumbai (`ap-south-1`). Read it under Project > Overview > Additional Info.
- **Still unknown:** whether Object Lock, an IAM user with an access key and our policy are allowed there. **Test this before upgrading: the upgrade to the Paid plan cannot be undone.**
- **If it works, upgrade before the Free plan ends,** or AWS closes the account. Spending limits start at $20 and pause the project when reached.
- **Two-step sign-in:** Manage security and sign-in > Security > Register device.

## Setting up Amazon S3 (each step needs the owner)
1. **Account:** aws.amazon.com, Paid plan. Turn on two-step sign-in for the main ("root") login. Add a small monthly budget alert under Billing.
2. **Bucket:** S3 > Create bucket. Region Singapore (`ap-southeast-1`), name `nexoro-staging-backups-<random letters>` (no dots), Block all public access on,
   Bucket Versioning on, Advanced settings > Object Lock on. Set no default retention: the job locks each file itself.
3. **Cleaning up:** bucket > Management > Create lifecycle rule, whole bucket: expire current versions after 31 days, permanently delete previous versions after 1 day.
   A second rule: delete expired object delete markers.
4. **Policy:** IAM > Policies > Create > JSON: paste `backup_store_policy.json` with `BUCKET-NAME` replaced twice.
5. **Key:** IAM > Users > Create user without console access, attach only that policy, then create an access key. Keep it in the password manager, never in chat.
6. **The job's settings:** `NEXORO_BACKUP_STORE_KEY_ID`, `NEXORO_BACKUP_STORE_KEY`, `NEXORO_BACKUP_STORE_BUCKET`, `NEXORO_BACKUP_STORE_REGION`.

## Built (local tests)
- **Job:** `backend/app/backup/job.py`, image `backend/Dockerfile.backup` (not built yet: there is no Docker on this computer).
- **Your side:** `backend/tools/backup_open.py` makes the key pair and opens a stored copy; `tools/restore_hosted.py` restores it.
- **Tests:** `backend/tests/test_backup_job.py`, on a local PostgreSQL with Amazon's real client and a stand-in for its network:
  - copy, lock, store, open and restore into a second database, every compared line equal;
  - the login reads everything and is refused every write tried;
  - a copy is one single moment while people keep adding data;
  - a storage key that can read the copy back fails the run; a failure is reported without details.
- **Changed from the plan:** the job cannot compare its size with the last copy, because its storage key may not read. It refuses an empty copy and
  reports the size with each run instead.

## Proved on staging
- **The read-only login (2026-12-28).** The owner created `backup_reader` with `tools/backup_login.py` and pasted the check's result:
  `PASS: one full copy made, 736387 bytes, and deleted`. The check passes only if the login holds no right to change the Nexoro, sign-in,
  storage or public tables. It reads the whole database, so its password is as sensitive as a backup. To undo: `DROP ROLE backup_reader;`

## Still to prove, on the real services
- That Amazon's key, its 31-day limit and the 30-day lock work as documented, and that locked copies are cleaned up after 30 days (a rule set on the bucket).
- The image, the schedule, the missed-backup email, and a restore of a copy the job made by itself: only that meets the task.
- **Being back within 4 hours.** The data load took 12 minutes for a tiny database; the steps after it were never practised.

## Things you should know
- **A copy holds personal data and password hashes.** Before real clients, the contract and privacy text must name the storage company, its country and the 30 days.
- **Pictures of an agent's work are not in the copies (S7-T05).** They live 14 days, a copy 30. After a restore that table is empty; the written record of actions is there.
- **Deleted data stays in the copies** for up to 30 days, and a restore brings it back, so deletions must be applied again.
- **Connected accounts** open after a restore only with the original `NEXORO_CREDENTIAL_KEY`. Keep an old key until the last copy made with it is gone.
- Healthchecks.io's terms for commercial use are still to be confirmed.

## Decisions
| | Question | Recommended |
|---|---|---|
| D1 | Which option? | 2 now, 3 at the first real client |
| D2 | How often, and kept how long? | every 6 hours, 30 days |
| D3 | Where does it run and where is it stored? | Render and Backblaze B2 (changed to Amazon S3 on 2026-12-29) |
| D4 | After the staging test: keep the job or remove it? | remove it until the first client |

Approving these allows building and testing on this computer only. Creating the storage account, the staging login and the paid Render job each needs its own yes.

## Sources
Supabase: https://supabase.com/docs/guides/platform/backups, https://supabase.com/pricing, https://supabase.com/docs/guides/platform/clone-project,
https://supabase.com/docs/guides/platform/manage-your-usage/point-in-time-recovery. Render: https://render.com/docs/cronjobs, https://render.com/pricing.
Backblaze: https://www.backblaze.com/cloud-storage/pricing, https://www.backblaze.com/docs/cloud-storage-object-lock,
https://www.backblaze.com/docs/cloud-storage-application-keys. Cloudflare: https://developers.cloudflare.com/r2/pricing/,
https://developers.cloudflare.com/r2/buckets/bucket-locks/, https://developers.cloudflare.com/r2/api/tokens/. Amazon:
https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html, https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html,
https://aws.amazon.com/s3/pricing/. GitHub:
https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
