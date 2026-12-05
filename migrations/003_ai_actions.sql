-- REVIEW ONLY. Requires migrations 001 and 002. Never run at startup.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
ALTER TABLE transactions ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD CONSTRAINT ck_transactions_version CHECK (version > 0);
CREATE FUNCTION ai_transaction_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.version := OLD.version + 1;
    RETURN NEW;
END;
$$;
CREATE TRIGGER ai_transaction_version_before_update BEFORE UPDATE ON transactions
FOR EACH ROW EXECUTE FUNCTION ai_transaction_version();

CREATE TABLE ai_pending_actions (
	id UUID NOT NULL,
	owner_id BIGINT NOT NULL,
	thread_id UUID NOT NULL,
	turn_id UUID NOT NULL,
	intent_index INTEGER NOT NULL,
	action_type VARCHAR(24) NOT NULL,
	payload_version INTEGER NOT NULL,
	payload JSONB NOT NULL,
	status VARCHAR(10) NOT NULL,
	target_transaction_id BIGINT,
	expected_transaction_version BIGINT,
	before_snapshot JSONB,
	result_transaction_id BIGINT,
	result_snapshot JSONB,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	resolved_at TIMESTAMP WITH TIME ZONE,
	error_code VARCHAR(40),
	PRIMARY KEY (id),
	CONSTRAINT uq_ai_action_intent UNIQUE (owner_id, turn_id, intent_index),
	CONSTRAINT ck_ai_action_type CHECK (action_type IN ('create_transaction', 'update_category')),
	CONSTRAINT ck_ai_action_status CHECK (status IN ('pending', 'confirmed', 'cancelled', 'failed')),
	CONSTRAINT ck_ai_action_contract CHECK (payload_version > 0 AND intent_index BETWEEN 0 AND 2),
	CONSTRAINT ck_ai_action_expiry CHECK (expires_at > created_at),
	CONSTRAINT ck_ai_action_resolution CHECK ((status = 'pending') = (resolved_at IS NULL)),
	CONSTRAINT ck_ai_action_target CHECK ((action_type = 'create_transaction' AND target_transaction_id IS NULL AND expected_transaction_version IS NULL) OR (action_type = 'update_category' AND target_transaction_id IS NOT NULL AND expected_transaction_version IS NOT NULL AND target_transaction_id > 0 AND expected_transaction_version > 0)),
	CONSTRAINT ck_ai_action_result CHECK (status != 'confirmed' OR (result_transaction_id IS NOT NULL AND result_snapshot IS NOT NULL)),
	FOREIGN KEY(owner_id) REFERENCES users (id)
)

;
CREATE INDEX ix_ai_actions_owner_status_created ON ai_pending_actions (owner_id, status, created_at);

CREATE TABLE ai_action_audit_log (
	id UUID NOT NULL,
	action_id UUID NOT NULL,
	owner_id BIGINT NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	event_type VARCHAR(12) NOT NULL,
	actor_type VARCHAR(8) NOT NULL,
	request_id UUID NOT NULL,
	from_status VARCHAR(10),
	to_status VARCHAR(10) NOT NULL,
	error_code VARCHAR(40),
	before_snapshot JSONB,
	after_snapshot JSONB,
	PRIMARY KEY (id),
	CONSTRAINT ck_ai_audit_event CHECK (event_type IN ('created', 'confirmed', 'cancelled', 'failed', 'error')),
	CONSTRAINT ck_ai_audit_status CHECK (to_status IN ('pending', 'confirmed', 'cancelled', 'failed') AND (from_status IS NULL OR from_status IN ('pending', 'confirmed', 'cancelled', 'failed'))),
	CONSTRAINT ck_ai_audit_actor CHECK (actor_type IN ('ai', 'user', 'system')),
	FOREIGN KEY(action_id) REFERENCES ai_pending_actions (id),
	FOREIGN KEY(owner_id) REFERENCES users (id)
)

;
CREATE INDEX ix_ai_audit_action_time ON ai_action_audit_log (action_id, occurred_at);
CREATE UNIQUE INDEX uq_ai_audit_confirmed ON ai_action_audit_log (action_id) WHERE event_type = 'confirmed';

CREATE FUNCTION ai_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'AI action audit is append-only' USING ERRCODE = '55000';
END;
$$;
CREATE TRIGGER ai_audit_no_update_delete BEFORE UPDATE OR DELETE ON ai_action_audit_log
FOR EACH ROW EXECUTE FUNCTION ai_audit_immutable();
CREATE TRIGGER ai_audit_no_truncate BEFORE TRUNCATE ON ai_action_audit_log
FOR EACH STATEMENT EXECUTE FUNCTION ai_audit_immutable();
COMMIT;
