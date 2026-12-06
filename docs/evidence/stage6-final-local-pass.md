# Stage 6 final local pass (2026-12-05)

**Setup:** local production build of the web app, real API and worker, throwaway PostgreSQL, SCRIPTED model, loopback
stand-in sign-in, two disposable owner accounts (`tools/dev_stack_two.py --fake-sign-in`). No live provider, no real
account, no message sent, no action executed. The stack and its two temporary folders were removed afterwards. No
screenshots were kept.

## Customer workflow in the browser
| Step | Result |
|---|---|
| Sign in, workspace, dashboard, team | PASSED |
| Open a conversation, attach a text file (set on the file control by script; OS picker not used) | PASSED |
| Send a request to the Lead; progress shown to "Complete" | PASSED |
| Result quotes the attached file; PDF listed under the message and on the task (not downloaded this time) | PASSED |
| "Result ready" notification opens the task: result, specialist result, file, steps, activity | PASSED |
| History: 116 requests, 50 then 100 then all, no duplicate after a refresh; search and each filter; no-match text | PASSED |
| The earlier request, outside the newest 100, reached by "Load older tasks" and by search | PASSED |
| Loading state on the workspace home (API calls delayed by script) | PASSED |
| 375 px wide: history and home, no sideways scrolling | PASSED |
| Team, Usage, Integrations, Approvals, Replies pages open | PASSED |
| "Send to the Lead Agent" and "Open a conversation" usable after Back; text box empty | PASSED |
| Two clicks on Send: button disabled after the first, one conversation made | PASSED |
| Sign out lands on `/login` with no stored session | PASSED |
| Approval: open, review exact action, edit reply, approve or reject, recorded actor | NOT RE-RUN; see E52 (`S6-T07.md`), fixtures, same day |

Console: no uncaught error or warning seen; the 404 entries are the refused cross-tenant reads and a stale tab.

## Two customers
B, after A signed out in the same tab: no A content on home, history, usage or integrations; A's task and history
addresses show "That could not be found." Over HTTP, B on A's task list, search, cursor, task, result, integrations,
connections and usage: 404. Back-button repaint was covered by the earlier S6-T01 run, not repeated.

Not covered in a browser here: member and viewer roles (backend and render tests only).

## Offline checks
- Backend, 15 focused files (approvals, computer guard, connections, OAuth, connectors, tasks, history, RBAC, routes,
  redaction): 351 passed. `test_pg_integration.py -k "history or rls"`: 4 passed.
- Frontend: `vitest run src/lib src/components` 142 passed; typecheck, lint, Prettier clean; production build passed.
- `ruff check` and `ruff format --check` on the 82 changed or new backend Python files; `mypy app` (246 files): clean.
- Full backend suite: not run.

## Found, not changed
- A chat request's title is "Reply: " plus the start of the message, and its description is empty. History search
  matches title and description, so words late in a chat request are not found, and the task page's "Goal" shows the
  shortened title.
