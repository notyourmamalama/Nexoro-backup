# S8-T09: a viewer service identity for one staging client (DESIGN, 2026-12-25)

Status: **option A approved and built 2026-12-25 (`backend/app/db/seed_viewer.py`), tested locally only. NOT run on staging**; that needs a separate approval.

## Problem
A finished draft becomes a reviewable reply only in `ReplyService.collect`, called by the inbound worker. The worker builds that
only when `NEXORO_WEBHOOK_TARGETS` names a service identity for the client, and the identity must be an active, non-admin user
whose membership in that client is exactly `viewer`. Staging has none and nothing creates one. This corrects
`S8-T09_HOSTED_WORKFLOWS_PLAN.md`, which said the owner-pressed mailbox check was enough: it covers intake only.

The worker's existing service user cannot be reused: it is a `member`, and the code refuses anything but `viewer`.

## Options
| | A. One-off staging tool (recommended now) | B. Staff function, like `enroll_dispatch` |
|---|---|---|
| Change | New command beside `app/db/seed_admin.py`, same guards; no migration | Migration, signed admin claim, API route, targets read from the database |
| Serves | One named staging client | Every client, automatically at creation |
| Risk | Direct owner-level write, once, on staging | Permanent new database function to review |

A is enough for S8-T09. **B is needed before the first real client**, because with A each client needs a manual step and a
redeploy. B stays an open item; it is not part of this change.

## Option A in detail
`python -m app.db.seed_viewer render|apply --tenant-id <uuid> --user-id <new uuid> [--confirm-ref <staging ref>]`

One transaction through the same path as `seed_admin` (hook gate first, migration-head precheck, nothing kept on failure):
1. Act as `nexoro_owner`; switch FORCE RLS off on `users`, `memberships`, `audit_logs` and `tenants` for this transaction only.
2. Refuse unless the client exists and is active, the user id is new, the client has no `viewer` yet, and there is exactly one active platform admin.
3. Insert the user (not an admin), one active `viewer` membership, and one audit row naming the single active platform admin.
4. Check that exactly those rows exist, FORCE RLS is back on, and no policy changed.

Guards: staging only, `--confirm-ref` must match, `render` connects to nothing, and a repeat is refused.
The new user has no sign-in account, so nobody can log in as it. Its id is not a secret.

What the identity can do is unchanged code: read its own client's data and use the narrow service entry points (make a finished
draft reviewable, create the matching send task). It cannot approve, and a send still needs the owner's approval of the exact message.

Tests: rendered SQL and argument refusals; on local PostgreSQL, success, repeat, unknown or suspended client, existing user,
existing viewer, rollback on failure, FORCE RLS restored, and `ServiceIdentities.resolve` accepting the result.

## Turning it on
Set `NEXORO_WEBHOOK_TARGETS=<client id>:<user id>` on the **API and the worker** (the API uses it when an owner edits a reply).
Leave `NEXORO_MAILBOX_PULL_SECONDS` unset if it is not set already: then mail is still fetched only when the owner presses the button.

Undo: remove the variable and redeploy. The unused viewer row stays, does nothing, and is recorded in the audit log.

## Order for the next run (found while tracing the code)
A reply's `blocked_reason` is fixed when the reply is created. If the send skill or `can_send` is missing at that moment, the reply is
created as blocked and cannot be approved as it stands. So **before** the draft runs:
1. The agent holds a skill with the Agent Identity send tool.
2. `can_send` is on for this agent and mailbox. This replaces "off until approval" in the plan. The approval of the exact message remains the control.
3. `NEXORO_PLATFORM_TOKEN_LIMIT` on the worker is raised (the lifetime limit is used up).
4. No deploy is running on the worker. The first attempt on 2026-12-25 ended `lease_expired`, possibly because of a redeploy (not confirmed).
5. A new test email, since the first one's task has failed.

Not checked: anything past this point on the hosted stack. Review, approval and sending have only been proven locally (S4-T13).
