# S8-T04 staging: hook approval review package (DRAFT, not an approval)

Status: evidence for a human review. Nothing here is an approval. No approval record exists
for these hashes, and `ddl_hook_policy.py` and `DECISIONS.md` are unchanged.

## Why this exists

`python -m app.db.migrate apply --env staging` was refused by the T9 gate:
`6 attention and 6 unknown`. Staging (project `duddzxdyknwjbxcfnhwr`, PostgreSQL 17) holds six
Supabase hook functions whose text differs from the approvals made on nexoro-test on
2026-11-16 (`docs/evidence/r7-test-2026-11-16/definitions_3.json`). Migrations `dp1_0001`,
`dk1_0001` and `pl1_0001` cannot be applied to staging until the gate passes.

## What changed (read-only comparison, staging now vs the approved text)

| Function (schema `extensions`) | Approved sha256 | Staging sha256 | Change |
|---|---|---|---|
| `set_graphql_placeholder` | b0cadab8...bbcec | ad05e527...e44c | `SET search_path` only |
| `grant_pg_cron_access` | eb3fa2e8...34b4c | e4f7cfad...acc0 | `SET search_path` only |
| `grant_pg_graphql_access` | 9ec845ad...f68 | 6919041a...d6ac | `SET search_path` only |
| `grant_pg_net_access` | e38c4060...184 | 5fabbc97...4b54 | `SET search_path` only |
| `pgrst_ddl_watch` | 2b4b5d70...94b1 | c582bd3b...43a8 | search_path, new `obj_schema` logic |
| `pgrst_drop_watch` | 3a269613...6593 | c9092abacaa8...4aa6 | search_path, new `obj_schema` logic |

Full hashes and the line diffs are in the scratchpad file
`C:\Users\HP\AppData\Local\Temp\claude\s\382618006407\scratchpad\staging_hook_diff.txt`.

1. `SET search_path TO ''` became `SET search_path TO 'pg_catalog', 'pg_temp'` in all six.
   `pg_temp` is last, so temporary objects cannot shadow catalog names. This is why the
   old `invoker search_path` finding disappeared and the six old dispositions are now stale.
2. `pgrst_ddl_watch` and `pgrst_drop_watch` (the only two that fire during our migrations):
   they compute `obj_schema` (for triggers and rules, the schema of their table) and now
   skip `NOTIFY pgrst, 'reload schema'` for objects in `pg_temp`, `auth`, `realtime`,
   `_realtime` and `storage`. They still only run `NOTIFY`. They touch no Nexoro schema.

## Reviewer's assessment (mine, for the human reviewer to confirm or reject)

The changes look like Supabase hardening and a bug fix, not a widening of power. Nothing was
verified beyond the text and the inspection's own checks (owner `supabase_admin`, SECURITY
INVOKER, fixed search_path, no untrusted role reaches a superuser). I cannot approve this.

## What the procedure still needs (DECISIONS.md "Hook approval procedure (M3)")

1. Read each definition and its sha256 in the Supabase SQL editor inside
   `BEGIN READ ONLY; ... ROLLBACK;`, outside Nexoro's tooling. The export script is generated
   by `python -m app.db.hook_evidence export-a` (then `export-b --stage-a a.json`).
2. Review the text in full (the diff above is the shortcut, not the review).
3. Hash the saved text locally with `backend/tools/approval/fingerprint.py`.
4. All three hashes must match: local, SQL editor, inspection report.
5. Verify the other bound properties from the raw catalog rows.
6. Add the new approvals to `ddl_hook_policy.py` with records in `DECISIONS.md`, in a
   commit approved by a person other than the reviewer. Remove or replace the six stale
   `invoker search_path` dispositions.

The approval would cover the staging project only.
