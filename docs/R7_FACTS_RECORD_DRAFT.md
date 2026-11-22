# R7 Supabase event-trigger facts record: PARTIAL DRAFT (nexoro-dev only)

> **SUPERSEDED (2026-11-21).** This draft is kept for history only. The approved R7 facts record is the
> `supabase-facts` record in `docs/DECISIONS.md`, set as `SUPABASE_EVENT_TRIGGER_FACTS` in
> `app/db/ddl_hook_policy.py`; the four Nexoro owner roles it lists as ABSENT now exist (2026-11-16 TEST capture,
> `docs/evidence/`). Statements below that the gate is unset, the record is a draft or fields are UNKNOWN describe the
> 2026-11-13 state and are not current. See "R7 evidence reconciliation" in `DECISIONS.md` for what is still unverified.

Status: **draft for independent review. Not signed, not approved, not valid.** It is deliberately kept
out of `docs/DECISIONS.md` and has no `#### Hook approval:` heading, so the validator
(`app.db.approval_records`) cannot read it, and the R7 gate stays **unset**. Schema of the final record:
`SupabaseFactsRecord` (`app/db/ddl_hook_policy.py`) rendered by `facts_values`; the field meaning of
`function-execution-roles` is the clarification in `DECISIONS.md` (commit `295970a`).

Collection context (all "observed" values below): administrator-run read-only SQL in the Supabase SQL
Editor, **nexoro-dev project only** (not nexoro-test), 2026-11-13, supplied by the project owner. Raw
results are quoted exactly; nothing is taken from repository defaults or the shipped supautils template.
I did not run any of this and have not seen the raw output beyond what was supplied.

## 1. Observed facts

| Item | Observed value | Note |
|---|---|---|
| PostgreSQL version | 17.11 | |
| `SHOW supautils.version;` | unavailable. Error `42704: unrecognized configuration parameter "supautils.version"` | |
| `pg_get_loaded_modules()` | unavailable. Error `42883: function pg_get_loaded_modules() does not exist` | |
| `supautils.reserved_roles` | supabase_admin, supabase_auth_admin, supabase_storage_admin, supabase_read_only_user, supabase_realtime_admin, supabase_replication_admin, supabase_etl_admin, dashboard_user, pgbouncer, service_role*, authenticator*, authenticated*, anon*, supabase_privileged_role | No name starting `nexoro`. `postgres` is not listed. |
| `supautils.reserved_memberships` | pg_read_server_files, pg_write_server_files, pg_execute_server_program, supabase_admin, supabase_auth_admin, supabase_storage_admin, supabase_read_only_user, supabase_realtime_admin, supabase_replication_admin, supabase_etl_admin, dashboard_user, pgbouncer, authenticator, pg_write_all_data | No `nexoro_*`, no `postgres`. |
| `supautils.privileged_role` | supabase_privileged_role | |
| Session | `current_user` postgres, `session_user` postgres, `current_is_superuser` false | |
| `postgres` attributes | rolsuper false, rolcreaterole true, rolcreatedb true, rolbypassrls true, rolreplication true, rolcanlogin true, rolinherit true | |
| Memberships involving `postgres` (postgres is the member) | pg_read_all_data, pg_monitor, pg_signal_backend, pg_create_subscription, authenticated, anon, service_role, supabase_privileged_role, authenticator | |
| `postgres` in `supabase_privileged_role` | admin_option false, inherit_option true, set_option true | Only this membership's options were supplied. |
| `nexoro_owner`, `nexoro_sec_owner`, `nexoro_admin_definer`, `nexoro_auth_definer` | **ABSENT** (bootstrap not applied) | Absent, not unknown. |

Two observations worth the reviewer's attention, stated without interpretation beyond the data:
- `supautils.reserved_roles`, `reserved_memberships` and `privileged_role` are set, so the library is
  loaded and configured on this project. The documented version setting is nevertheless unavailable
  here, so the version cannot be read from the database.
- `postgres` is not a superuser and is a member, with inherit and set, of the configured privileged role.

## 2. The facts record, field by field

| Field (`facts_values`) | Draft value | Status |
|---|---|---|
| `supautils-version` | UNKNOWN. Not readable from this database (both errors above). The repository pin (4.0.0 in supabase/postgres `develop`) is a repository default, not an observation of this project. | **UNKNOWN** |
| `event-trigger-owners` | postgres (`ensure_rls`), supabase_admin (the other six), from the Phase 1 inspection record and the administrator's trigger listing | observed earlier; not re-observed in this pass |
| `ownership-transfer-by` | UNKNOWN. No catalog evidence on who may transfer, disable or drop; the source reading found no supautils handler, so core PostgreSQL rules would apply, which is documentation, not an observation. | **UNKNOWN** |
| `fires-for` `postgres` | UNKNOWN. Not observed. Relevant observed facts: non-superuser, not in `reserved_roles`, member of the privileged role. | **UNKNOWN** |
| `fires-for` `nexoro_owner` | ABSENT (role does not exist) | **ABSENT** |
| `fires-for` `nexoro_sec_owner` | ABSENT | **ABSENT** |
| `fires-for` `nexoro_admin_definer` | ABSENT | **ABSENT** |
| `fires-for` `nexoro_auth_definer` | ABSENT | **ABSENT** |
| `function-execution-roles` `postgres` | UNKNOWN. Not observed. | **UNKNOWN** |
| `function-execution-roles` four Nexoro roles | ABSENT | **ABSENT** |

