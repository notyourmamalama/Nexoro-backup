# Evidence manifest (R7 and L-3 / SEC-T8b, nexoro-test)

Created 2026-11-21 by copying files that already existed (originals untouched, byte-identical copies) and by extracting
text and one image from the Claude session transcript. **None of this is independently verified evidence**: the captures
were produced by the project owner in the Supabase SQL editor, and the console output and screenshot are the owner's
own paste. Full SHA-256 values are recorded so any later change is detectable. No credential is included.

| File | SHA-256 | Bytes | Kind | Source |
|---|---|---|---|---|
| `r7-test-2026-11-16/stage_a_3.json` | `846fdedc4caae0ef499208932ebea00bd26f1f87c4b790c4743459690e9c990c` | 175258 | capture (normalized) | integration worktree backend/stage_a_3.json (untracked there) |
| `r7-test-2026-11-16/stage_a_3.raw.json` | `3049391c7690051550ada4f945b6c02071dec599505f170d9f6caa6b2a17c58f` | 211422 | raw SQL-editor export | integration worktree backend/stage_a_3.raw.json (untracked there) |
| `r7-test-2026-11-16/stage_a_3.sql` | `9db0b5c7e52ddb3be935f01a92b7285fdd2576182efde5298634ab61b8a0f57a` | 3619 | query run by the administrator | integration worktree backend/stage_a_3.sql (untracked there) |
| `r7-test-2026-11-16/stage_b_3.json` | `e5476100b9594b3bdb749be1db67bfcf0823cb5f6746cc683bc1d348bdfe8ffc` | 30805 | capture (normalized) | integration worktree backend/stage_b_3.json (untracked there) |
| `r7-test-2026-11-16/stage_b_3.raw.json` | `beca15c929d906490c79a9846398f46dd0c1d0d6f9705355d6255190560c7cf4` | 36625 | raw SQL-editor export | integration worktree backend/stage_b_3.raw.json (untracked there) |
| `r7-test-2026-11-16/stage_b_3.sql` | `34a4b3919de085b9a858b2aeaa6c7c9bd93e7f758ef3b427013549c3bb0a52ce` | 22138 | query run by the administrator | integration worktree backend/stage_b_3.sql (untracked there) |
| `r7-test-2026-11-16/definitions_3.json` | `25c937671b95a4610a987f4b64d0a3d476a4cec1643fc341f2ccd68b281077a7` | 10771 | capture (normalized) | integration worktree backend/definitions_3.json (untracked there) |
| `r7-test-2026-11-16/definitions_3.raw.json` | `e571eacb0e515909b9168f1bc27882b5ebe1fa435954979dd5aa93154c140a8c` | 11260 | raw SQL-editor export | integration worktree backend/definitions_3.raw.json (untracked there) |
| `r7-test-2026-11-16/definitions_3.sql` | `4516b3e4fc09399f7c5489d842e44576244fbd0a331c7fee4d5162f309934f1a` | 479 | query run by the administrator | integration worktree backend/definitions_3.sql (untracked there) |
| `l3-canary-test-2026-11-15/console-output-recovered.txt` | `e8b1aca5d454f4f940255a92cc4e2588ace7db064a661c2b4bb788b1ce170f06` | 4655 | recovered console text (owner-pasted) | transcript f7855637-852f-4795-bc9d-d7b731a3751a.jsonl, lines 10922, 11196, 11294, 11379 |
| `l3-canary-test-2026-11-15/canary-logs-screenshot.png` | `84591cc0941f4954dd144805bfc0f2def95a9d3192e25f58e009074f9fac4518` | 52003 | recovered screenshot (owner, Supabase Postgres logs, 12:39-12:50 on 15 Nov, dashboard time) | transcript f7855637-852f-4795-bc9d-d7b731a3751a.jsonl, line 11405, message timestamp 2026-11-15T07:23:16.758Z |
| `r7-test-2026-11-21/temp_privilege_4.raw.json` | `f796b1056804d3bd05457b913dd385da27d45311b985ebcdac76a320c7310707` | 16934 | owner-pasted raw SQL-editor export (JSON array of one row, column `capture`; CRLF line endings, no BOM) | owner-run, see "Capture record 2026-11-22" below |
| `r7-test-2026-11-21/temp_privilege_4.sql` | `fae8e6fe8742f68452c3ca649f4bd67f9aecc334ae4077dd436a035d557b99dc` | 4442 | the query the owner reports having run (byte-identical copy of `r7-test-2026-11-16/temp_privilege_4.sql`) | copied 2026-11-22 from the 2026-11-16 folder, which is kept |
| `r7-test-2026-11-16/temp_privilege_4.sql` | `fae8e6fe8742f68452c3ca649f4bd67f9aecc334ae4077dd436a035d557b99dc` | 4442 | the query as first saved, before the owner's run (the owner-pasted result is under `r7-test-2026-11-21/`) | written 2026-11-21 by the assistant; byte-identical to the copy listed above |

## Capture record 2026-11-22 (`temp_privilege_4`, TEMPORARY privilege of the five DDL roles)
Written by the assistant from what the files show and what the owner reported. The assistant did not run the query and has no database access. **Not independently verified.**

| Item | Value | Source |
|---|---|---|
| Capture timestamp | **Not recorded.** The file was created empty at 2026-11-22 09:42 and the paste was saved at 09:43 local time (filesystem times, India Standard Time, UTC+05:30). The query ran at an unknown earlier time that day. | filesystem; capture time itself unavailable |
| Operation | One SELECT-only statement (`temp_privilege_4.sql`, one `WITH ... SELECT`), run once in the Supabase SQL Editor; result copied as JSON and pasted unedited into the file | owner-reported |
| Source / environment | The `nexoro-test` Supabase project | **owner-reported only**: the file holds no project reference |
| SQL-editor role | `postgres` | the file's own `session` row (`user_name` and `session_name` both `postgres`); consistent with 2026-11-16, not independently verified |
| Database / server | `postgres` / `server_version_num` `170011` | the file's own `session` row |
| Session mode | `transaction_read_only = off`, `read committed` (a read-write session running a SELECT only, as on 2026-11-16) | the file's own `session` row |
| Exit status | Not applicable: a manual editor export has no process exit code. The owner reports the query returned one row. | owner-reported |
| Files | `docs/evidence/r7-test-2026-11-21/temp_privilege_4.raw.json` and `temp_privilege_4.sql` | this record |
| Bytes preserved | The JSON is exactly as pasted; the assistant read it and did not rewrite, reformat or normalize it | hash above |

Validation (2026-11-22, offline): the JSON parses; one row, one column `capture`, an object with keys `format`=1, `stage`=`temp-privilege`, `session`, `database`, `acl_expanded`, `roles`, `memberships`, `extensions`, `supautils_settings_visible_to_session`, matching the query's output shape; `roles` holds exactly `nexoro_admin_definer`, `nexoro_auth_definer`, `nexoro_owner`, `nexoro_sec_owner`, `postgres`; not empty, not truncated (complete JSON of 16934 bytes).
