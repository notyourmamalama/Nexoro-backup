-- S8-T08 restore drill: a read-only fingerprint of every nexoro* schema.
-- One SELECT (the Supabase SQL editor shows only the last result). Run it on staging, run it on the restored copy, and
-- compare the rows. It changes nothing and prints no secret: only names, counts and md5 digests.
-- Table and schema grants are the effective ones: a restore may leave an owner's own entry out, which means the same.
-- Digests are over names, types, owners, grants, policy and function text, and every row's text form.
with sch as (
  select oid, nspname from pg_namespace where nspname like 'nexoro%'
),
tbl as (
  select c.oid, n.nspname, c.relname, c.relkind, c.relrowsecurity, c.relforcerowsecurity,
         pg_get_userbyid(c.relowner) as owner, (select coalesce(string_agg(i::text, ',' order by i::text), '')
          from unnest(coalesce(c.relacl, acldefault('r', c.relowner))) i) as acl
  from pg_class c join sch n on n.oid = c.relnamespace
  where c.relkind in ('r', 'p')
),
cnt as (
  select t.*,
         case when t.relname = 'task_pictures' then 'not copied'
              when has_table_privilege(t.oid, 'SELECT') then
           (xpath('/row/c/text()', query_to_xml(
             format('select count(*) as c from %I.%I', t.nspname, t.relname), false, true, '')))[1]::text
         else 'no-select' end as n,
         case when t.relname = 'task_pictures' then 'not copied'
              when has_table_privilege(t.oid, 'SELECT') then
           (xpath('/row/h/text()', query_to_xml(
             format('select coalesce(md5(string_agg(x::text, %L order by x::text)), %L) as h from %I.%I x',
                    '|', 'empty', t.nspname, t.relname), false, true, '')))[1]::text
         else 'no-select' end as h
  from tbl t
),
out as (
  select 'a_tables' as section, 'digest' as item,
         md5(string_agg(nspname || '.' || relname || ':' || relkind::text || ':' || owner || ':' || relrowsecurity::text
             || ':' || relforcerowsecurity::text || ':' || acl, '|' order by nspname, relname)) as value
  from tbl
  union all
  select 'a_tables', 'count', count(*)::text from tbl
  union all
  select 'b_columns', 'digest',
         md5(string_agg(t.nspname || '.' || t.relname || '.' || a.attname || ':' || format_type(a.atttypid, a.atttypmod)
             || ':' || a.attnotnull::text || ':' || coalesce(pg_get_expr(d.adbin, d.adrelid), ''),
             '|' order by t.nspname, t.relname, a.attnum))
  from tbl t
  join pg_attribute a on a.attrelid = t.oid and a.attnum > 0 and not a.attisdropped
  left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
  union all
  select 'c_constraints', 'digest',
         md5(string_agg(t.nspname || '.' || t.relname || '.' || k.conname || ':' || pg_get_constraintdef(k.oid),
             '|' order by t.nspname, t.relname, k.conname))
  from tbl t join pg_constraint k on k.conrelid = t.oid
  union all
  select 'd_indexes', 'digest',
         md5(string_agg(schemaname || '.' || tablename || '.' || indexname || ':' || indexdef,
             '|' order by schemaname, tablename, indexname))
  from pg_indexes where schemaname like 'nexoro%'
  union all
  select 'e_policies', 'digest',
         md5(string_agg(t.nspname || '.' || t.relname || '.' || p.polname || ':' || p.polcmd::text || ':'
             || p.polpermissive::text || ':'
             || (select coalesce(string_agg(pg_get_userbyid(r), ',' order by pg_get_userbyid(r)), '')
                 from unnest(p.polroles) r) || ':'
             || coalesce(pg_get_expr(p.polqual, p.polrelid), '') || ':'
             || coalesce(pg_get_expr(p.polwithcheck, p.polrelid), ''),
             '|' order by t.nspname, t.relname, p.polname))
  from tbl t join pg_policy p on p.polrelid = t.oid
  union all
  select 'e_policies', 'count', count(*)::text from tbl t join pg_policy p on p.polrelid = t.oid
  union all
  select 'f_triggers', 'digest',
         coalesce(md5(string_agg(t.nspname || '.' || t.relname || '.' || g.tgname || ':' || pg_get_triggerdef(g.oid),
             '|' order by t.nspname, t.relname, g.tgname)), 'none')
  from tbl t join pg_trigger g on g.tgrelid = t.oid and not g.tgisinternal
  union all
  select 'g_functions', 'digest',
         md5(string_agg(n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || '):'
             || md5(pg_get_functiondef(p.oid)) || ':' || p.prosecdef::text || ':' || pg_get_userbyid(p.proowner)
             || ':' || coalesce(p.proacl::text, '') || ':' || coalesce(p.proconfig::text, ''),
             '|' order by n.nspname, p.proname, pg_get_function_identity_arguments(p.oid)))
  from pg_proc p join sch n on n.oid = p.pronamespace
  where p.prokind in ('f', 'p')
  union all
  select 'g_functions', 'count', count(*)::text
  from pg_proc p join sch n on n.oid = p.pronamespace where p.prokind in ('f', 'p')
  union all
  select 'h_schemas', 'digest',
         md5(string_agg(nspname || ':' || pg_get_userbyid(nspowner) || ':' || (select coalesce(string_agg(i::text, ',' order by i::text), '')
          from unnest(coalesce(nspacl, acldefault('n', nspowner))) i),
             '|' order by nspname))
  from pg_namespace where nspname like 'nexoro%'
  union all
  select 'i_migration_version', 'value',
         coalesce((select string_agg(version_num, ',') from nexoro_migrations.alembic_version), 'none')
  union all
  select 'j_data', 'digest',
         md5(string_agg(nspname || '.' || relname || ':' || n || ':' || h, '|' order by nspname, relname))
  from cnt
  union all
  select 'k_rows', nspname || '.' || relname, n || ' rows, md5 ' || left(h, 10) from cnt
  union all
  select 'z_roles_info_only', rolname,
         'login=' || rolcanlogin::text || ' bypassrls=' || rolbypassrls::text || ' super=' || rolsuper::text
         || ' createrole=' || rolcreaterole::text || ' createdb=' || rolcreatedb::text
         || ' connlimit=' || rolconnlimit::text
  from pg_roles where rolname like 'nexoro%'
)
select section, item, value from out order by section, item;
