-- PREPARED ONLY: run after 003, as neondb_owner, after separate approval.
-- Creates NOLOGIN role. Password provisioning and LOGIN require a later secure step.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL search_path = pg_catalog, public;
DO $$
BEGIN
    IF current_database() <> 'neondb' OR current_user <> 'neondb_owner' THEN
        RAISE EXCEPTION 'Isolated demo owner/database required';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'render_app') THEN
        RAISE EXCEPTION 'Role already exists: inspect ownership, memberships and grants first';
    END IF;
END;
$$;
CREATE ROLE render_app NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT CONNECT ON DATABASE neondb TO neondb_owner, render_app;
REVOKE CREATE, CONNECT, TEMPORARY ON DATABASE neondb FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO render_app;
ALTER ROLE render_app IN DATABASE neondb SET search_path = pg_catalog, public;

REVOKE ALL ON public.users, public.categories, public.transactions,
    public.ai_pending_actions, public.ai_action_audit_log FROM PUBLIC;
GRANT SELECT (id) ON public.users TO render_app;
-- PostgreSQL requires UPDATE on at least one column even for row locking.
-- This grants real timestamp UPDATE ability; it does not allow identity changes.
GRANT UPDATE (created_at) ON public.users TO render_app;
GRANT SELECT ON public.categories, public.transactions, public.ai_pending_actions TO render_app;
GRANT INSERT (name) ON public.categories TO render_app;
GRANT INSERT (user_id, category_id, amount, description, type, date,
              telegram_chat_id, telegram_message_id) ON public.transactions TO render_app;
GRANT DELETE ON public.transactions TO render_app;
GRANT UPDATE (category_id) ON public.transactions TO render_app;
GRANT USAGE ON SEQUENCE public.categories_id_seq, public.transactions_id_seq TO render_app;

GRANT INSERT ON public.ai_pending_actions TO render_app;
GRANT UPDATE (status, resolved_at, error_code, result_transaction_id, result_snapshot)
    ON public.ai_pending_actions TO render_app;
GRANT INSERT ON public.ai_action_audit_log TO render_app;
-- ORM flush RETURNING of server-generated occurred_at needs column SELECT.
GRANT SELECT (occurred_at) ON public.ai_action_audit_log TO render_app;
REVOKE ALL ON FUNCTION public.ai_transaction_version(), public.ai_audit_immutable() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ai_transaction_version(), public.ai_audit_immutable() TO render_app;
ALTER DEFAULT PRIVILEGES FOR ROLE neondb_owner IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
COMMIT;
