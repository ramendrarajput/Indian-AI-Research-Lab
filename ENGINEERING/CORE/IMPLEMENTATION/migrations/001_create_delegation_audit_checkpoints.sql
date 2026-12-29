-- BRAHMA delegation audit external checkpoint store.
-- Provision in a separately administered PostgreSQL trust domain.
-- Runtime code intentionally does not create or migrate this table.
CREATE TABLE IF NOT EXISTS brahma_delegation_audit_checkpoints (
    singleton SMALLINT PRIMARY KEY CHECK (singleton = 1),
    format_version INTEGER NOT NULL CHECK (format_version = 1),
    event_count BIGINT NOT NULL CHECK (event_count >= 0),
    last_event_id BIGINT NOT NULL CHECK (last_event_id = event_count),
    head_digest CHAR(64) NOT NULL
        CHECK (head_digest ~ '^[0-9a-f]{64}$'),
    checkpoint_json TEXT NOT NULL
);
