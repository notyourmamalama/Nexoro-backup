# Hook approval records: DRAFTS for review (not valid, not signed)

Status: **drafts, kept outside `docs/DECISIONS.md` and outside the `#### Hook approval:` heading format the
validator reads from there** (the headings below sit inside code fences). No approval exists and none is
claimed. Reviewer, approver and date are for the project owner to assign; no risk is accepted here.

Source of every "known" value: the single authorized read-only run of `python -m app.db.inspection
event-triggers --env test` against **nexoro-test** on 2026-11-13 (7 triggers, tool version = Phase 1 code at
`a5a53fb`), plus the administrator's nexoro-dev and nexoro-test SQL results for `postgres`. The output is
saved in the session scratchpad as `inspection_event_triggers_test.txt`. The tool does not print the
role lists and ACL details some fields need, so those are UNKNOWN, not guessed.

## What is still missing, and the smallest way to get it

Already in hand and reused (nothing is re-requested): event, enabled state, tags, trigger and function
owners, security type, language, return type, argument list, SET clauses (`search_path`), definition
size and the tool's SHA-256 for all seven (inspection of nexoro-test, 2026-11-13); `postgres` attributes
and `rolinherit = true` (administrator, DEV and TEST); `function-kind` (`f`) and the superuser role
fields (derived from `app.db.role_graph`, marked in each record).

Still missing, and why each cannot be derived:

1. **Role names and ACL details** (the 13 roles `postgres` inherits, SET-reachable and administered
   roles, its controller, every function's EXECUTE grantees, grant options and default-ACL flag, the
   effective executors of `rls_auto_enable`, and `rolinherit` of `supabase_admin`). The inspection
   prints only counts. **Smallest capture: one more run of the same read-only, TEST-only tool class**,
   `python -m app.db.hook_records --env test` (added offline in this change; it needs the same
   explicit authorization as any inspection run). It prints, per trigger, exactly the key/value lines
   the validator compares, built from the same evaluators, with the human fields left unfilled. No
   hand-written catalog query is needed and nothing has to be transcribed.
2. **The administrator's SQL-editor hash** of each of the seven definitions (procedure step 4). The
   administrator's earlier output carried the definitions but no hashes. **Smallest query** (one
   statement, read-only; run in the SQL editor of nexoro-test and save the `definition` column of each
   row to a file with no changes):

   ```sql
   SELECT e.evtname,
          encode(sha256(convert_to(pg_get_functiondef(p.oid), 'UTF8')), 'hex') AS sha256,
          pg_get_functiondef(p.oid) AS definition
   FROM pg_event_trigger e JOIN pg_proc p ON p.oid = e.evtfoid ORDER BY e.evtname;
   ```

   The third hash is local: `python backend/tools/approval/fingerprint.py <saved file>`. The three
   must agree with the tool's hash listed in each record; only then may a human write
   `hash-comparison: match`.
3. **Reviewer, approver, date and the three statements**: for people, not for tools.

Records 2 to 7 are the six `supabase_admin` triggers (SECURITY INVOKER, `search_path=''`); record 1 is
`ensure_rls` with `public.rls_auto_enable` (SECURITY DEFINER). The `rls_auto_enable` findings stay
BLOCKING and no disposition exists or is drafted here.

## Hook behaviour and `search_path`: what is known, what is not

The repository holds **no definition text** (only size, hash and keyword flags), so what a body
does is UNVERIFIED until a human reads it. Known facts are limited to the table below.

| Hook | Fires on (observed) | Fires for our DDL? (core semantics) | Invoker/definer | SET search_path |
|---|---|---|---|---|
| `issue_graphql_placeholder` | sql_drop, DROP EXTENSION | no (we never drop an extension) | invoker | empty |
| `issue_pg_cron_access` | ddl_command_end, CREATE EXTENSION | no | invoker | empty |
| `issue_pg_graphql_access` | ddl_command_end, CREATE EXTENSION | no | invoker | empty |
| `issue_pg_net_access` | ddl_command_end, CREATE EXTENSION | no | invoker | empty |
| `pgrst_ddl_watch` | ddl_command_end, all tags | **yes**: bootstrap, teardown, migration apply and rollback | invoker | empty |
| `pgrst_drop_watch` | sql_drop, all tags | **yes**: DROP FUNCTION, DROP TABLE, DROP POLICY, DROP OWNED | invoker | empty |
| `ensure_rls` | ddl_command_end, CREATE TABLE, CREATE TABLE AS, SELECT INTO | **yes**: every migration CREATE TABLE | **definer**, owner `postgres` | `pg_catalog` only |

