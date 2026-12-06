# Customer application: approval inbox, results and navigation (2026-12-05)

**Level of evidence: local end-to-end, scripted development model.** Real frontend, API, worker, RLS and a
throwaway PostgreSQL 17 (`tools/dev_stack.py --auth dev --model scripted`). No paid model call, no provider call,
no external message. Nothing here is live or provider verification, and it says nothing about answer quality.

## Changed (frontend only; no backend, migration or dependency change)

- `/app/<tenant>/approvals`: pending approvals with the exact payload; an owner approves or rejects the digest shown.
  Emails link to their existing review page. No decision is offered when expired, not an owner, self-requested, or
  (approve only) for `computer.*`, whose screen cannot be shown.
- One navigation bar on every workspace page.
- Chat progress: link to task details, a "waiting for your approval" link, plain failure text.
- Task detail: files the request produced; approval link when any part of the request waits.
- Task history: text search over the newest 100 tasks.

## Local browser run (signed in as the dev stack's demo owner)

| Step | Result |
|---|---|
| Login → workspace | Pass (development issuer only; hosted sign-in not exercised) |
| Task to the Lead Agent → chat progress | Pass: delegation to Social Media Agent shown, then the final answer |
| Task detail | Pass: result, specialist result, step, activity trail |
| Uploaded text file → Research Agent → PDF report | Pass (sent through the API); report listed under "Files produced"; content endpoint returned 200 `application/pdf` |
| Task history search | Pass |
| Approval inbox, empty and with two items | Pass: payload shown; one rejected and one approved from the page; the API then reported `rejected` and `approved` |
| Browser console | No errors seen |

**The two approvals were seeded test data**, written with the real repository into the throwaway database, with a
placeholder revoked connection and tasks that were not waiting. They show page → API → database decisions only.
They do **not** show an agent pausing for approval and resuming after a click in this page; that path is covered
by backend tests, not by this run.

## Focused tests

- Frontend `npm test`: 73 passed (9 files), including `approval-view.test.ts`, and new cases in `timeline.test.ts`
  and `task-view.test.ts`.
- `npm run typecheck`, `npm run lint`, `npm run format:check`: pass.
- `backend/tests/test_approvals.py`: 26 passed.
- Full suites not run.

## Not verified

Hosted (Supabase) sign-in; a member or viewer account in the browser; an email approval linked from the inbox; the
in-chat "waiting for your approval" notice in a browser; desktop-width layout (the pane used was narrow); a real
model.
