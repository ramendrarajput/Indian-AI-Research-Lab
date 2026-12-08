-- Project BRAHMA: TSA nonce anti-replay store
-- Apply using a dedicated schema-migration identity, not the Runtime role.
CREATE TABLE IF NOT EXISTS brahma_timestamp_nonces (
    authority_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    consumed_at BIGINT NOT NULL,
    PRIMARY KEY (authority_id, nonce)
);
