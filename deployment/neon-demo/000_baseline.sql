-- PREPARED ONLY. Execute only after a separately approved verified connection.
-- Not migration 004. Do not use Base.metadata.create_all before 001-003.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL search_path = pg_catalog, public;
DO $$
BEGIN
    IF current_database() <> 'neondb' OR current_user <> 'neondb_owner'
       OR current_setting('server_version_num')::integer NOT BETWEEN 170000 AND 179999 THEN
        RAISE EXCEPTION 'Isolated demo owner/database/PostgreSQL identity required';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','S','f')
        AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                        AND d.objid = c.oid AND d.deptype = 'e')
    ) THEN
        RAISE EXCEPTION 'Empty application schema required; inspect existing state instead of rerunning';
    END IF;
END;
$$;
CREATE TABLE public.users (
    id BIGSERIAL PRIMARY KEY, telegram_id BIGINT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE public.categories (id BIGSERIAL PRIMARY KEY, name VARCHAR(100) NOT NULL);
CREATE TABLE public.transactions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id),
    category_id BIGINT NOT NULL REFERENCES public.categories(id),
    amount NUMERIC(12,2) NOT NULL,
    description TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_transactions_amount_positive CHECK (amount > 0)
);
COMMIT;
