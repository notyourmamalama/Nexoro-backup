# DS-1: what needs approval before Stage 1.2c (the bootstrap)

Status: **a request for approval, not an approval.** Nothing here has been applied to either Supabase
project. It changes **no Phase 1 decision**; it adds one role and one schema to the approved bootstrap.
The comparison is mechanical: `backend/tests/test_ds1_bootstrap_approval_diff.py` fails if the bootstrap
differs from the approved one by anything other than the statements below. The baseline is the golden
snapshot at commit `a5a53fb` (`backend/tests/fixtures/phase1_bootstrap_approved.sql` and
`phase1_teardown_approved.sql`, verbatim copies).

## 1. The whole bootstrap delta (10 statements) and teardown delta (4 statements)

Bootstrap, one statement replaced and nine added. Everything else is byte-for-byte the approved one.

| # | Statement | Why |
|---|---|---|
| 1 | `CREATE ROLE nexoro_auth_definer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;` | The fifth role: owner of the three lookup functions (DECISIONS S3a). Same attributes as the other three owner roles. |
| 2 | *replaces* `GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer TO postgres WITH INHERIT FALSE, SET TRUE;` with `GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer, nexoro_auth_definer TO postgres WITH INHERIT FALSE, SET TRUE;` | Same rule as for the other owners: `postgres` may `SET ROLE` to it and never inherits it. |
| 3 | `CREATE SCHEMA nexoro_auth AUTHORIZATION nexoro_auth_definer;` | The schema of the lookup functions. |
| 4 | `GRANT USAGE ON SCHEMA nexoro TO nexoro_auth_definer;` (run as `nexoro_owner`) | The lookup role reads the identity tables. USAGE only. |
| 5 | `GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_auth_definer;` (run as `nexoro_sec_owner`) | The lookup role calls the principal verifier. USAGE only. |
| 6 | `SET LOCAL ROLE nexoro_auth_definer;` | A new owner block, like the other three. |
| 7 | `REVOKE ALL ON SCHEMA nexoro_auth FROM PUBLIC, anon, authenticated, service_role;` | Same as every Nexoro schema. |
| 8 | `ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;` | Same as every owner (D6). |
| 9 | `ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;` | Same as every owner (D6). |
| 10 | `GRANT USAGE ON SCHEMA nexoro_auth TO nexoro_app;` | The application role may reach the three functions (EXECUTE is granted by the migration). |

Teardown (test-only), four added:

- `SET LOCAL ROLE nexoro_auth_definer;`
- `DROP OWNED BY nexoro_auth_definer;`
- `RESET ROLE;`
- `DROP ROLE nexoro_auth_definer;`

Supporting code (no new behavior): three constants in `app/db/names.py` (`AUTH_DEFINER_ROLE`,
`SCHEMA_AUTH`, `AUTH_DEFINER_USAGE_SCHEMAS`); `app/db/catalog.py` now also expects, and requires, the
two USAGE grants of rows 4 and 5 (so the read-only inspection judges the new state correctly); the
rendering code in `app/db/bootstrap_sql.py` derives everything else from the constants.

## 2. What does NOT change

`nexoro_app` (attributes, `CONNECTION LIMIT`, `search_path = ''`, the three timeouts, its password
procedure), the four existing schemas and their ACLs, the existing default-privilege rules, SCRAM and
TLS handling, the event-trigger and `rls_auto_enable` approvals (none exist: all are "Not approved"),
the frozen Phase 2 contract files and `FREEZE.sha256`, `main` and the worker branches.

## 3. The "approval fingerprint"

The bootstrap has no fingerprint. Phase 1's fingerprints (`app/db/approval_records.py`) cover the
event-trigger and `public.rls_auto_enable` approvals, and **no such approval has been given yet**, so
nothing is invalidated. One consequence to know: those approvals are defined per DDL-executing role
(`DDL_EXECUTING_ROLES` is `postgres` plus the owner roles), so the new owner role joins the roles whose
DDL the Supabase event triggers must be reviewed against (R7). That review is still to be done for all
five, exactly as for the four.

## 4. What exactly requires approval

1. The ten bootstrap statements and four teardown statements above (Stage 1.2c). **This document is the
   whole request.**
2. Separately, and NOT part of Stage 1.2c: migration `ds1_0001` (Stage 1.3), which creates the
   tables, policies and functions and grants `nexoro_sec_owner` the use of `extensions.hmac`.
3. The existing Stage 1.2c gates are unchanged and still apply: the R7 Supabase facts record, reviewed
   event-trigger approvals, no ATTENTION result, and the T9 pre-apply re-check.

## 5. A smaller alternative, and why it is not recommended

The fifth role and schema could be dropped by putting the three functions in `nexoro_sec`, owned by
`nexoro_sec_owner`, with policies `TO nexoro_sec_owner`. That deletes rows 1 to 3 and 6 to 10, but makes
the role that can read the signing keys also the role that reads every identity table, so one function
bug would reach both. The dedicated role keeps them apart, which is what the approved DS-1 design asks
for. The choice is yours; the migration would need a small rewrite for the alternative.