**Five-role coverage is NOT complete.** One of the five DDL-executing roles has partial observations
and none has an observed firing or execution fact. Four are absent. Because the validator requires
`fires-for` and `function-execution-roles` to cover exactly the five roles, a record cannot be valid
until the four roles exist and their behavior is established, or the owner decides how an absent role
is to be recorded (see section 3).

## 3. Open points for the independent reviewer and the project owner

1. **Absent roles in a mandatory-coverage field.** The code requires an entry for each of the five roles.
   `ABSENT` is not a value the validator or the field format defines. How to record it (or whether the
   four roles' entries must wait until after the bootstrap) is a decision, not something this draft
   can settle. No schema or validator change is proposed here.
2. **Version.** UNKNOWN from the database. Either accept a non-database source (deployed image
   documentation, Supabase support) or leave the gate unset.
3. **Whether membership in `supabase_privileged_role` makes `postgres` "privileged" for supautils.**
   Source finding (supautils `src/utils.c` at tag `v4.0.0`, commit
   `7a22990746ec17b1a84cf2a097dda411222f8ec7`; the same logic is in `src/pg_prelude.h` on master
   `67cf44697d397641327c3da895740fc4ed342214`): the check is `has_privs_of_role(GetUserId(),
   privileged_role_oid)`, not equality with the configured role name, and `GetUserId()` is the
   effective current role. In nexoro-dev, `current_user` is `postgres`, and `postgres` is a member of
   `supabase_privileged_role` with `inherit_option` true. Based on the inspected source, `postgres` is
   therefore **expected** to satisfy the privileged-role check. This is a **source-based conclusion, not
   an observation** of deployed supautils behavior, and the deployed version remains UNKNOWN. This
   privileged status does not establish or change any observation of actual event-trigger firing or
   function execution role: those remain UNKNOWN (section 2).
4. **nexoro-test.** Sections 1 to 3 are nexoro-dev only. The partial nexoro-test observations are in
   section 5, kept separate; some values were not supplied.

## 5. nexoro-test observations (kept separate from nexoro-dev; PARTIAL)

Collection context: **Nexoro TEST**, administrator-run read-only SQL, 2026-11-13, supplied by the project
owner. Values below are exactly those supplied; anything not supplied is marked NOT SUPPLIED and is not
inferred from nexoro-dev or from repository defaults.

| Item | Observed value |
|---|---|
| PostgreSQL version | 17.11, x86_64 |
| `SHOW supautils.version;` | failed, SQLSTATE `42704`: unrecognized configuration parameter |
| `supautils.reserved_roles` | supabase_admin, supabase_auth_admin, supabase_storage_admin, supabase_read_only_user, supabase_realtime_admin, supabase_replication_admin, supabase_etl_admin, dashboard_user, pgbouncer, service_role*, authenticator*, authenticated*, anon*, supabase_privileged_role |
| `supautils.reserved_memberships` | pg_read_server_files, pg_write_server_files, pg_execute_server_program, supabase_admin, supabase_auth_admin, supabase_storage_admin, supabase_read_only_user, supabase_realtime_admin, supabase_replication_admin, supabase_etl_admin, dashboard_user, pgbouncer, authenticator, pg_write_all_data |
| `supautils.privileged_role` | supabase_privileged_role |
| Session | `current_user` postgres, `session_user` postgres, `current_is_superuser` false |
| `postgres` attributes | rolsuper false, rolcreaterole true, rolcreatedb true, rolbypassrls true, rolreplication true, rolcanlogin true, rolinherit true |
| Memberships involving `postgres` | nine rows, listed below the table |
| `pg_get_loaded_modules()` | not reported for TEST |
| Four Nexoro owner roles | not reported for TEST |

Memberships involving `postgres` on TEST, exactly as supplied:

| granted_role | member_role | admin_option | inherit_option | set_option |
|---|---|---|---|---|
| anon | postgres | true | true | true |
| authenticated | postgres | true | true | true |
| authenticator | postgres | true | true | true |
| pg_create_subscription | postgres | true | true | true |
| pg_monitor | postgres | true | true | true |
| pg_read_all_data | postgres | true | true | true |
| pg_signal_backend | postgres | true | true | true |
| service_role | postgres | true | true | true |
| supabase_privileged_role | postgres | false | true | true |

Differences from nexoro-dev, as data only: on TEST the eight roles other than `supabase_privileged_role`
show `admin_option` true; the dev evidence supplied the `admin_option` for the
`supabase_privileged_role` membership only. The supplied values for `supautils.reserved_roles`,
`reserved_memberships` and `privileged_role` are identical in text on TEST and on nexoro-dev.

No event-trigger firing or function execution-role fact is evidenced by these results: `fires-for` and
`function-execution-roles` stay **UNKNOWN** for TEST, as for DEV. The source-based privileged-role
conclusion in section 3 point 3 applies to TEST's observed values in the same way as to DEV (`postgres`
is a member of `supabase_privileged_role` with `inherit_option` true and `set_option` true), and it
remains a source-based conclusion, not an observation of deployed behavior; the deployed version is
UNKNOWN on both projects.

## 4. Remaining UNKNOWN fields

`supautils-version`; `ownership-transfer-by`; `fires-for` and `function-execution-roles` for
`postgres`. **ABSENT:** all four Nexoro owner roles. Reviewer, approver, date and the three statement
keys are not filled and not assigned.
