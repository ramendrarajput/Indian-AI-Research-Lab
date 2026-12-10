# BRAHMA Trusted Timestamp Authority Provider Contract

## Boundary and responsibility

`HttpTimestampAttestationProvider` is a deployment-configured HTTPS client.
It requests an attestation for the exact canonical external checkpoint bytes
and checkpoint signature. It does not generate or hold TSA private keys and it
does not trust a response merely because it came from the endpoint: the
returned Ed25519 signature must still be checked by
`RuntimeCheckpointFreshnessVerifier` against a public key pinned by deployment
configuration.

## Request contract (schema version 1)

The client POSTs JSON containing the configured authority ID, SHA-256 digest of
the checkpoint payload concatenated with its checkpoint signature, and a
fresh cryptographically random nonce. Requests use HTTPS only.

## Response contract (schema version 1)

The response must be JSON with exactly these fields:
`schema_version`, `authority_id`, `checkpoint_hash`, `timestamp`,
`nonce`, `policy_version`, and base64 Ed25519 `signature`.
Authority, digest and nonce must match the outstanding request. Timestamp and
policy version must be integers; signature must decode to 64 bytes. Response
size is bounded and transport, timeout, malformed JSON, content-type, schema,
or binding errors fail closed.

## Remote replay anchor

The verifier accepts a nonce store implementing atomic
`consume(authority_id, nonce, consumed_at)`. The local SQLite implementation
is useful for development and single-host durability, but it is not a remote
anti-rollback guarantee. Production deployments should inject a separately
operated remote store with atomic uniqueness, authenticated transport, durable
replication, retention policy, monitoring, and administrative separation from
the Runtime host. Storage unavailability must reject startup.

## Operational requirements

- Provision the TSA endpoint and authority ID through trusted deployment
  configuration; never accept them from a user prompt or model output.
- Pin the TSA Ed25519 public key out of band and define rotation/revocation.
- Use TLS certificate validation; do not disable verification.
- Set conservative request timeouts and response-size limits.
- Ensure the TSA independently validates checkpoint request policy and emits
  signatures only after trusted timestamping.
- Protect nonce state from rollback and unauthorized deletion.

## Tests

`test_runtime_tsa_provider.py` covers HTTPS-only configuration, valid response
binding, nonce mismatch, oversized response, invalid content type and
transport failure. Cryptographic signature validation remains the verifier's
responsibility and is covered by the checkpoint freshness tests.


## Independent recovery witness

The trust-root recovery bundle can be checked against an independently provisioned
Ed25519 witness key with `TrustRootTransitionChain.verify_witnessed_recovery_bundle()`.
The witness record signs the canonical SHA-256 digest of the complete bundle, its
trust-root sequence, and the witness timestamp. This detects bundle substitution
and provides an anti-rollback checkpoint when the witness sequence is stored
outside the registry being recovered.

The witness private key and its latest sequence must be held by an independent
control plane (for example, a separately administered HSM-backed service). A
witness record stored only beside the SQLite database does not provide independent
rollback protection. The verifier validates evidence; it does not itself operate
the remote witness service or restore a database.


## Independent Witness Service Core

`independent_witness_service.py` provides a transport-agnostic SQLite-backed
service core. It issues expiring one-time challenges, atomically consumes them
inside an immediate transaction, signs a canonical recovery-bundle digest,
and enforces a non-decreasing trust-root sequence. The signing key is injected
by the deployment and should be held by a separately administered KMS/HSM.

This is not yet a network server, authenticated API, HSM integration, or a
complete disaster-recovery orchestrator. Production deployment must authenticate
callers, protect challenge issuance and checkpoint state independently, configure
backup/restore controls, and pin the witness public key and key-rotation policy
outside the recovery database. Equal sequence checkpoints are currently allowed;
deployment policy should decide whether exact duplicate bundle attestations
are idempotent or should be rejected.


### Witness checkpoint monotonicity and equivocation

The witness service now rejects lower root sequences, rejects a different bundle
digest for an already witnessed sequence, and rejects a witness timestamp earlier
than the persisted checkpoint timestamp. These checks execute while holding the
SQLite `BEGIN IMMEDIATE` write transaction. This protects the single-writer
SQLite service core against conflicting checkpoint updates; multi-instance
deployment must use a shared transactional database with equivalent serialization.


### Witness key lifecycle binding

The witness service accepts the existing root-authorized
`AuditSigningKeyRegistry` through its `key_registry` dependency. When configured,
each attestation resolves the active registered public key at the attestation time
and requires it to match the injected signing key. Attestations carry `key_id`
and `key_version` so verifiers can use the registry's version-bound historical
signature verification after rotation. Deployments that require managed witness
key lifecycle must configure this dependency; unconfigured legacy mode remains
available for existing tests and local development. Private-key rotation and
KMS/HSM custody remain deployment responsibilities.


### Historical witness attestation verification

Witness attestations now cryptographically bind `key_id` and `key_version`
inside the signed canonical payload. The static
`IndependentWitnessService.verify_attestation()` method delegates signature
verification to the existing root-authorized registry's
`verify_checkpoint_signature()`, which checks the exact key version, validity
window, and revocation time. This permits historical verification after routine
rotation while rejecting signatures made at or after revocation. Compromise
policy and independent timestamp evidence remain governed by the registry and
deployment trust policy.


### Dual-control recovery authorization

The witness service now includes a transport-independent verifier for recovery
authorizations requiring exactly two approvals from distinct authority IDs.
Each approval must bind the canonical digest and sequence of the exact recovery
bundle, share the authorization expiry, carry a valid approval timestamp, and
pass the injected authority-signature verifier. This component validates
approval evidence only; the deployment must supply a verifier backed by separate
authority keys and enforce one-time authorization consumption at the recovery
executor boundary.


### One-time recovery authorization consumption

`IndependentWitnessService.consume_dual_control_recovery_authorization()`
verifies the dual-control evidence and inserts its unique
`authorization_id` into a durable SQLite consumption table under
`BEGIN IMMEDIATE`. A repeated authorization ID is rejected by the database
primary-key constraint, preventing concurrent duplicate consumption within
this service database. The caller must consume authorization immediately before
the protected recovery operation and bind the returned authorization ID to its
recovery audit record. This method is not yet wired into RuntimeBuilder; the
RuntimeBuilder currently validates trust-root and checkpoint freshness during
bootstrap, not a recovery authorization workflow.


### Tamper-evident recovery authorization audit

Consumed dual-control authorizations are now recorded in an append-only logical
audit table in the same SQLite transaction as one-time consumption. Each event
binds the authorization ID, bundle digest, sequence, both authority IDs, and
consumption/expiry times. Events form a SHA-256 predecessor chain, and
`verify_recovery_authorization_audit()` validates the chain and event identity.
This detects modification or deletion relative to the retained chain, but does
not prevent a privileged database administrator from rewriting the entire
database; production deployments must periodically anchor the audit head outside
the witness database. RuntimeBuilder has no recovery-execution entry point, so
this audit gate remains in the witness service until a dedicated recovery
executor is introduced.
