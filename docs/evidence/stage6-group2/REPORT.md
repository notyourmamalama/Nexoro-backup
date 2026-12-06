# Stage 6 Group 2 final report (2026-12-05)

All checks are local: throwaway PostgreSQL, disposable accounts, scripted model, fake provider. Nothing is live.

## A. Task results
| Task | Previous | Final | Verification scope |
|---|---|---|---|
| S6-T02 Dashboard | IMPLEMENTED — UNVERIFIED | IMPLEMENTED — UNVERIFIED | OFFLINE-TESTED, BROWSER-VERIFIED (local); no notifications feature |
| S6-T09 Usage | NOT STARTED | IMPLEMENTED — UNVERIFIED | OFFLINE-TESTED, BROWSER-VERIFIED (local); usage only, no spend |
| S6-T10 Integrations | IN PROGRESS | IN PROGRESS | OFFLINE-TESTED, MOCK-VERIFIED, BROWSER-VERIFIED (local); key-based accounts only |

## B. What already existed
- T02: tasks and approvals APIs, the team panel (S6-T04), the workspace page, backend isolation tests.
- T09: usage summary and records APIs, the usage service and its tests. No customer screen.
- T10: connection, reconnect, revoke and expire routes with tests; `MockChat` fake provider; an agent identity panel.

## C. Files created or changed
| File (`frontend/src/` unless shown) | Why |
|---|---|
| `lib/api/dashboard.ts`, `dashboard.test.ts` (new) | T02 counting logic and tests |
| `components/dashboard.tsx`, `dashboard-view.tsx` (new) | T02 loading and states |
| `app/(workspace)/app/[tenantId]/page.tsx` | T02 adds the dashboard |
| `components/usage-view.tsx`, `usage-view.test.ts` (new) | T09 screen and tests |
| `app/(workspace)/app/[tenantId]/usage/page.tsx` (new) | T09 route |
| `components/integrations-view.tsx`, `integrations-view.test.ts` (new) | T10 screen and tests |
| `app/(workspace)/app/[tenantId]/integrations/page.tsx` (new) | T10 route |
| `components/workspace-nav.tsx` | Usage and Integrations links |
| `lib/api/agents.ts` | T10: removed a now-false "no connect button" sentence |
| `docs/PROJECT_STAGES.md`, `docs/evidence/` | Tracker, evidence, screenshots, this report |

## D. Named tests
Every test is listed with its own outcome in `../S6-T02.md`, `../S6-T09.md` and `../S6-T10.md`. No FAILED, ERROR or
SKIPPED automated test in the focused runs. SKIPPED browser checks: loading state (T02, T09, T10) and empty list (T10),
covered by render tests only. The full suite was not run.

One invalid run, rerun: T10's first tenant-isolation check got 401 because the harness had not seeded the second tenant.

## E. Evidence
`../S6-T02.md` (E49), `../S6-T09.md` (E50), `../S6-T10.md` (E51); screenshots `t02-*`, `t09-*`, `t10-*` in this folder.
Disposable data only; no credential, token or key appears in them.

## F. Limitations
- T02: "notifications" do not exist; the owner decides whether pending approvals satisfy it.
- T09: no price list, so no spend; token counts are from the scripted model.
- T10: no OAuth connect (no callback page) and no OAuth reauthorise (no backend route), so Gmail cannot be connected
  from the app. Live integrations untested. A provider rejecting a key does not by the reconnect path mark it expired.
  If provider revocation fails, the API still wipes the credential and reports success.
- Member and viewer screens for T10 were not checked in the browser.

## G. Statuses and next action
As in A. S6-T01 and S6-T08 remain IMPLEMENTED — UNVERIFIED. NEXT ACTION: review this report; decide on notifications
(T02) and on building OAuth connect (T10).

## H. Repository
- Branch `prototype/investor-preview`, HEAD `b813e4ee0a7c9d506a43ca235321e458ffb4f9bb`, stash empty.
- `git status --porcelain`: 128 entries (preflight 114). The 14 new entries are the files in C; none disappeared.
- `git diff --stat`: 59 files, 1758+/262− (preflight 1726+/254−); untracked files are not counted there.
- Of the files already uncommitted at preflight, only four changed: the tracker, the workspace page, `agents.ts` and
  `workspace-nav.tsx`, all for Group 2. All other preflight hashes match.
- Temporary harness entries were added to `C:\Nexoro\.claude\launch.json` and removed again.

## I. Confirmations
No schema change or migration; no write to the real development database or real account; no paid model call; no E2B;
no real provider connection or disconnection; no external approval action; no commit, push or deployment. The only
services started and stopped were this work's own disposable local ones.
