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
