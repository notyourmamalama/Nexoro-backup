# R7 technical review packet (TEST evidence, second capture)

Source: stage_a_2.json, stage_b_2.json, definitions_2.json. No live access was used to build this.

## 1. Trigger mappings and bound properties

| trigger | event | tags | owner | function | definer | search_path | sha256 |
|---|---|---|---|---|---|---|---|
| ensure_rls | ddl_command_end | ['CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO'] | postgres | public.rls_auto_enable | True | ['search_path=pg_catalog, pg_temp'] | 5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2 |
| issue_graphql_placeholder | sql_drop | ['DROP EXTENSION'] | supabase_admin | extensions.set_graphql_placeholder | False | ['search_path=""'] | b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec |
| issue_pg_cron_access | ddl_command_end | ['CREATE EXTENSION'] | supabase_admin | extensions.grant_pg_cron_access | False | ['search_path=""'] | eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c |
| issue_pg_graphql_access | ddl_command_end | ['CREATE EXTENSION'] | supabase_admin | extensions.grant_pg_graphql_access | False | ['search_path=""'] | 9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68 |
| issue_pg_net_access | ddl_command_end | ['CREATE EXTENSION'] | supabase_admin | extensions.grant_pg_net_access | False | ['search_path=""'] | e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184 |
| pgrst_ddl_watch | ddl_command_end | ALL | supabase_admin | extensions.pgrst_ddl_watch | False | ['search_path=""'] | 2b4b5d702ddf70fbd1a05c9825f9f9016d5c0ef97dd3df5f5b012ea23d9b94b1 |
| pgrst_drop_watch | sql_drop | ALL | supabase_admin | extensions.pgrst_drop_watch | False | ['search_path=""'] | 3a2696133853e17a0456cbfbb233a03815f50895492143e84df983b558d76593 |

EXECUTE grantees (stage B): 
- public.rls_auto_enable: grantees=['postgres'] grantable=[] reads_ddl_commands=True
- extensions.pgrst_ddl_watch: grantees=['PUBLIC', 'postgres', 'supabase_admin'] grantable=['postgres'] reads_ddl_commands=True
- extensions.pgrst_drop_watch: grantees=['PUBLIC', 'postgres', 'supabase_admin'] grantable=['postgres'] reads_ddl_commands=False
- extensions.grant_pg_net_access: grantees=['PUBLIC', 'dashboard_user', 'supabase_admin'] grantable=['supabase_admin'] reads_ddl_commands=True
- extensions.grant_pg_cron_access: grantees=['PUBLIC', 'dashboard_user', 'supabase_admin'] grantable=['supabase_admin'] reads_ddl_commands=True
- extensions.grant_pg_graphql_access: grantees=['PUBLIC', 'postgres', 'supabase_admin'] grantable=['postgres'] reads_ddl_commands=True
- extensions.set_graphql_placeholder: grantees=['PUBLIC', 'postgres', 'supabase_admin'] grantable=['postgres'] reads_ddl_commands=False

## 2. The six ATTENTION findings (all identical in kind)

Finding type `invoker search_path`; text: function SET clause `search_path=(empty)`: pg_temp is not listed exactly once and last, so the session's temporary schema is searched first for tables, views and types.

Reviewer questions: (a) does each body use only schema-qualified or pg_catalog-resolved objects, so an attacker-created pg_temp object cannot be picked? (b) invoker functions run as the DDL-executing role: can that role plant pg_temp objects the body would resolve? (c) with search_path empty, unqualified names resolve to nothing except pg_catalog (implicitly searched first, pg_temp after): is pg_temp-first resolution reachable for relations/types the body uses?

## 3. Function bodies (verbatim pg_get_functiondef)

### public.rls_auto_enable  sha256 5ec7baeef02049642187060c1ea024d75c822714728f6647d8dcc16fbbc650a2
```sql
CREATE OR REPLACE FUNCTION public.rls_auto_enable()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
  cmd record;
  tbl name;
BEGIN
  FOR cmd IN
    SELECT *
    FROM pg_event_trigger_ddl_commands()
    WHERE command_tag IN ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
      AND object_type IN ('table','partitioned table')
  LOOP
     IF cmd.schema_name IS NOT NULL AND cmd.schema_name IN ('public') AND cmd.schema_name NOT IN ('pg_catalog','information_schema') AND cmd.schema_name NOT LIKE 'pg_toast%' AND cmd.schema_name NOT LIKE 'pg_temp%' THEN
      BEGIN
        SELECT c.relname INTO tbl FROM pg_catalog.pg_class c WHERE c.oid = cmd.objid;
        EXECUTE format('alter table if exists %I.%I enable row level security', cmd.schema_name, tbl);
        RAISE LOG 'rls_auto_enable: enabled RLS on %', cmd.object_identity;
      EXCEPTION
        WHEN OTHERS THEN
          RAISE LOG 'rls_auto_enable: failed to enable RLS on %', cmd.object_identity;
      END;
     ELSE
        RAISE LOG 'rls_auto_enable: skip % (either system schema or not in enforced list: %.)', cmd.object_identity, cmd.schema_name;
     END IF;
  END LOOP;
END;
$function$

```

