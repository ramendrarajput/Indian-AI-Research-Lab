# BRAHMA — Provider Idempotency Execution Contract

**Status:** Implemented foundation; provider-specific integration remains pending  
**Applies to:** Durable dispatch admission and SecureAgentExecutor

## Purpose

Prevent a protected Runtime execution from reserving the same provider-scoped
idempotency key more than once, including when a caller supplies a fresh
execution ID or a worker process restarts.

## Admission contract

When provider idempotency is requested, the caller supplies all three values:

- `provider`: stable provider namespace;
- `idempotency_key`: provider-scoped request identity;
- `payload_digest`: SHA-256 hex digest of the canonical SecureAgentExecutor
  request fingerprint.

The durable SQLite admission transaction records the provider/key pair,
execution ID, and payload digest alongside the dispatch lease. A unique
constraint on (provider, idempotency_key) prevents two execution IDs from
reserving the same provider key.

A repeated key is denied. Reuse of the same key with a different payload
digest is also denied and reported as a conflict. Reservations survive
process restart because they are stored in the durable database.

## Security and failure semantics

- Reservation is performed before the protected operation is dispatched.
- A failed or uncertain operation does not automatically release its key.
- A duplicate reservation is denied before the operation callback is invoked.
- The database transaction serializes concurrent reservations among workers
  sharing the same SQLite database.
- The executor continues to use its execution journal to deny execution-ID
  replay independently of provider-key replay protection.

## Required caller behavior

Callers must generate idempotency keys that are stable for one logical
provider request and must not reuse them for different requests. The provider
namespace must identify the actual provider/account scope consistently.
Payload digests must be derived from canonical request data, not mutable
display text.

## Explicit limitations

This contract establishes durable reservation and local database
coordination. It does not by itself prove that a remote provider honors the
key, that the provider received the request, or that the provider's response
is authentic. Provider-specific adapters must transmit the key, retain the
provider request identifier, authenticate outcome evidence, and define
provider-specific retry semantics.

Cross-process tests must run in CI before claiming multi-process behavior
verified. A shared SQLite file is a coordination mechanism, not distributed
consensus. Deployment must ensure every relevant worker uses the same
durable database and compatible locking/filesystem semantics.

## Validation

Required regression coverage:

1. duplicate key with a new execution ID is denied;
2. same key with a different payload digest is denied;
3. reservation survives reopening the store;
4. concurrent store instances cannot reserve the same key;
5. separate OS processes cannot reserve the same key;
6. SecureAgentExecutor does not invoke the operation callback on duplicate
   reservation.

Passing unit tests do not replace integration tests against each real
provider adapter.
