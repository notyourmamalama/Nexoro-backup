# S7-T05: stored pictures and action records (options, 2027-01-01)

**Status: D1 to D7 (the recommended options) approved by the owner on 2027-01-01. Built offline; result in
`docs/evidence/s7-t05-evidence-offline-2027-01-01.md`. Live run: `docs/evidence/s7-t05-live-20270101-run-8f0e2ac116e8/`.**

One difference from D2 as built: the 14 days count from when a picture was **taken**, not from the end of the task. That is the
simpler rule the database itself can enforce. It is never later than approved, and only minutes earlier, since a computer
lives 25 minutes at most.

The task asks: *screenshots and action logs are stored per task for later review.* Someone can then open a finished task and see
what the agent did and what was on its screen.

## Today (checked in the code)

| | What is kept |
|---|---|
| Pictures | **None.** They live in memory for seconds. A task keeps only a picture's fingerprint and size. S4-T17 and S7-T03 left storing them to this decision. |
| The agent's actions | Which tool ran, when, for how long and whether it worked. The input is kept there as a fingerprint only, and the task page does not show these actions. |
| A person's actions during a takeover | Shown on the task page: "clicked at 120, 300", "typed 12 characters". Never the text. |
| Place for files | Only a folder on one computer, for development. On staging the API and the worker run on separate computers and share only the database. |

A stored picture is the most private thing Nexoro would keep: it can show names, messages or account numbers from a client's
website. The rule for every option below: keep as little as the review needs, and delete it for certain.

## Decisions

### D1. Which pictures are kept?

| | Option | Good | Bad |
|---|---|---|---|
| **A** | **Key moments: the picture behind each approval question, the one after each click or text, and the last one. At most 20 per task.** (recommended) | Shows every change the agent made and what the approver was asked about | Reading a page without acting leaves only the last picture |
| B | Every picture the agent takes | Nothing is missing | More private data and storage, little more to learn |
| C | Only the first and the last | Least data | Does not show what happened in between |

If a task reaches 20, the earliest and the newest stay and the page says how many are missing.

**In every option: no picture while a person is in control,** because people type private things there. The first picture after
they hand back is the agent's own and counts again. The agent cannot type into password fields, but other private text on a page
**will** be in a picture. Hiding it automatically is not reliable, so we do not promise it.

### D2. How long are pictures kept?

| | Option | |
|---|---|---|
| A | 7 days | Little time if a problem is noticed late |
| **B** | **14 days after the task ends, then deleted automatically** (recommended) | Enough to answer "what happened last week?" |
| C | 30 days or more | About twice the storage and twice the risk in a data leak |

The written action record stays with the task's history. It holds no screen content.

### D3. Who may see them?

**Recommended: owners and members of the workspace, the same people who may watch the live screen.** Viewers, other clients and
Nexoro staff may not; the server enforces it. The stricter option is owners only, but then a member who approved a click could
not look at it again. **An owner can delete a task's pictures early;** who did it and when is recorded.

### D4. What does the action record say?

**Recommended: the same style as for people:** "The agent opened example.com/search", "clicked at 143, 326", "typed 7
characters". Never the typed text, and web addresses without the part after `?`, which can hold private codes. Shown on the
task page with the pictures beside the matching lines.

### D5. Where are the pictures stored?

| | Option | Good | Bad |
|---|---|---|---|
| **A** | **In the database, in a table of its own** (recommended for now) | Works for API and worker today; the existing client separation protects it; no new company or key | Fills the database; fits a small number of clients |
| B | Amazon S3 | Cheap at any size | Account setup is paused; a new key for the worker; another place that must keep clients apart |
| C | Supabase file storage | Made for files | The worker would need the strongest Supabase key, which our rules forbid |

**Size (estimate):** our simple test page is about 55 KB a picture; I assume 300 KB for a real website. Ten tasks a day with ten
pictures each, kept 14 days, are about 420 MB. So: a limit per picture (1 MB) and **one for each client (200 MB, then the
oldest go first)**. A client as busy as this example would then keep about a week, not 14 days; the page says so. Move to S3 when several clients use desktops daily. The reading and writing sits behind one small interface,
so the move does not touch the rest.

**Pictures stay out of the backups.** A backup copy is locked for 30 days; a deleted picture would live on in it. After a restore
the pictures are gone, the records are not.

### D6. When is it on?

**Recommended: a server switch, off by default.** It goes on for clients only when the contract and privacy text say that
pictures are stored, for how long and in which country. If storing a picture fails, the agent goes on and the page says that a
picture is missing: a full store must not stop a client's work.

### D7. Live proof

One short real machine, no AI: a scripted agent opens the test page, clicks and ends; then the finished task is opened and its
pictures and records are checked. About 1 cent, machine limit 27 to 28. **Own approval when the offline build is done.**

## What it needs

- One new table (a migration), the saving in the worker, a daily clean-up, two API routes (show, delete) and a part on the task page.
- Tests first: what is saved and what is not (a person in control, a switched-off server), the limits, deletion after 14 days,
  another client, a viewer, a failed save. Client separation and deletion also against real PostgreSQL.
- One change to the backup job, which copies every table today: leave the pictures out.
- No new service, dependency or desktop image.
- Applying the migration to staging needs its own approval. Desktops stay off there, so nothing would be stored yet.

## Not in this task

- A video of the screen, and hiding private text in pictures.
- Keeping pictures longer for a dispute ("legal hold"), and different times per client.
- Pictures for Nexoro staff. If support needs one, the client shows it.

## Not checked

The 300 KB is an assumption, not measured on real websites. The legal side (for example informing people whose data may appear)
belongs to the lawyer's review that is still open.
