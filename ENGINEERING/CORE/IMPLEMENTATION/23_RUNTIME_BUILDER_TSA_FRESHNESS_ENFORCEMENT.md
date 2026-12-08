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
