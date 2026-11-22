WITH r AS (
  SELECT oid, rolname, rolsuper, rolinherit
  FROM pg_catalog.pg_roles
  WHERE rolname IN ('nexoro_admin_definer','nexoro_auth_definer','nexoro_owner','nexoro_sec_owner','postgres')
),
d AS (
  SELECT oid, datname, datdba, datacl
  FROM pg_catalog.pg_database
  WHERE datname = pg_catalog.current_database()
),
acl AS (
  SELECT x.grantee, x.grantor, x.privilege_type, x.is_grantable
  FROM d, LATERAL pg_catalog.aclexplode(COALESCE(d.datacl, pg_catalog.acldefault('d', d.datdba))) AS x
)
SELECT pg_catalog.jsonb_build_object(
  'format', 1,
  'stage', 'temp-privilege',
  'session', pg_catalog.jsonb_build_object(
    'user_name', CURRENT_USER,
    'session_name', SESSION_USER,
    'database_name', pg_catalog.current_database(),
    'server_version_num', pg_catalog.current_setting('server_version_num'),
    'read_only', pg_catalog.current_setting('transaction_read_only'),
    'isolation', pg_catalog.current_setting('transaction_isolation')),
  'database', (SELECT pg_catalog.jsonb_build_object(
      'owner', pg_catalog.pg_get_userbyid(d.datdba),
      'datacl_is_null', d.datacl IS NULL,
      'datacl_raw', d.datacl::text) FROM d),
  'acl_expanded', (SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'grantee', CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END,
      'grantor', pg_catalog.pg_get_userbyid(a.grantor),
      'privilege', a.privilege_type,
      'grantable', a.is_grantable)
      ORDER BY a.privilege_type, a.grantee), '[]'::pg_catalog.jsonb) FROM acl a),
  'roles', (SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'role', r.rolname,
      'superuser', r.rolsuper,
      'inherit', r.rolinherit,
      'effective_temporary', pg_catalog.has_database_privilege(r.oid, d.datname, 'TEMPORARY'),
      'effective_create', pg_catalog.has_database_privilege(r.oid, d.datname, 'CREATE'),
      'direct_grant', EXISTS (SELECT 1 FROM acl a WHERE a.grantee = r.oid AND a.privilege_type = 'TEMPORARY'),
      'public_grant', EXISTS (SELECT 1 FROM acl a WHERE a.grantee = 0 AND a.privilege_type = 'TEMPORARY'),
      'is_database_owner', r.oid = d.datdba,
      'inherited_from', (SELECT COALESCE(pg_catalog.jsonb_agg(g.rolname ORDER BY g.rolname), '[]'::pg_catalog.jsonb)
          FROM acl a JOIN pg_catalog.pg_roles g ON g.oid = a.grantee
          WHERE a.privilege_type = 'TEMPORARY' AND g.oid <> r.oid
            AND pg_catalog.pg_has_role(r.oid, g.oid, 'USAGE')),
      'set_only_reachable_grantees', (SELECT COALESCE(pg_catalog.jsonb_agg(g.rolname ORDER BY g.rolname), '[]'::pg_catalog.jsonb)
          FROM acl a JOIN pg_catalog.pg_roles g ON g.oid = a.grantee
          WHERE a.privilege_type = 'TEMPORARY' AND g.oid <> r.oid
            AND pg_catalog.pg_has_role(r.oid, g.oid, 'SET')
            AND NOT pg_catalog.pg_has_role(r.oid, g.oid, 'USAGE')))
      ORDER BY r.rolname), '[]'::pg_catalog.jsonb) FROM r CROSS JOIN d),
  'memberships', (SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'role', pg_catalog.pg_get_userbyid(m.roleid),
      'member', pg_catalog.pg_get_userbyid(m.member),
      'grantor', pg_catalog.pg_get_userbyid(m.grantor),
      'admin_option', m.admin_option,
      'inherit_option', m.inherit_option,
      'set_option', m.set_option)
      ORDER BY pg_catalog.pg_get_userbyid(m.roleid), pg_catalog.pg_get_userbyid(m.member)), '[]'::pg_catalog.jsonb)
      FROM pg_catalog.pg_auth_members m
      WHERE m.member IN (SELECT oid FROM r) OR m.roleid IN (SELECT oid FROM r)),
  'extensions', (SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'name', v.name,
      'version', v.version,
      'installed_in_this_database', EXISTS (
          SELECT 1 FROM pg_catalog.pg_extension e
          WHERE e.extname = v.name AND e.extversion = v.version),
      'superuser', v.superuser,
      'trusted', v.trusted,
      'schema', v.schema)
      ORDER BY v.name, v.version), '[]'::pg_catalog.jsonb)
      FROM pg_catalog.pg_available_extension_versions v
      WHERE v.name IN ('pg_net', 'pg_cron', 'pg_graphql')),
  'supautils_settings_visible_to_session', (SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'name', s.name, 'setting', s.setting) ORDER BY s.name), '[]'::pg_catalog.jsonb)
      FROM pg_catalog.pg_settings s
      WHERE s.name IN ('supautils.privileged_extensions', 'supautils.privileged_role'))
) AS capture;
