# RuntimeBuilder TSA Freshness Enforcement

## Protected gate sequence

When configured with an external audit checkpoint store, RuntimeBuilder first
validates the session registry integrity and verifies the externally anchored
checkpoint signature and local audit-chain prefix. If checkpoint freshness is
configured, it then obtains a timestamp attestation and verifies it against the
exact canonical checkpoint payload and checkpoint signature.

The same sequence runs again immediately before the signed session lease is
registered and activated. The timestamp provider is invoked independently at
each gate and must return a fresh attestation with a new nonce. The verifier's
nonce replay store rejects reuse.

## Required injection contract

- `checkpoint_freshness_verifier`: an object implementing `verify(...)`.
- `timestamp_attestation_provider`: callable accepting the verified
  `RuntimeAuditCheckpoint` and returning
  `(CheckpointTimestampAttestation, signature_bytes)`.
- Both dependencies must be supplied together and require an external
  checkpoint store. RuntimeBuilder does not generate TSA keys, timestamps,
  nonces, or attestations.

The verifier uses the Session Registry's validated clock. TSA unavailability,
malformed provider output, invalid signatures, stale/future timestamps,
checkpoint mismatch, nonce replay, or replay-store failure propagates and
prevents session activation.

## Deployment note

The TSA provider and its private key belong to an independently operated
trusted timestamp service. The nonce replay store must be protected against
privileged rollback; production should use a remote durable anti-replay anchor.


## RuntimeBuilder enforcement mode

RuntimeBuilder.build() exposes require_checkpoint_freshness.

- Set require_checkpoint_freshness=True in protected production bootstrap. Before constructing Runtime dependencies, the builder rejects a missing session registry, external checkpoint store, audit key registry, TSA freshness verifier/provider, TSA key registry, or timestamp nonce replay store.
- With the flag enabled, the existing initial and pre-activation checkpoint gates both require freshness verification. A failed gate must prevent session_registry.register(...).
- The default is False for legacy/test compatibility. This means TSA freshness is not globally mandatory unless the deployment bootstrap explicitly opts in; deployments must set the flag rather than assume it is enabled automatically.

CI coverage includes missing-dependency rejection and lifecycle regressions that assert session registration is not reached when freshness validation fails at either gate.

## End-to-end protected deployment composition

The supported production injection path is:

`ProtectedRuntimeBootstrapProvider` → `BootManager` → `RuntimeBuilder.build()`.

A deployment that opts into `require_checkpoint_freshness=True` must inject
all of the following into `ProtectedRuntimeBootstrapProvider`:

- `audit_checkpoint_store`: independent store implementing
  `load_latest()`.
- `audit_checkpoint_verifier`: signature verifier implementing
  `verify(payload, signature)`. This is required by the
  `RuntimeSessionRegistry.verify_external_audit_checkpoint()` contract even
  when the separate audit key registry is configured.
- `audit_key_registry`: trusted Runtime audit signing-key registry with
  `verify_integrity()`.
- `checkpoint_freshness_verifier`: verifier bound to the exact injected TSA
  key registry and nonce replay store.
- `timestamp_attestation_provider`: callable TSA adapter.
- `tsa_key_registry`: trusted TSA key registry with `verify_integrity()`.
- `timestamp_nonce_replay_store`: durable anti-replay store implementing
  `consume()`.

The provider rejects an incomplete required configuration during
construction. Its returned BootManager contract carries the dependencies and
the enforcement flag without creating trust roots, keys, stores, or credentials.
BootManager forwards the same objects and flag to RuntimeBuilder. RuntimeBuilder
performs its own fail-fast dependency validation and cryptographic/integrity
checks before session activation.

The flag defaults to `False` for compatibility. This is an explicit deployment
policy choice: a deployment must opt in and supply the complete trust
composition; merely using an OIDC or signed-session protected bootstrap does
not implicitly enable TSA freshness enforcement.

## Protected bootstrap lifecycle integration coverage

The OIDC bootstrap integration suite now exercises the composed path
`ProtectedRuntimeBootstrapProvider` → `BootManager` → `RuntimeBuilder.build()`
with a real signed TSA key registry, Ed25519 TSA signing key, durable SQLite
nonce replay store, signed Runtime session lease, and injected audit checkpoint
dependencies.

The successful-start scenario verifies that the boot path obtains separate TSA
attestations for the initial and pre-activation freshness gates, uses distinct
nonces, completes Runtime startup, and leaves the signed session active. It then
shuts down the Runtime and verifies that the session is no longer active.

The fail-closed scenario makes the timestamp provider unavailable and asserts
that boot propagates the provider failure and does not leave an active Runtime
session. The provider fixtures use the capability authority's actual
`issue()` / `verify()` contract and identify the checkpoint signing key and
version so the audit checkpoint gate is exercised rather than bypassed.

BootManager rollback is also guarded for failures that occur before
RuntimeBuilder has created a context: session revocation is attempted through
the protected registry, while ShutdownSequence is invoked only when a Runtime
context exists. This preserves the original boot exception rather than
introducing a cleanup error from a missing context.

CI coverage for this composed path is included in the Agentic AI workflow,
alongside the existing Runtime lifecycle, TSA freshness, nonce replay, remote
nonce-store, and PostgreSQL concurrency tests. The integration fixtures use
test-owned keys and local stores; production deployments must still provide
independently operated trust roots, checkpoint storage, TSA service, and
rollback-resistant nonce persistence.


## TSA compromise quarantine and historical trust policy

The TSA key registry supports a separate root-authorized, append-only compromise
record for a specific authority key version. A compromise record is signed by
the configured trust root, must refer to a previously registered key version,
and is protected by SQLite UPDATE/DELETE immutability triggers. Registry
integrity verification checks the canonical record bytes and root signature.

The historical-attestation policy is explicit and signed as part of the
compromise record:

- `REJECT_ALL` is the default and permanently rejects every attestation
  referencing the quarantined key version, including attestations whose
  timestamp predates compromise discovery.
- `PRESERVE_PRE_COMPROMISE` is an exceptional policy requiring a root-signed
  `effective_at` timestamp no later than `compromised_at`. Only attestations
  timestamped strictly before `effective_at` can proceed to the existing
  key-validity and revocation checks. Attestations at or after that boundary
  are rejected.

This distinction separates discovery time from the estimated effective
compromise time. The latter must be selected by an authorized incident
response process; it must not be inferred automatically from a TSA-supplied
timestamp. Production policy should prefer `REJECT_ALL` when compromise
scope or onset cannot be established with high confidence.

The current implementation records compromise quarantine in the TSA registry.
It does not rotate the trust root or make an independent offline recovery
authority appear automatically. Root rotation, trust-anchor distribution,
recovery authorization, and deployment-wide cache invalidation remain separate
deployment/security milestones. CI verification for the policy-specific tests
must pass before this section is treated as release-verified.


### Backward-compatible compromise-record migration

The compromise registry migration adds the explicit historical-policy columns
without rewriting the signed payload of existing records. Integrity verification
recognizes the original schema-version-1 canonical payload and verifies its
original root signature byte-for-byte. Migrated legacy records receive the
fail-closed `REJECT_ALL` policy; they are never silently upgraded to historical
preservation. New records use schema version 2 and bind the policy and optional
effective compromise time into the root-signed canonical payload. Unknown schema
versions and inconsistent migrated columns fail integrity verification.
