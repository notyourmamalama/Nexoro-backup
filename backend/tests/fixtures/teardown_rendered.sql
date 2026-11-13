-- Golden snapshot of the test-only teardown.
SET LOCAL lock_timeout = '5s';
SET LOCAL ROLE nexoro_owner;
DROP OWNED BY nexoro_owner;
RESET ROLE;
SET LOCAL ROLE nexoro_sec_owner;
DROP OWNED BY nexoro_sec_owner;
RESET ROLE;
SET LOCAL ROLE nexoro_admin_definer;
DROP OWNED BY nexoro_admin_definer;
RESET ROLE;
SET LOCAL ROLE nexoro_auth_definer;
DROP OWNED BY nexoro_auth_definer;
RESET ROLE;
DROP ROLE nexoro_app;
DROP ROLE nexoro_owner;
DROP ROLE nexoro_sec_owner;
DROP ROLE nexoro_admin_definer;
DROP ROLE nexoro_auth_definer;