### extensions.set_graphql_placeholder  sha256 b0cadab880dc68f569b3e01057dc6f5acee9d05e122de6f4256130ae330bbcec
```sql
CREATE OR REPLACE FUNCTION extensions.set_graphql_placeholder()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
    DECLARE
    graphql_is_dropped bool;
    BEGIN
    graphql_is_dropped = (
        SELECT ev.schema_name = 'graphql_public'
        FROM pg_event_trigger_dropped_objects() AS ev
        WHERE ev.schema_name = 'graphql_public'
    );

    IF graphql_is_dropped
    THEN
        create or replace function graphql_public.graphql(
            "operationName" text default null,
            query text default null,
            variables jsonb default null,
            extensions jsonb default null
        )
            returns jsonb
            language plpgsql
            set search_path to ''
        as $$
            DECLARE
                server_version float;
            BEGIN
                server_version = (SELECT (SPLIT_PART((select version()), ' ', 2))::float);

                IF server_version >= 14 THEN
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql extension is not enabled.'
                            )
                        )
                    );
                ELSE
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql is only available on projects running Postgres 14 onwards.'
                            )
                        )
                    );
                END IF;
            END;
        $$;
    END IF;

    END;
$function$

```

### extensions.grant_pg_cron_access  sha256 eb3fa2e82a0135bc04a6236f93331911861c91b45d72cba5d9c03c1be2c34b4c
```sql
CREATE OR REPLACE FUNCTION extensions.grant_pg_cron_access()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
BEGIN
  IF EXISTS (
    SELECT
    FROM pg_event_trigger_ddl_commands() AS ev
    JOIN pg_extension AS ext
    ON ev.objid = ext.oid
    WHERE ext.extname = 'pg_cron'
  )
  THEN
    grant usage on schema cron to postgres with grant option;

    alter default privileges in schema cron grant all on tables to postgres with grant option;
    alter default privileges in schema cron grant all on functions to postgres with grant option;
    alter default privileges in schema cron grant all on sequences to postgres with grant option;

    alter default privileges for user supabase_admin in schema cron grant all
        on sequences to postgres with grant option;
    alter default privileges for user supabase_admin in schema cron grant all
        on tables to postgres with grant option;
    alter default privileges for user supabase_admin in schema cron grant all
        on functions to postgres with grant option;

    grant all privileges on all tables in schema cron to postgres with grant option;
    revoke all on table cron.job from postgres;
    grant select on table cron.job to postgres with grant option;
    revoke trigger on cron.job_run_details from postgres;
  END IF;
END;
$function$

```

### extensions.grant_pg_graphql_access  sha256 9ec845adab4ba00bbf7740458b6c4461094697023f0f7adc693b373e2ea54f68
```sql
CREATE OR REPLACE FUNCTION extensions.grant_pg_graphql_access()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
begin
    if not exists (
        select 1
        from pg_catalog.pg_event_trigger_ddl_commands() ev
        join pg_catalog.pg_extension e on ev.objid = e.oid
        where e.extname = 'pg_graphql'
    ) then
        return;
    end if;

    drop function if exists graphql_public.graphql;
    create or replace function graphql_public.graphql(
        "operationName" text default null,
        query text default null,
        variables jsonb default null,
        extensions jsonb default null
    )
        returns jsonb
        language sql
    as $$
        select graphql.resolve(
            query := query,
            variables := coalesce(variables, '{}'),
            "operationName" := "operationName",
            extensions := extensions
        );
    $$;

    -- Attach the wrapper to the extension so DROP EXTENSION cascades to it,
    -- which in turn triggers set_graphql_placeholder to reinstall the "not enabled" stub.
    alter extension pg_graphql add function graphql_public.graphql(text, text, jsonb, jsonb);

    grant usage on schema graphql to postgres, anon, authenticated, service_role;
    grant execute on function graphql.resolve to postgres, anon, authenticated, service_role;
    grant usage on schema graphql to postgres with grant option;
    grant usage on schema graphql_public to postgres with grant option;
end;
$function$

```

