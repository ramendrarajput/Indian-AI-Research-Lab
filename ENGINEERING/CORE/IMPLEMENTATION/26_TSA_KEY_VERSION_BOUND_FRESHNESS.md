# BRAHMA TSA Key Version Binding — Schema v2

## Attestation schema

TSA attestation canonical payload is now schema version 2 and includes
`key_version`. The key version is part of the Ed25519-signed canonical bytes,
so a response cannot silently substitute another registry version without
invalidating the signature.

## Registry-backed verification

`RuntimeCheckpointFreshnessVerifier` can be configured with
`authority_key_registry`. It delegates signature verification to the
root-authorized TSA key lifecycle registry, passing authority ID, key version,
attestation timestamp, canonical payload and signature. Historical key
verification follows the registry's validity and revocation rules.

The deployment-pinned public-key path remains available for compatibility.
Production RuntimeBuilder configuration, however, requires the verifier to
be bound by object identity to the configured TSA registry and remote nonce
store. This prevents supplying one registry to RuntimeBuilder while the
verifier silently uses a different trust source.

## RuntimeBuilder binding contract

When freshness enforcement is enabled, callers must provide:
- TSA key registry with `verify_integrity()`
- Remote nonce store with atomic `consume()`
- Freshness verifier bound to those exact objects
- Timestamp provider
- External audit checkpoint store

The key registry integrity is checked before protected Runtime components are
built. Both initial and pre-activation checkpoint gates use the same bound
verifier, registry and nonce store.

## TSA HTTP schema v2

The HTTPS provider sends request schema version 2 and requires response schema
version 2, including `key_version`. The returned signature is verified by
the freshness verifier, not by trusting the HTTP transport alone.

## Compatibility and deployment boundary

Direct verifier users may continue using a deployment-pinned Ed25519 key.
RuntimeBuilder's configured production freshness mode now requires registry
and remote replay-store dependencies. No PostgreSQL server, TSA private key,
root signing key, or TLS credentials are provisioned by this repository
change; these remain deployment responsibilities.
