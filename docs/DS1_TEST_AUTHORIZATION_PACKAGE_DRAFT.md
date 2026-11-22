# DS-1 TEST-only authorization package: DRAFT for the project owner

> **SUPERSEDED (2026-11-21).** This authorization package is kept for history only. Its decisions were taken and
> recorded in `docs/DECISIONS.md` (hook approvals, dispositions, the `supabase-facts` record and the L-3 / SEC-T8b results);
> statements below that approvals or the R7 record are drafts or unset describe the earlier state and are not current.
> See "R7 evidence reconciliation" in `DECISIONS.md` for what is still unverified.

Status: **draft, uncommitted, nothing in it is approved.** Every item marked **[DECISION n]** needs your
explicit approval, rejection or deferral; none is pre-filled. Scope is **nexoro-test only**. Nothing here
authorizes DEV, production, C2, or any change to H-1, R-LT, C2 or Worker C.

Evidence base: `docs/DS1_BOOTSTRAP_APPROVAL.md`, `docs/DS1_SUPABASE_COMPATIBILITY.md`,
`docs/R7_FACTS_RECORD_DRAFT.md`, `docs/HOOK_APPROVAL_RECORDS_DRAFT.md`, `docs/DECISIONS.md` (Stage 1.2
conditions, lines "Conditions before Stage 1.2 can be approved"), the authorized TEST inspection of
2026-11-13, and the committed tools (`python -m app.db.bootstrap`, `python -m app.db.migrate`).

## 1. The 14 statements (execution order) [DECISIONS 1 to 14]

Everything else in the bootstrap is byte-for-byte the approved one (checked by
`tests/test_ds1_bootstrap_approval_diff.py`). Statements 1 to 10 are in the bootstrap's single apply
transaction; 11 to 14 are in the test-only teardown.

| # | Statement | Runs as | Security impact | Decision |
|---|---|---|---|---|
| 1 | `CREATE ROLE nexoro_auth_definer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;` | `postgres` | Adds a fifth role. It cannot log in, has no elevated attribute and no RLS bypass, same as the other owner roles. Its only later powers are the narrow ones in migration `ds1_0001`. | ☐ Approve ☐ Reject ☐ Defer |
| 2 | `GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer, nexoro_auth_definer TO postgres WITH INHERIT FALSE, SET TRUE;` (replaces the 3-role grant) | `postgres` | `postgres` may `SET ROLE` to the new role but never inherits its privileges, exactly as for the other three. Observed: `createrole_self_grant` is empty on both projects, so no automatic inheritance is added. | ☐ Approve ☐ Reject ☐ Defer |
| 3 | `CREATE SCHEMA nexoro_auth AUTHORIZATION nexoro_auth_definer;` | `postgres` | New schema for three lookup functions. Not exposed through the Data API (E1) and closed to API roles by statement 7. | ☐ Approve ☐ Reject ☐ Defer |
| 4 | `GRANT USAGE ON SCHEMA nexoro TO nexoro_auth_definer;` | `nexoro_owner` | Lets the lookup role resolve the identity tables. `USAGE` only, no table rights by itself. | ☐ Approve ☐ Reject ☐ Defer |
| 5 | `GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_auth_definer;` | `nexoro_sec_owner` | Lets the lookup role call the principal verifier. `USAGE` only; it cannot read the signing-key table. | ☐ Approve ☐ Reject ☐ Defer |
| 6 | `SET LOCAL ROLE nexoro_auth_definer;` | `postgres` | Opens the new owner's block (same pattern as the other three). Transaction-scoped. | ☐ Approve ☐ Reject ☐ Defer |
| 7 | `REVOKE ALL ON SCHEMA nexoro_auth FROM PUBLIC, anon, authenticated, service_role;` | `nexoro_auth_definer` | Closes the new schema to everyone but its owner. | ☐ Approve ☐ Reject ☐ Defer |
| 8 | `ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;` | `nexoro_auth_definer` | Functions it creates are not executable by `PUBLIC` by default (D6). | ☐ Approve ☐ Reject ☐ Defer |
| 9 | `ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;` | `nexoro_auth_definer` | Same, for types (D6). | ☐ Approve ☐ Reject ☐ Defer |
| 10 | `GRANT USAGE ON SCHEMA nexoro_auth TO nexoro_app;` | `nexoro_auth_definer` | The application role may reach the three functions; `EXECUTE` itself is granted later by the migration. | ☐ Approve ☐ Reject ☐ Defer |
| 11 | `SET LOCAL ROLE nexoro_auth_definer;` | `postgres` | Teardown only (test projects). | ☐ Approve ☐ Reject ☐ Defer |
| 12 | `DROP OWNED BY nexoro_auth_definer;` | `nexoro_auth_definer` | Teardown only; the existing pre-checks refuse if the role owns anything outside the empty Nexoro schemas. | ☐ Approve ☐ Reject ☐ Defer |
| 13 | `RESET ROLE;` | `postgres` | Teardown only. | ☐ Approve ☐ Reject ☐ Defer |
| 14 | `DROP ROLE nexoro_auth_definer;` | `postgres` | Teardown only; removes the role. | ☐ Approve ☐ Reject ☐ Defer |

