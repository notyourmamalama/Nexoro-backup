-- Golden snapshot (T-SQL1). Synthetic config: connection limit 7, default timeouts.
-- Bound parameters are redacted. Review any change to this file.
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog, pg_temp;
CREATE ROLE nexoro_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE nexoro_sec_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE nexoro_admin_definer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE nexoro_auth_definer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE nexoro_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 7;
GRANT nexoro_owner, nexoro_sec_owner, nexoro_admin_definer, nexoro_auth_definer TO postgres WITH INHERIT FALSE, SET TRUE;
ALTER ROLE nexoro_app SET search_path = '';
ALTER ROLE nexoro_app SET statement_timeout = '15s';
ALTER ROLE nexoro_app SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE nexoro_app SET lock_timeout = '5s';
CREATE SCHEMA nexoro AUTHORIZATION nexoro_owner;
CREATE SCHEMA nexoro_migrations AUTHORIZATION nexoro_owner;
CREATE SCHEMA nexoro_sec AUTHORIZATION nexoro_sec_owner;
CREATE SCHEMA nexoro_admin AUTHORIZATION nexoro_admin_definer;
CREATE SCHEMA nexoro_auth AUTHORIZATION nexoro_auth_definer;
SET LOCAL ROLE nexoro_owner;
REVOKE ALL ON SCHEMA nexoro, nexoro_migrations FROM PUBLIC, anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;
GRANT USAGE ON SCHEMA nexoro TO nexoro_app;
GRANT USAGE ON SCHEMA nexoro TO nexoro_auth_definer;
SET LOCAL ROLE nexoro_sec_owner;
REVOKE ALL ON SCHEMA nexoro_sec FROM PUBLIC, anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;
GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_app;
GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_auth_definer;
SET LOCAL ROLE nexoro_admin_definer;
REVOKE ALL ON SCHEMA nexoro_admin FROM PUBLIC, anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;
GRANT USAGE ON SCHEMA nexoro_admin TO nexoro_app;
SET LOCAL ROLE nexoro_auth_definer;
REVOKE ALL ON SCHEMA nexoro_auth FROM PUBLIC, anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC;
GRANT USAGE ON SCHEMA nexoro_auth TO nexoro_app;
RESET ROLE;
CREATE FUNCTION pg_temp.nexoro_set_app_password(verifier text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF verifier IS NULL OR verifier !~ '^SCRAM-SHA-256[$]([1-9][0-9]{3,8}):([A-Za-z0-9+/]{22}==)[$]([A-Za-z0-9+/]{43}=):([A-Za-z0-9+/]{43}=)$' THEN
    RAISE EXCEPTION 'invalid verifier' USING ERRCODE = '22023';
  END IF;
  EXECUTE 'ALTER ROLE ' || quote_ident('nexoro_app') || ' PASSWORD ' || quote_literal(verifier);
EXCEPTION WHEN OTHERS OR query_canceled THEN
  RAISE EXCEPTION 'nexoro bootstrap: setting the application role password failed'
    USING ERRCODE = 'P0001', DETAIL = 'sqlstate=' || SQLSTATE;
END
$fn$;
SELECT pg_temp.nexoro_set_app_password(%s);  -- 1 bound parameter(s): [REDACTED]
DROP FUNCTION pg_temp.nexoro_set_app_password(text);
