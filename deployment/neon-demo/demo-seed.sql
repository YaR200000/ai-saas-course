-- PREPARED ONLY. Synthetic data, no import and no Telegram/AI API calls.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL search_path = pg_catalog, public;
DO $$
DECLARE
    demo_owner BIGINT;
    demo_category BIGINT;
    item RECORD;
BEGIN
    IF current_database() <> 'neondb' OR current_user <> 'neondb_owner' THEN
        RAISE EXCEPTION 'Isolated demo owner/database required';
    END IF;
    PERFORM pg_advisory_xact_lock(130013);
    INSERT INTO public.users(telegram_id) VALUES (-130000000013)
        ON CONFLICT (telegram_id) DO NOTHING;
    SELECT id INTO STRICT demo_owner FROM public.users WHERE telegram_id = -130000000013;
    FOR item IN SELECT * FROM (VALUES
        ('income',1200.00::numeric,'Demo income','Lesson 13 demo income'),
        ('expense',250.00::numeric,'Demo groceries','Lesson 13 demo groceries'),
        ('expense',33.40::numeric,'Demo transport','Lesson 13 demo transport')
    ) AS data(kind,amount,category,description) LOOP
        INSERT INTO public.categories(name) VALUES (item.category) ON CONFLICT (name) DO NOTHING;
        SELECT id INTO STRICT demo_category FROM public.categories WHERE name = item.category;
        IF (SELECT count(*) FROM public.transactions WHERE user_id=demo_owner AND description=item.description) > 1
           OR EXISTS (SELECT 1 FROM public.transactions WHERE user_id=demo_owner AND description=item.description
                      AND (type<>item.kind OR amount<>item.amount OR category_id<>demo_category OR date<>DATE '2026-12-06')) THEN
            RAISE EXCEPTION 'Demo seed conflicts with existing rows; manual review required';
        END IF;
        INSERT INTO public.transactions(user_id,category_id,type,amount,description,date)
        SELECT demo_owner,demo_category,item.kind,item.amount,item.description,DATE '2026-12-06'
        WHERE NOT EXISTS (SELECT 1 FROM public.transactions WHERE user_id=demo_owner AND description=item.description);
    END LOOP;
END;
$$;
SELECT id AS api_allowed_user_id FROM public.users WHERE telegram_id = -130000000013;
COMMIT;
