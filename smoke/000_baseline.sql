-- Synthetic isolated smoke database only. Existing migrations are applied next.
CREATE TABLE users (id BIGSERIAL PRIMARY KEY, telegram_id BIGINT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE categories (id BIGSERIAL PRIMARY KEY, name VARCHAR(100) NOT NULL);
CREATE TABLE transactions (id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id),
    category_id BIGINT NOT NULL REFERENCES categories(id), amount NUMERIC(12,2) NOT NULL,
    description TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_transactions_amount_positive CHECK (amount > 0));
INSERT INTO users(telegram_id) VALUES (100001);
INSERT INTO categories(name) VALUES ('Synthetic');