**Separate from these 14:** the migration `ds1_0001` (tables, policies, functions and a grant of
`extensions.hmac` to `nexoro_sec_owner`) is a **Stage 1.3** approval, not part of this list.
**[DECISION 15]** ☐ Approve applying `ds1_0001` to nexoro-test after the bootstrap ☐ Reject ☐ Defer.

## 2. SEC-T8b: the missing canary [DECISION 16]

**What it would establish.** The bootstrap sets the `nexoro_app` password by sending a client-computed
SCRAM-SHA-256 verifier as a bound parameter to a temporary function that runs `ALTER ROLE ... PASSWORD`
inside the server. The canary would show, with evidence, that this verifier does **not** end up in any
log: PostgreSQL statement and duration logs, `pgaudit`, `pg_stat_statements`, `auto_explain` (recorded as
logging bound values for calls slower than 10 s), the other extensions Phase 1 left unassessed (pg_cron,
pg_net, pg_tle, pgsodium, plan_filter, plpgsql_check), and Supabase platform and Supavisor logs, which
cannot be inspected from SQL. There is **no canary tool in the repository**; it needs live log access.

**Risk of proceeding without it.** If a copy of the verifier reached a log, it would remain there for
the log's retention. A SCRAM verifier does not let an attacker log in directly, but it allows offline
guessing of the password and server impersonation (standard SCRAM properties; not re-verified in this
session). The mitigations that already exist: the password is generated with `secrets.token_urlsafe(32)`
(structurally enforced length and variety, entropy not measured), TLS verify-full is enforced, and
nexoro-test is a separate project that holds no real data.

**Is a TEST-only waiver technically defensible?** Narrowly, yes, if it is an explicit, written risk
acceptance with these conditions; **it is not evidence that the verifier is absent from logs**:
- the project holds no real data and its password is used nowhere else;
- the waiver does not carry to DEV or production;
- it is recorded as accepted residual risk, not as a passed test.

**Password rotation is not sufficient compensation, and I do not rely on it.** Rotation does not find or
remove an existing copy, and the new verifier travels through the same setter and the same logging
path, so it is exposed in the same way. It only retires an old credential.

**Better than a waiver: use the TEST apply itself as the canary.** The apply already sends a verifier.
If you authorize it as the canary, the administrator searches the platform and database logs afterwards
for that verifier's distinctive prefix. A hit is a failed canary (treat the password as disclosed and stop
before DEV); no hit, within a stated log window, is evidence. This needs nothing new in code.
**Open technical question:** whether the Supabase log tooling retains and can search the relevant
database and Supavisor logs for the needed period and statement types.

**[DECISION 16]** choose one: ☐ A. Authorize the TEST apply as the canary, with the administrator's log
search required afterwards ☐ B. Waive SEC-T8b for TEST only, as accepted residual risk with the
conditions above ☐ C. Neither; keep SEC-T8b blocking ☐ Defer

## 3. Remaining gates: mandatory versus optional [DECISIONS 17 to 22]

The bootstrap code does **not** enforce these gates (it checks only the Part C guard, `--confirm-ref`, and
pre-checks). They are the procedural conditions recorded in `DECISIONS.md` for Stage 1.2.

| Gate | Class | State | What is needed | Decision |
|---|---|---|---|---|
| Hook approvals for all seven event triggers and their functions | **Mandatory** per the recorded condition | Drafts exist; not valid | Administrator's SQL-editor hash and raw role/ACL rows for each function; a local hash of the exact text (`backend/tools/approval/fingerprint.py`); named reviewer and a different approver | **[DECISION 17]** ☐ Require before the TEST apply ☐ Treat the TEST apply as the evidence step (formal approvals still required for DEV and beyond) ☐ Defer |
| R7 Supabase facts record | **Mandatory** (gates the same condition) | Partial draft; DEV and TEST values recorded | Version is UNKNOWN from the database; firing and execution role for `postgres` unobserved; four owner roles absent, and the validator has no value for "absent" | **[DECISION 18]** ☐ Accept a non-database version source ☐ Leave the gate unset ☐ Define a convention for absent roles ☐ Defer |
| ATTENTION findings (seven `pg_temp`-not-last `search_path` items, and `PUBLIC` EXECUTE on definer `rls_auto_enable`) | **Mandatory** ("no ATTENTION results") | Open | A disposition for each class | **[DECISION 19]** ☐ Accept with a written risk note ☐ Require a fix first ☐ Defer |
| M2: pin `search_path = pg_catalog, pg_temp` in bootstrap and teardown | **Optional** if ATTENTION is accepted; it is the recommended way to clear the bootstrap-side finding | Not implemented | If approved, one statement is added to each of bootstrap and teardown, so the DS-1 approval diff becomes 11 and 5 statements and this list must be redone | **[DECISION 20]** ☐ Approve M2 ☐ Reject ☐ Defer |
| T9: pre-apply re-check inside the bootstrap transaction | **Mandatory** per the recorded condition | Not implemented | Implementation needs its own approval; it changes the approved apply path | **[DECISION 21]** ☐ Approve implementing T9 before the apply ☐ Reject for TEST ☐ Defer |
| Reviewer and approver names (two different people) | **Mandatory** for any hook or facts record | Unassigned | Names | **[DECISION 22]** ☐ Reviewer: ______ ☐ Approver: ______ |

