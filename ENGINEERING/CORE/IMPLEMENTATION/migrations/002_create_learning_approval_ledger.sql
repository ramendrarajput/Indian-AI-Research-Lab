-- Project BRAHMA: transactional Learning approval lifecycle.
-- Provision with a dedicated schema-migration identity.
CREATE TABLE IF NOT EXISTS brahma_learning_approvals (
 approval_reference TEXT PRIMARY KEY, proposal_id TEXT NOT NULL,
 proposal_digest CHAR(64) NOT NULL CHECK (proposal_digest ~ '^[0-9a-f]{64}$'),
 proposer_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, action TEXT NOT NULL,
 resource TEXT NOT NULL, policy_version TEXT NOT NULL,
 issued_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('ISSUED','CONSUMED','REVOKED')),
 consumed_event_id UUID UNIQUE, consumed_idempotency_key TEXT UNIQUE,
 revoked_at TIMESTAMPTZ, revoked_by TEXT, CHECK (expires_at > issued_at),
 CHECK ((status='ISSUED' AND consumed_event_id IS NULL AND consumed_idempotency_key IS NULL)
 OR (status='CONSUMED' AND consumed_event_id IS NOT NULL AND consumed_idempotency_key IS NOT NULL)
 OR (status='REVOKED' AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS brahma_learning_authorization_events (
 event_id UUID PRIMARY KEY,
 approval_reference TEXT NOT NULL UNIQUE REFERENCES brahma_learning_approvals(approval_reference),
 idempotency_key TEXT NOT NULL UNIQUE, proposal_id TEXT NOT NULL,
 proposal_digest CHAR(64) NOT NULL CHECK (proposal_digest ~ '^[0-9a-f]{64}$'),
 principal_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, action TEXT NOT NULL,
 resource TEXT NOT NULL, policy_version TEXT NOT NULL,
 decision TEXT NOT NULL CHECK (decision='ALLOW'), occurred_at TIMESTAMPTZ NOT NULL,
 canonical_payload JSONB NOT NULL,
 payload_digest CHAR(64) NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$')
);
CREATE TABLE IF NOT EXISTS brahma_learning_audit_outbox (
 event_id UUID PRIMARY KEY REFERENCES brahma_learning_authorization_events(event_id),
 canonical_payload JSONB NOT NULL,
 payload_digest CHAR(64) NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
 delivery_status TEXT NOT NULL DEFAULT 'PENDING'
 CHECK (delivery_status IN ('PENDING','DELIVERED','FAILED')),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
 last_attempt_at TIMESTAMPTZ, last_error TEXT, delivered_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS brahma_learning_outbox_pending_idx
 ON brahma_learning_audit_outbox(delivery_status,event_id)
 WHERE delivery_status <> 'DELIVERED';

-- Authorization decisions are immutable. Corrections are new events.
CREATE OR REPLACE FUNCTION brahma_learning_reject_event_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Learning authorization events are append-only'; END;
$$;
DROP TRIGGER IF EXISTS brahma_learning_events_no_update ON brahma_learning_authorization_events;
CREATE TRIGGER brahma_learning_events_no_update
BEFORE UPDATE OR DELETE ON brahma_learning_authorization_events
FOR EACH ROW EXECUTE FUNCTION brahma_learning_reject_event_mutation();

-- Outbox delivery metadata may change; the event payload and digest may not.
CREATE OR REPLACE FUNCTION brahma_learning_guard_outbox_payload()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.event_id IS DISTINCT FROM OLD.event_id
 OR NEW.canonical_payload IS DISTINCT FROM OLD.canonical_payload
 OR NEW.payload_digest IS DISTINCT FROM OLD.payload_digest
 THEN RAISE EXCEPTION 'Learning audit outbox payload is immutable'; END IF;
 RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS brahma_learning_outbox_payload_immutable ON brahma_learning_audit_outbox;
CREATE TRIGGER brahma_learning_outbox_payload_immutable
BEFORE UPDATE ON brahma_learning_audit_outbox
FOR EACH ROW EXECUTE FUNCTION brahma_learning_guard_outbox_payload();

-- Lease and retry metadata for independently running audit outbox workers.
ALTER TABLE brahma_learning_audit_outbox
    ADD COLUMN IF NOT EXISTS lease_token UUID,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
CREATE INDEX IF NOT EXISTS brahma_learning_outbox_claim_idx
    ON brahma_learning_audit_outbox(next_attempt_at, event_id)
    WHERE delivery_status IN ('PENDING','FAILED');

-- Explicit terminal state after the configured retry budget is exhausted.
ALTER TABLE brahma_learning_audit_outbox
    DROP CONSTRAINT IF EXISTS brahma_learning_audit_outbox_delivery_status_check;
ALTER TABLE brahma_learning_audit_outbox
    ADD CONSTRAINT brahma_learning_audit_outbox_delivery_status_check
    CHECK (delivery_status IN ('PENDING','DELIVERED','FAILED','DEAD'));
