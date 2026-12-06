# Stage 6 Group 1 report (2026-12-05)

Local run: real frontend, API, worker and row-level security, a throwaway PostgreSQL database, a SCRIPTED model,
disposable test accounts. Nothing here is live verification.

## 1. Scope completed
| ID | Title | Result |
|---|---|---|
| S6-T04 | Team view | VERIFIED (local) |
| S6-T05 | Agent detail pages | VERIFIED (local) |
| S6-T11 | File uploads and attachments | VERIFIED (local, scripted model) |
| S6-T12 | Generated artifact access | VERIFIED (local) |
| S6-T01 | Client authentication | IMPLEMENTED — UNVERIFIED (needs a real user) |
| S6-T08 | Results and history | IMPLEMENTED — UNVERIFIED (your decision) |

## 2. Existing work reused
Team, agent, chat, task history and task detail pages; `components/attachments.tsx`; the agents, skills, tasks,
files and connections APIs; existing sign-in, tenant isolation and dev stack. No new route, API, backend path or
dependency.

## 3. Changes made
| File | Reason |
|---|---|
| `frontend/src/lib/api/agents.ts` | Agents showed "Ready" when their tasks could not be read or were waiting for approval |
| `frontend/src/lib/api/agents.test.ts` | Tests for the statuses |
| `frontend/src/components/agent-team.tsx` | Same status fix |
| `frontend/src/components/agent-profile.tsx` | Same status fix |
| `frontend/src/components/use-guard.ts` | Expiry logout is a full page load, so cached customer pages are discarded |
| `frontend/src/app/(workspace)/app/[tenantId]/page.tsx` | Same, for the Sign out button |
| `frontend/src/app/login/page.tsx` | Sign-in screen came back stuck, with the password filled in |
| `docs/PROJECT_STAGES.md` | Statuses, evidence E43 to E48, history, NEXT ACTION, counts |
| `docs/evidence/S6-T{01,04,05,08,11,12}.md`, `docs/evidence/stage6-group1/` | Evidence |

## 4. Tests and browser checks
Browser checks, each named with its outcome, are in the six evidence files. Not passed: S6-T04 "Waiting for approval"
badge (SKIPPED), S6-T05 connected identity (SKIPPED), S6-T08 older request found by search after 100 newer tasks
(FAILED, known limit). All other listed browser and HTTP checks: PASSED as listed there.

Backend (each PASSED):
- `test_pg_documents.py::test_uploads_and_downloads_are_tenant_scoped_and_authenticated`
- `test_pg_documents.py::test_a_report_is_generated_stored_attached_to_the_reply_and_downloadable_only_by_its_tenant`
- `test_pg_documents.py::test_the_lead_sees_only_ready_pages_delegates_selected_pages_and_sources_are_validated`
- `test_integration_auth_rbac.py::test_expired_token_is_401_even_for_a_valid_member[/api/v1/me]`
- `test_integration_auth_rbac.py::test_expired_token_is_401_even_for_a_valid_member[/api/v1/admin/me]`
- `test_integration_auth_rbac.py::test_expired_token_is_401_even_for_a_valid_member[/api/v1/client/tenants/00000000-0000-4000-8000-0000000000a1/me]`
- `test_integration_auth_rbac.py::test_non_member_unknown_and_malformed_tenants_are_indistinguishable`
- `test_auth_authenticate.py::test_expired_token_never_reaches_the_directory`

Frontend: the individual names and outcomes are in S6-T04.md and S6-T05.md (`agents.test.ts`), S6-T01.md
(`session.test.ts`) and S6-T08.md (`task-view.test.ts`, `timeline.test.ts`): each PASSED. Typecheck, lint: PASSED.
No automated test covers the two logout fixes (no DOM test setup). The full suite was not run.

## 5. Evidence
The files above. Screenshots show disposable data and `@test.local` text only; no tokens, cookies, signed links,
real addresses or passwords.

## 6. Tracker changes
| ID | Before → after | Evidence | Limitation |
|---|---|---|---|
| S6-T04 | IMPLEMENTED — UNVERIFIED → VERIFIED | E43 | status read from newest 100 tasks |
| S6-T05 | IMPLEMENTED — UNVERIFIED → VERIFIED | E44 | connected identity not shown; stale text |
| S6-T11 | IMPLEMENTED — UNVERIFIED → VERIFIED | E45 | scripted model only |
| S6-T12 | IN PROGRESS → VERIFIED | E46 | local file storage only |
| S6-T01 | unchanged | E47 | no real user for expiry and isolation |
| S6-T08 | unchanged | E48 | search reaches recent tasks only |

Stage 6: 3 → 7 of 13 verified. Total: 58 → 62 of 108.

## 7. Not proven
- S6-T09: usage cost unavailable; the screen is not built.
- S6-T08: search covers only the newest 100 task rows; matches title and goal only.
- S6-T07: approval permissions and editing a pending action.
- S6-T10: no live integration connection tested.
- S6-T11: use of an attachment by a live model.
- S6-T01: expiry and isolation with a real user; the real Supabase logout call.
- S6-T04/T05: "Waiting for approval" badge and a connected identity in a browser.

Seen and not changed:
- Agent page says no connect button exists, but shows a Connect Agent Identity form (belongs with S6-T10).
- Recent activity shows raw status words and "Consolidate: ..." titles.
- The chat composer scrolls sideways on a 268 px screen.
- A sign-in that returns an already expired token shows no message.

## 8. Decisions for the owner
1. S6-T08: accept as VERIFIED with "searches recent tasks only", or keep open until older history is searchable.
2. S6-T01: run the six real-account steps in S6-T01.md.
3. Approve or decline Group 2 (S6-T02, S6-T09, offline S6-T10).

## 9. Git and environment safety
- Branch `prototype/investor-preview`, HEAD `b813e4ee0a7c9d506a43ca235321e458ffb4f9bb` (unchanged).
- `git status --porcelain`: 101 lines at the start, 114 before this report file (it sits in an already listed folder).
- `git diff --stat`: 53 files, +1611 −200 at the start; 59 files, +1726 −254 now.
- Against the per-file hashes taken at the start, only `docs/PROJECT_STAGES.md` and the workspace page changed; both
  are listed in section 3. The other changed files are new to the list (6 modified, 7 new entries).
- No stash, reset or clean. Test servers stopped; this run's temporary database, files and harness deleted;
  the temporary preview entries removed from `C:\Nexoro\.claude\launch.json`. Older temporary folders left alone.

## 10. External actions
Schema changes: none (the throwaway database ran the existing migrations). Writes to the real development database:
none. Paid model calls: none. E2B spending: none. Real provider connections: none. External actions: none.
Commits or pushes: none. Deployments or restarts of your services: none.
