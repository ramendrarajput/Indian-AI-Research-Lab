# BRAHMA TSA Key Lifecycle and Remote Anti-Replay Store

## TSA key lifecycle

`TimestampAuthorityKeyRegistry` provides a TSA-specific facade over the
root-authorized immutable Ed25519 key registry. Registration and revocation
records are signed by the deployment trust root. Key versions increase
monotonically; an active version must be revoked before rotation. Resolution
rejects unknown, revoked, or out-of-validity keys. Integrity verification
checks the root signatures, canonical event payloads, SQLite integrity and
append-only triggers.

The TSA signing private key is never stored in BRAHMA. The root signing key
must be held by a separate deployment control plane / HSM and its public key
pinned in trusted configuration.

## Remote nonce replay store

`PostgreSQLTimestampNonceReplayStore` implements the atomic consume contract
using a PostgreSQL primary key over `(authority_id, nonce)`. An INSERT and
commit are the single-use operation. SQLSTATE 23505 is treated as replay;
connectivity, authorization, timeout, and other database failures propagate
unchanged so RuntimeBuilder can fail closed.

The adapter accepts an injected connection factory. Production configuration
must use TLS with certificate verification, least-privilege credentials,
network segmentation, durable backups/replication, and independent database
administration. The table name is restricted to a simple identifier.

## Deployment and integration boundary

This commit supplies the adapter and tests; it does not provision a PostgreSQL
cluster, credentials, TLS certificates, TSA private keys, or root trust anchor.
The current freshness verifier already accepts a nonce store implementing
`consume`, so deployments can inject this adapter without changing the
verification algorithm. TSA key registry integration into the verifier's
active key resolution is a follow-on integration task; until then the verifier
continues to use its deployment-pinned Ed25519 public key.

## Tests

`test_runtime_tsa_security.py` covers root-authorized registration, revocation,
rotation, lifecycle integrity, duplicate nonce mapping, database outage
propagation, and table identifier validation.


## Atomic PostgreSQL consume semantics (review update)

Nonce consumption uses a single
`INSERT ... ON CONFLICT (authority_id, nonce) DO NOTHING RETURNING nonce`
statement. A returned row means the nonce was newly consumed; no returned row
means replay and the transaction is rolled back. If the configured table does
not have the required unique/primary-key constraint, PostgreSQL rejects the
conflict target and the storage error propagates. The adapter must never
silently fall back to a non-atomic read-before-write check.

The application role should be limited to the required table operations. The
current adapter initializes the table with `CREATE TABLE IF NOT EXISTS`; in
hardened production deployments, provision the schema through a separate
migration identity and adapt runtime permissions to the deployment's migration
policy.


## Schema provisioning boundary

The runtime PostgreSQL adapter no longer creates or migrates its table in
`__init__`. Production schema provisioning must be performed by a separate
migration identity before Runtime startup. The runtime connection factory
should use a least-privilege application role limited to the required INSERT
operation (and only any narrowly required access validated by deployment).
Missing table, missing unique constraint, permissions, TLS, and connectivity
failures propagate and prevent freshness verification from succeeding.

## Optional live concurrency integration test

`test_runtime_tsa_security.py` contains an opt-in test gated by
`BRAHMA_TEST_POSTGRES_DSN`. It creates a disposable table with the required
primary key, submits 24 concurrent consumes for the same authority/nonce, and
asserts exactly one acceptance and 23 replay rejections. Without a disposable
PostgreSQL DSN (and psycopg installed), the test is skipped. Unit mocks do not
substitute for this live database test.
