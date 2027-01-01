# S7-T05: stored pictures and action records (offline, 2027-01-01)

Scripted model and desktop. **No call to E2B or to a model provider.** Decisions: `docs/S7-T05_EVIDENCE_OPTIONS.md`, D1 to D7
approved by the owner.

## What works

- **The task page shows what the agent did:** "The agent clicked at 300, 200", "typed 7 characters", "opened example.com/search".
  Never the typed text, and no address after `?`.
- **Pictures of key moments stand beside those lines:** the screen behind each approval question, the one after each click or
  text, and the last one. At most 20 per task (the first 10 and the newest 10 stay); the page says how many are missing. A
  person's own use of the computer makes none.
- **Owners and members may look.** The API and the database both refuse viewers and other clients; there is no route for
  Nexoro staff. An owner can delete a task's pictures early; the history records who and when.
- **14 days, then gone.** The database itself hides a picture after 14 days, and the worker deletes it within about an hour while it
  runs, for suspended clients too, and also where the switch is off.
- **Limits:** 1 MB per picture; 200 MB per client, then the client's oldest go first.
- **Off by default** (`NEXORO_TASK_EVIDENCE`). If saving fails, the agent goes on and the page says "A picture could not be saved". If the database
  refuses that line as well, only the worker's log says so.
- **Backup copies leave the pictures out.** The restore comparison knows that.

One new migration, `ev2_0001` (one table, one clean-up function, two new event kinds). **It is not applied anywhere except in
throwaway test databases.** No new service, dependency or desktop image.

**One difference from D2:** the 14 days count from when a picture was taken, not from the end of its task. That is never later than
approved, and minutes earlier at most, because a computer lives 25 minutes at most.

## Checks

- New: `tests/test_evidence.py` (20 tests: runner, real API routes) and `tests/test_pg_evidence.py` (9 tests on real PostgreSQL
  17: separation of clients and roles, limits, deletion, suspended client, the real worker's setup, rollback). The backup test
  now stores a picture first and shows that the restored copy has none.
- 71 related offline test files: 2,108 passed, 41 skipped, 1 failed: the list of all API routes did not know the new ones; corrected, its file
  passes. Related real-database files pass. One of them failed first because the worker's watcher no longer returned its count; corrected and run again.
- ruff, format and mypy (288 files) clean. Web app: lint, types, format, 245 tests and the build pass.
- In the browser, with the built web app, the real routes and a made-up machine: five pictures beside the right lines, also at
  phone width; an owner deleted them, and the page and the history say so.

## Not shown

- A real machine (D7: one short machine without AI, own approval), staging, and the full backend suite.
- Private text in a picture is not hidden. The page says so.
- Backups that Supabase makes itself are outside our backup job: whether the plan has them, and for how long, must be checked
  before the switch goes on for a client.
- The 200 MB and 1 MB limits were tested with small made-up pictures, not with a full database.