**Optional evidence improvements** (not gates): a repeat of the DEV inventory, the supautils version from a
non-database source, and observed firing for the four owner roles (they exist only after the bootstrap).

## 4. C2 ordering and H-1 [DECISION 23]

Your definitions: H-1 is the human confirmation that no human administrative or DDL change occurred on
nexoro-test since 2026-11-12; R-LT accepts the login-trigger risk up to 3N+5 client attempts; C2 is one
execution of `l3p2_c2.sh`, pinned to `a5a53fb` and its SHA-256, requiring H-1 and R-LT. (`DECISIONS.md`
records the L-3 Phase 2 live re-check as "not done". If that is what C2 verifies, confirm whether
Stage 1.2 approval itself needs it: see section 6.)

| Option | Sequence | Consequence for H-1 and C2 |
|---|---|---|
| **1. C2 first** | Resolve H-1 and R-LT, run C2 on the untouched baseline, then DS-1 | H-1 stays true until C2 runs. After the DS-1 apply, H-1 must be re-attested for the new baseline before any later gated run. Costs time, adds no new authorization. |
| **2. DS-1 first** | Apply DS-1, then address C2 | The apply is a DDL change on nexoro-test at your direction, so the H-1 premise no longer holds for the 2026-11-12 baseline. C2 would run against a modified TEST, so its pinned `a5a53fb` result no longer describes the baseline; it likely needs a fresh authorization, pin and SHA-256. |
| **3. Defer C2 indefinitely** | DS-1 only | Simplest, but leaves the Phase 2 live verification gate open; whether later phases need it is your call. |

DS-1 steps use few connections (about 8 attempts, no retries, per the budget in the earlier plan), so they
do not approach R-LT's 3N+5 budget, but R-LT's coverage of non-C2 connections is yours to state.

**[DECISION 23]** ☐ Option 1 ☐ Option 2 (and acknowledge H-1 is superseded, to be re-attested) ☐ Option 3

## 5. Recommended route (least complexity, strongest safeguards)

1. **Commit** the runner hardening (needs your authorization: **[DECISION 24]**).
2. Decide 1 to 14, 15, 16 (recommend **A**, the TEST apply as the canary), 19 (accept with a written note),
   20 and 21 (recommend approving both, since they are small and clear a real finding), and 23.
3. Administrator supplies, once, the hashes and raw rows for the seven functions; reviewer and approver
   are named; the records are completed and committed together with `ddl_hook_policy.py` as the procedure
   requires.
4. Dry runs (no connection): `bootstrap render --env test` (reads the env file internally and prints
   nothing sensitive; needs **[DECISION 25]** authorization for that internal read) and `migrate render --env test`.
5. TEST apply: `bootstrap verify --env test`, `bootstrap apply --env test --confirm-ref <ref>`,
   `migrate apply --env test --confirm-ref <ref>`; then the administrator's log search (if A) and the R7
   evidence capture.
6. Rollback rehearsal (`migrate rollback`, `bootstrap teardown --env test`) once if you want the cycle proven.

If you want the fastest route and accept more residual risk: Decision 16 = B, 17 = "TEST apply as the
evidence step", 19 = accept, skip M2 and T9 for TEST. I do not recommend skipping T9 without understanding
what it re-checks.

## 6. Unresolved technical questions (none can be answered offline)

- Whether Supabase's log tools retain and can search database and Supavisor logs well enough to make the
  SEC-T8b canary meaningful, and for how long.
- Whether the L-3 Phase 2 live re-check under enforcement (recorded as not done) is what C2 verifies, and
  therefore whether Stage 1.2 approval depends on C2.
- The supautils version and the observed firing and execution role for `postgres` and the four owner roles.
- Whether `.env.test` sets the mandatory `NEXORO_APP_CONNECTION_LIMIT` and the app password. The apply
  refuses before changing anything if not; confirming without reading the file needs Decision 25.
- The exact `function-kind` string and the full role and ACL lists the hook approval records need.

## 7. Decision register (all blank; nothing pre-approved)

| # | Decision | Your answer | Date |
|---|---|---|---|
| 1 to 14 | The 14 statements (one line each) | | |
| 15 | Apply `ds1_0001` to nexoro-test | | |
| 16 | SEC-T8b: A, B, C or defer | | |
| 17 | Hook approvals: require first, or evidence step | | |
| 18 | R7 facts: version source, absent-role convention | | |
| 19 | ATTENTION dispositions | | |
| 20 | M2 | | |
| 21 | T9 | | |
| 22 | Reviewer and approver | | |
| 23 | C2 ordering and H-1 | | |
| 24 | Commit the runner hardening | | |
| 25 | Allow the bootstrap render's internal env read | | |

H-1: UNKNOWN. R-LT: NOT ACCEPTED. C2: NOT AUTHORIZED. Worker C: ON HOLD.
