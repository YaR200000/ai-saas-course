-- READ-ONLY PLAN ONLY. SQL cannot identify a Neon project/branch by itself.
-- Runner MUST verify actual libpq TLS, verify-full, CA, hostname and required
-- channel binding before executing this file. SQL cannot observe client->proxy TLS.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '10s';
SET LOCAL search_path = pg_catalog, public;
DO $$
BEGIN
    IF current_database() <> 'neondb' OR session_user <> 'neondb_owner' OR current_user <> 'neondb_owner'
       OR current_setting('server_version_num')::integer NOT BETWEEN 170000 AND 179999 THEN
        RAISE EXCEPTION 'Unexpected demo database, owner or PostgreSQL version';
    END IF;
END;
$$;
SELECT current_database() AS database, session_user AS login_role,
       current_user AS active_role, current_setting('server_version_num') AS server_version,
       ssl AS backend_ssl_diagnostic, version AS backend_tls_version_diagnostic
FROM pg_stat_ssl WHERE pid = pg_backend_pid();
SELECT n.nspname AS schema, c.relname AS object, c.relkind AS kind,
       pg_get_userbyid(c.relowner) AS owner
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' ORDER BY c.relname;
COMMIT;