Supabase's own names suggest what the functions do (extension-access grants after CREATE EXTENSION,
and PostgREST schema-cache notification), but that is inference. Secondary, unverified references a
reviewer may compare against the real text:
[PostgREST schema cache](https://docs.postgrest.org/en/latest/references/schema_cache.html), the
[Supabase CLI issue on the pg_cron/pg_net access functions](https://github.com/supabase/cli/issues/4163)
and [a DeepWiki summary of the event-trigger system](https://deepwiki.com/supabase/postgres/11.4-event-trigger-system).
These sources disagree with each other on details, and none is the deployed definition: only the
reviewer's read of the saved text counts.

**Why an empty `search_path` is not automatically fine.** PostgreSQL always searches the session's
temporary schema first for relations and types, and `pg_catalog` implicitly, even when `search_path`
is empty (functions and operators skip the temporary schema). So `search_path=''` protects a body only
if every table, view and type it names is schema-qualified; an unqualified relation name could be
shadowed by a temporary object. Whether that matters depends on whose session the temporary schema
belongs to:

- **The six invoker hooks.** The function runs with the privileges of the role that executes the DDL
  and in that role's own session. Another user's temporary objects are not visible to it, so an
  attacker cannot plant a shadow in a privileged role's session. The finding is therefore a property
  to check in the body (an unqualified relation or type name that a privileged session could itself
  have created as a temporary object), not an escalation path from other users. The only temporary
  object the bootstrap creates is a function (`pg_temp.nexoro_set_app_password`), which is never
  found by an unqualified lookup. This is a reasoned argument for a reviewer to confirm against the
  text, not a conclusion.
- **`public.rls_auto_enable` (SECURITY DEFINER, owner `postgres`, `search_path=pg_catalog`, no
  `pg_temp`).** This is the concerning case and it stays BLOCKING. It runs with `postgres` rights in
  the session of whoever runs `CREATE TABLE`; that session owns its temporary schema, so any
  unqualified relation or type name in the body could be shadowed by that user. Whether the body has
  one is unknown (1223 bytes; keyword scan: `pg_event_trigger_ddl_commands()` and ROW LEVEL
  SECURITY). The EXECUTE finding (PUBLIC, anon, authenticated, service_role) is separate and also
  stays BLOCKING; resolving either means changing a Supabase-provisioned function and is an owner
  decision. Nothing here alters its definition or privileges.

Questions a reviewer must answer from the full text of each of the six: does the body name any table,
view or type without a schema; does it call any function not in `pg_catalog` or schema-qualified;
does it run dynamic SQL; what exactly does it GRANT or NOTIFY and to whom. Only after those answers
can a per-finding disposition (`invoker search_path`, see `DECISIONS.md`) be considered, and none
exists today.
### Record 1: ensure_rls

Refreshed from the second captures (`stage_a_2.json`, `stage_b_2.json`, `definitions_2.json`, taken after `search_path = pg_catalog, pg_temp` and the EXECUTE revoke); all four hashes agree and the function hash is `5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2`. Generated by `app.db.hook_evidence import`; every UNFILLED field is for a person. Not an approval.

```text
#### Hook approval: ensure-rls
reviewed-by: <UNFILLED: reviewer, a named person>
approved-by: <UNFILLED: approver, a different named person>
reviewed-on: <UNFILLED: review date, YYYY-MM-DD>
evidence-source: <UNFILLED: where the definition and rows were read>
evidence-review: <UNFILLED: behaviour and called objects>
properties-verified: <UNFILLED: properties checked against raw rows>
hash-comparison: <UNFILLED: 'match' only after the three-way comparison>
trigger: ensure_rls
trigger-event: ddl_command_end
trigger-enabled: O
trigger-tags: CREATE TABLE, CREATE TABLE AS, SELECT INTO
trigger-owner: postgres
trigger-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: true
trigger-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
trigger-owner-set-reachable: none
trigger-owner-administered: anon, authenticated, authenticator, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-administered: anon, authenticated, authenticator, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
trigger-owner-session-admin-via-superuser: none
trigger-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)
function: public.rls_auto_enable()
function-kind: f
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: true
function-definition-sha256: 5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2
function-acl-default: false
function-execute-acl: postgres
function-effective-executors: postgres, supabase_admin
function-owner: postgres
function-owner-attributes: createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: true
function-owner-inherited: anon, authenticated, authenticator, pg_create_subscription, pg_database_owner, pg_monitor, pg_read_all_data, pg_read_all_settings, pg_read_all_stats, pg_signal_backend, pg_stat_scan_tables, service_role, supabase_privileged_role
function-owner-set-reachable: none
function-owner-administered: anon, authenticated, authenticator, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-administered: anon, authenticated, authenticator, pg_create_subscription, pg_monitor, pg_read_all_data, pg_signal_backend, service_role
function-owner-session-admin-via-superuser: none
function-owner-controllers: supabase_admin(superuser+createrole+can_set+has_privileges+can_administer+admin_via_membership)
```

### Record 2: issue_graphql_placeholder

```text
#### Hook approval: issue-graphql-placeholder
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: issue_graphql_placeholder
trigger-event: sql_drop
trigger-enabled: origin
trigger-tags: DROP EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.set_graphql_placeholder()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.

### Record 3: issue_pg_cron_access

```text
#### Hook approval: issue-pg-cron-access
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: issue_pg_cron_access
trigger-event: ddl_command_end
trigger-enabled: origin
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.grant_pg_cron_access()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.

### Record 4: issue_pg_graphql_access

```text
#### Hook approval: issue-pg-graphql-access
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: issue_pg_graphql_access
trigger-event: ddl_command_end
trigger-enabled: origin
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.grant_pg_graphql_access()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.

### Record 5: issue_pg_net_access

```text
#### Hook approval: issue-pg-net-access
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: issue_pg_net_access
trigger-event: ddl_command_end
trigger-enabled: origin
trigger-tags: CREATE EXTENSION
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.grant_pg_net_access()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.

### Record 6: pgrst_ddl_watch

```text
#### Hook approval: pgrst-ddl-watch
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: pgrst_ddl_watch
trigger-event: ddl_command_end
trigger-enabled: origin
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.pgrst_ddl_watch()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 2b4b5d702ddf70fbd1a05c9825f9f9016d5c0ef97dd3df5f5b012ea23d9b94b1
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.

### Record 7: pgrst_drop_watch

```text
#### Hook approval: pgrst-drop-watch
reviewed-by: <REVIEWER: to be named by the project owner>
approved-by: <APPROVER: a different person, to be named by the project owner>
reviewed-on: <YYYY-MM-DD: date of the review>
evidence-source: <TO BE WRITTEN BY THE REVIEWER: where the definition and catalog rows were read>
evidence-review: <TO BE WRITTEN BY THE REVIEWER: behaviour and called objects after reading the full text>
properties-verified: <TO BE WRITTEN BY THE REVIEWER: which properties were checked against raw catalog rows>
hash-comparison: <BLOCKED: "match" may be written only after the three-way comparison below>
trigger: pgrst_drop_watch
trigger-event: sql_drop
trigger-enabled: origin
trigger-tags: all
trigger-owner: supabase_admin
trigger-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
trigger-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
trigger-owner-inherited: all
trigger-owner-set-reachable: all
trigger-owner-administered: all
trigger-owner-session-administered: all
trigger-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
trigger-owner-controllers: none
function: extensions.pgrst_drop_watch()
function-kind: f (prokind 'f': the only kind the check accepts; `app.db.inspection_checks`)
function-return-type: event_trigger
function-language: plpgsql
function-security-definer: false
function-definition-sha256: 3a2696133853e17a0456cbfbb233a03815f50895492143e84df983b558d76593
function-acl-default: UNKNOWN
function-execute-acl: 30 roles can execute it (names, grant options and default-ACL flag UNKNOWN)
function-effective-executors: not applicable
function-owner: supabase_admin
function-owner-attributes: superuser, createrole, createdb, replication, bypassrls, canlogin
function-owner-inherit: UNKNOWN (rolinherit not in the inspection output)
function-owner-inherited: all
function-owner-set-reachable: all
function-owner-administered: all
function-owner-session-administered: all
function-owner-session-admin-via-superuser: none (a superuser has no SET path to another superuser: `role_graph.authority` returns an empty list for one)
function-owner-controllers: none
```

Known from the inspection of nexoro-test on 2026-11-13: event, enabled state, tags, owner, security type,
language, return type, no arguments, hash (as reported by the tool). Everything marked UNKNOWN is a field the
tool does not print and the administrator's evidence did not include.
