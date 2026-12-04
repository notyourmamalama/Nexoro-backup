# S4-T11: owner reconciliation of unresolved drafts (2026-12-02)

Criterion: "An owner can run the lookup and confirm a candidate from the product." Evidence required: HTTP test.
Approved by the owner on 2026-12-02: implementation, and a migration applied to throwaway test databases only. Not approved and not done: applying the migration to the dev database, any live mailbox or provider request,
service launch or restart, commit, push, deploy. Branch `prototype/investor-preview`, HEAD `aded2cb` (uncommitted).
**Scope of verification: offline HTTP tests and PostgreSQL 17 throwaway clusters, with Agent Identity doubled.**

## What was built
- `list_unresolved` on both ledgers (`creating`, `uncertain`, oldest first); `DraftReconciler.unresolved` keeps only rows whose task has ended (completed, failed or cancelled) and `DraftReconciler.resolve` takes the task from the row, never from the caller. Looking and confirming reuse `run` and its rules (one draft in the email's thread within 120 s, exact id confirmed) and `record_reconciled`.
- Owner-only routes: `GET /drafts-unresolved`, `POST /drafts/{event_id}/lookup` (one provider read), `POST /drafts/{event_id}/confirm` (looks again, then records). A body with any other field is refused.
- Migration `dl2_0001` (`app/comms/draft_audit_sql.py`): `reconciled_by`, `reconciled_at` (both or neither), UPDATE grant on those two columns only, rollback refused while any recorded reconciliation exists. Only the confirmation writes them; the draft path never reads them.
- Owner section "Drafts that need your check" on the replies page: "Check mailbox", then "Record this draft" only for a proven candidate.
- Wiring: `create_app(draft_ledger=...)`, set by the production API composition; without a ledger the routes answer 503.

## Tests (named outcomes)
`tests/test_draft_reconcile_http.py` (10 cases PASSED): owner lists, looks up, confirms once (creating and uncertain); a repeat is `already_recorded` with no provider call; a wrong id records nothing and extra fields are 422; `not_found` and `ambiguous` change nothing and stay listed; a task that may still run is neither listed nor looked up; a failed row is `not_unresolved`, an unknown event 404; member and viewer 403, no token 401; another tenant's real owner sees nothing and gets 404. Each asserts only reads reached the provider.
`tests/test_pg_draft_reconcile.py` (5 PASSED): open rows only, per tenant; eight concurrent confirmations record once with the actor and time, a later attempt does not rewrite them, an actor without a time is refused; another tenant records nothing; dl2 grants exactly the two columns and guards its rollback; **a database without dl2 still creates and lists drafts, and only a confirmation fails (nothing changed)**.
Final focused run: `test_route_coverage`, `test_draft_reconcile_http`, `test_pg_draft_reconcile`, `test_migrate_revisions`, `test_alembic_config`, `test_pg_draft_ledger`, `test_draft_ledger`, `test_pg_gmail_mock`: **144 passed**. Earlier run including `test_draft_guard`, `test_draft_planner`, `test_draft_approval`, `test_channels_identity`, `test_pg_revise_route`, `test_production_app`, `test_composition`, `test_rbac_responses`, `test_health`: 206 passed, 1 failed (`test_route_coverage`, fixed, see below). `test_pg_integration` passed in its run; `test_pg_catalog_golden`: 2 passed. Ruff check clean; mypy clean (239 files); `ruff format --check` flags only `tools/mutation/stage_1_2d.py` (not touched).
Frontend: `vitest` 64 passed (3 new in `draft-view.test.ts`), `tsc --noEmit`, ESLint and Prettier clean.

## Changes to existing test expectations (review these)
- `test_migrate_revisions.py`, `test_alembic_config.py`: `dl2_0001` added as the new head.
- `test_route_coverage.py`: the three new routes added, AND `/replies/{reply_id}/review` and `/replies/{reply_id}/revise`, which were already missing from the expected list before this task (earlier uncommitted work).
- `tests/golden/nexoro_catalog.json`: rewritten (+73 lines). It had never recorded `channel_drafts`, so it was already failing since `dl1_0001`. Reviewed difference, all for that table: forced RLS, owner `nexoro_owner`; policies select, insert, update restricted to the tenant; app grants SELECT, INSERT and UPDATE on named columns (including the two new ones); no DELETE.
- `test_pg_gmail_mock.py`: a missing `noqa` comment added (a lint finding left from the S4-T14 work).

## Limitations
- `not_found` and `ambiguous` rows stay unresolved: there is no "nothing was created, retry" action.
- Drafts from before the ledger have no row and are not listed.
- The list filters the oldest 200 open rows by task state.
- A lookup is not audited, only a confirmation. Rows reconciled before `dl2_0001` have no actor.
- Not done: the UI was not run in a browser; no live mailbox lookup; `dl2_0001` is not applied to the dev database, so confirming there fails closed until it is applied; the hosted-database gap (D1) also covers this revision; the test composition (`app/db/composition.py`) does not install a draft ledger, so these routes answer 503 there.