### extensions.grant_pg_net_access  sha256 e38c4060751c9695123350596f1cb0d0c943015f3267a2a455d8efe02c711184
```sql
CREATE OR REPLACE FUNCTION extensions.grant_pg_net_access()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM pg_event_trigger_ddl_commands() AS ev
    JOIN pg_extension AS ext
    ON ev.objid = ext.oid
    WHERE ext.extname = 'pg_net'
  )
  THEN
    IF NOT EXISTS (
      SELECT 1
      FROM pg_roles
      WHERE rolname = 'supabase_functions_admin'
    )
    THEN
      CREATE USER supabase_functions_admin NOINHERIT CREATEROLE LOGIN NOREPLICATION;
    END IF;

    GRANT USAGE ON SCHEMA net TO supabase_functions_admin, postgres, anon, authenticated, service_role;

    IF EXISTS (
      SELECT FROM pg_extension
      WHERE extname = 'pg_net'
      -- all versions in use on existing projects as of 2025-02-20
      -- version 0.12.0 onwards don't need these applied
      AND extversion IN ('0.2', '0.6', '0.7', '0.7.1', '0.8.0', '0.10.0', '0.11.0')
    ) THEN
      ALTER function net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) SECURITY DEFINER;
      ALTER function net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) SECURITY DEFINER;

      ALTER function net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) SET search_path = net;
      ALTER function net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) SET search_path = net;

      REVOKE ALL ON FUNCTION net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) FROM PUBLIC;
      REVOKE ALL ON FUNCTION net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) FROM PUBLIC;

      GRANT EXECUTE ON FUNCTION net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) TO supabase_functions_admin, postgres, anon, authenticated, service_role;
      GRANT EXECUTE ON FUNCTION net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) TO supabase_functions_admin, postgres, anon, authenticated, service_role;
    END IF;
  END IF;
END;
$function$

```

### extensions.pgrst_ddl_watch  sha256 2b4b5d702ddf70fbd1a05c9825f9f9016d5c0ef97dd3df5f5b012ea23d9b94b1
```sql
CREATE OR REPLACE FUNCTION extensions.pgrst_ddl_watch()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
DECLARE
  cmd record;
BEGIN
  FOR cmd IN SELECT * FROM pg_event_trigger_ddl_commands()
  LOOP
    IF cmd.command_tag IN (
      'CREATE SCHEMA', 'ALTER SCHEMA'
    , 'CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO', 'ALTER TABLE'
    , 'CREATE FOREIGN TABLE', 'ALTER FOREIGN TABLE'
    , 'CREATE VIEW', 'ALTER VIEW'
    , 'CREATE MATERIALIZED VIEW', 'ALTER MATERIALIZED VIEW'
    , 'CREATE FUNCTION', 'ALTER FUNCTION'
    , 'CREATE TRIGGER'
    , 'CREATE TYPE', 'ALTER TYPE'
    , 'CREATE RULE'
    , 'COMMENT'
    )
    -- don't notify in case of CREATE TEMP table or other objects created on pg_temp
    AND cmd.schema_name is distinct from 'pg_temp'
    THEN
      NOTIFY pgrst, 'reload schema';
    END IF;
  END LOOP;
END; $function$

```

### extensions.pgrst_drop_watch  sha256 3a2696133853e17a0456cbfbb233a03815f50895492143e84df983b558d76593
```sql
CREATE OR REPLACE FUNCTION extensions.pgrst_drop_watch()
 RETURNS event_trigger
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
DECLARE
  obj record;
BEGIN
  FOR obj IN SELECT * FROM pg_event_trigger_dropped_objects()
  LOOP
    IF obj.object_type IN (
      'schema'
    , 'table'
    , 'foreign table'
    , 'view'
    , 'materialized view'
    , 'function'
    , 'trigger'
    , 'type'
    , 'rule'
    )
    AND obj.is_temporary IS false -- no pg_temp objects
    THEN
      NOTIFY pgrst, 'reload schema';
    END IF;
  END LOOP;
END; $function$

```

## 4. R7 facts (Rule A) - JSON for `hook_policy_gen --facts`

```json
{
  "supautils_version": "not exposed by the database (supautils.version raises 42704); behaviour taken from supautils v4.0.0 source src/utils.c, deployed version unverified",
  "event_trigger_owners": [
    "postgres",
    "supabase_admin"
  ],
  "ownership_transfer_by": [
    "postgres"
  ],
  "fires_for": {
    "postgres": true,
    "nexoro_owner": true,
    "nexoro_sec_owner": true,
    "nexoro_admin_definer": true,
    "nexoro_auth_definer": true
  },
  "function_execution_roles": {
    "postgres": "postgres",
    "nexoro_owner": "nexoro_owner",
    "nexoro_sec_owner": "nexoro_sec_owner",
    "nexoro_admin_definer": "nexoro_admin_definer",
    "nexoro_auth_definer": "nexoro_auth_definer"
  }
}
```

Status: documented/source-based EXPECTATION only. `fires_for` and `function_execution_roles` for the four Nexoro roles are not yet observed; Rule A requires this mandatory post-apply verification on TEST before anything touches DEV: after bootstrap creates the four roles, observe (read-only) that an event trigger fires for DDL run as each role and which role the function executes as; if any value differs, the record is withdrawn and T9 stays blocking.
