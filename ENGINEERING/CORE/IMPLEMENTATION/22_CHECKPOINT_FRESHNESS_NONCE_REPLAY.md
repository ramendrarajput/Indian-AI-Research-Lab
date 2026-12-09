# BRAHMA Runtime Checkpoint Freshness — TSA Nonce Replay Protection

## Purpose

Timestamp attestations are signed by a deployment-trusted TSA key and bind a
checkpoint digest to a timestamp and nonce. Signature and freshness checks do
not, by themselves, prevent the same valid attestation from being replayed.

## Durable nonce consumption

`TimestampNonceReplayStore` stores the pair `(authority_id, nonce)` under a
SQLite primary key. Consumption runs in a `BEGIN IMMEDIATE` transaction.
A duplicate pair is rejected as a replay. Different authorities may use the
same nonce without colliding.

The freshness verifier consumes the nonce only after authority identity,
checkpoint digest binding, Ed25519 signature, maximum age and future-skew
checks have succeeded. Invalid attestations therefore do not burn a legitimate
nonce. Storage errors propagate and fail closed.

## Operational boundary

The nonce database is durable local state, not a remote anti-rollback anchor.
A privileged attacker able to restore or replace that database may also restore
old nonce state. Production deployments must place replay state in a separately
protected durable service or combine it with an independently anchored
monotonic checkpoint. The TSA private key remains outside BRAHMA and must be
managed by the deployment's trusted timestamp service.

## Tests

`test_runtime_checkpoint_freshness.py` covers valid single-use attestations,
duplicate replay rejection, invalid-signature non-consumption, distinct
nonces, stale and future timestamps, checkpoint binding, authority identity,
and local clock high-water behavior.
