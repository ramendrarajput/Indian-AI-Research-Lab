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
