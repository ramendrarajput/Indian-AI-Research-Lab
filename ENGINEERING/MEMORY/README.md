# BRAHMA Memory Security, Classification & Deduplication

**Status:** Implemented on the `agentic-ai/execution-authorization-gate` branch; CI verification is tracked separately.  
**Scope:** Memory classification, SAEL-gated verified writes and reads, SQLite audit history, deterministic deduplication, and known access-boundary gaps.

## 1. Purpose and authority

This document is the implementation-facing reference for BRAHMA Memory security. It describes the behavior currently present in the repository, not an aspirational guarantee.

The relevant implementation is in:

- `ENGINEERING/MEMORY/memory_classification.py`
- `ENGINEERING/MEMORY/memory_record.py`
- `ENGINEERING/MEMORY/memory_engine.py`
- `ENGINEERING/MEMORY/memory_access_facade.py`
- `ENGINEERING/AGENTS/ORCHESTRATION/authorized_memory_gateway.py` (`SQLiteMemoryMutationAuditStore`)
- `ENGINEERING/CORE/IMPLEMENTATION/runtime_context.py` (`bind_memory_access`)
- `ENGINEERING/MEMORY/long_term_memory.py`
- `ENGINEERING/MEMORY/sqlite_storage.py`
- `ENGINEERING/AGENTS/ORCHESTRATION/verified_memory_gateway.py`
- `ENGINEERING/AGENTS/ORCHESTRATION/authorized_memory_gateway.py`

## 2. Classification model

`MemoryClassification` is the shared string Enum with three supported values:

| Value | Meaning |
|---|---|
| `INTERNAL` | Default internal project memory |
| `CONFIDENTIAL` | Memory requiring a more restrictive policy |
| `RESTRICTED` | Highest currently defined restriction tier |

`MemoryRecord.classification` is a first-class validated field. A valid Enum value or matching string is accepted; unknown values are rejected. New records default to `INTERNAL`.

Classification is persisted in SQLite. Existing databases are migrated by adding a non-null `classification` column with `INTERNAL` as the compatibility default. This default is a migration policy, not proof that legacy content was reviewed; deployments with sensitive historical records must reclassify them before granting broad access.

## 3. Verified Memory writes

`VerifiedMemoryGateway.store_verified()` is the policy-gated bridge for trusted agent outcomes.

It requires:
- non-empty task and agent identities;
- `verified is True`;
- an authorization reference;
- source provenance;
- a valid `MemoryClassification`;
- an explicit positive result from the injected write authorizer.

The gateway asks the authorizer for `memory.write`. Exceptions and denials reject the write. It adds protected provenance metadata including task ID, agent name, trust level, classification, authorization reference, and source provenance.

When the native MemoryEngine adapter is used, the gateway calls `remember_verified()` and passes classification through to the MemoryRecord. A generic `store()` adapter remains supported; that adapter must independently preserve the supplied metadata and classification contract.

## 4. Verified-write fingerprint and deduplication

`MemoryEngine.remember_verified()` normalizes content using `strip()` and computes a SHA-256 fingerprint over a canonical JSON payload containing:

- task ID;
- agent name;
- source;
- normalized content;
- classification.

The JSON is serialized with sorted keys, compact separators, and UTF-8 encoding. An explicitly supplied `dedupe_key` overrides generated fingerprinting.

`MemoryRecord.dedupe_key` is optional and validated as a non-empty string when present. SQLite persists it and creates a partial unique index for non-null keys. Existing databases receive a nullable `dedupe_key` column and the unique index.

`SQLiteMemoryStorage.get_by_dedupe_key()` provides indexed lookup. `LongTermMemory.add()` checks the key while holding its process-local reentrant lock. If a matching record exists, it returns the persisted record and does not replace it. Otherwise it persists first and updates the in-memory list only after persistence succeeds.

Records without a dedupe key remain independent. SQLite uniqueness is the cross-connection integrity boundary; the in-memory lock only coordinates threads sharing the same LongTermMemory instance.

### Fingerprint semantics and limitations

The fingerprint is deterministic for the fields listed above. It is not a universal semantic duplicate detector: paraphrases, different task IDs, different agents, or different classifications intentionally produce different keys. If task identity is absent from metadata, the canonical payload contains a null task ID; callers should provide stable task and agent IDs for verified task results.

## 5. Authorized Memory reads

`AuthorizedMemoryGateway.retrieve(query, principal_id=...)` obtains candidate records from `memory.long_term.recall(query)` and holds them inside the gateway while it checks each record.

For each candidate it:
1. reads the first-class classification, falling back to legacy metadata only when the field is absent;
2. rejects missing or unknown classifications;
3. requires a non-empty Memory UID;
4. calls the injected authorizer with `action="memory.read"`, resource, principal ID, UID, and classification;
5. returns the record only after an explicit allow and successful audit write.

A missing principal rejects retrieval before querying Memory. Authorization exceptions fail closed. An absent or failing audit sink prevents an otherwise allowed record from being returned.

The principal ID is required to originate from trusted Runtime bootstrap, not agent-generated task content. `RuntimeContext.bind_memory_access()` now accepts a `SecurityManager.Principal`, requires it to be authenticated, checks that the Kernel SecurityManager is healthy, and creates the facade with authorizer closures bound to that exact principal. The Runtime SecurityManager still denies by default when no explicit policy rules and permissions match. The caller must still obtain the Principal from a real trusted authenticator; this repository does not yet implement production authentication.

## 6. Durable read audit

`SQLiteMemoryReadAuditStore` is a callable audit sink that stores:

- principal ID;
- Memory UID (when available);
- action;
- resource;
- allow/deny result;
- reason;
- UTC timestamp.

`list_records()` supports optional principal and decision filters, parameterized SQL, newest-first ordering, and a bounded limit from 1 to 1000. Audit write failure is fail-closed for allowed retrievals.

`SQLiteMemoryReadAuditStore` covers per-record read decisions. `SQLiteMemoryMutationAuditStore` separately records update/delete mutation events with principal, UID, action, resource, outcome, reason, and UTC timestamp. The facade writes an authorized `pending` event before mutation, then a `success`, `not_found`, or `failed` outcome event. If the initial audit write fails, the mutation does not begin. If the final outcome write fails after the storage operation, the durable `pending` event remains for reconciliation; the caller receives the audit failure, but the storage operation may already have completed. Audit database access control, retention, tamper-evidence, rotation, and backup policy remain deployment responsibilities/future work.

## 7. SQLite storage compatibility and conflict behavior

The memories table stores classification and optional dedupe key. Legacy schema migration adds missing columns. The dedupe key uses a unique index that permits multiple NULL values.

Storage upsert behavior updates a row only on primary-key UID conflict. A collision on a different UID's unique dedupe key raises an integrity error; it must not replace the existing row. Callers should resolve an existing dedupe key before attempting a new insert.

## 8. Runtime-facing policy facade and current security boundary

`MemoryAccessFacade` exposes five public capabilities:

- `retrieve(query)` — per-record SAEL authorization and durable read audit;
- `store_verified(record)` — verified, provenance-bearing, SAEL-authorized write;
- `update(record)` — per-record `memory.update` authorization and mutation audit; the existing classification cannot be changed through this operation;
- `delete(uid)` — per-record `memory.delete` authorization and mutation audit;
- `summary()` — aggregate counts only, with no raw records or storage handles.

The facade keeps the raw MemoryEngine reference in a name-mangled, slotted private attribute and does not expose `long_term` or `storage` properties. `RuntimeContext.bind_memory_access()` constructs the facade from a trusted authenticated Principal and the Runtime Kernel SecurityManager, then registers it as `memory_manager` and `memory_access_facade`.

**Important:** this is an opt-in binding API, not automatic construction by the default `RuntimeBuilder`. `RuntimeBuilder` still initializes `memory_manager` as `None`; an authentication/bootstrap integration must explicitly call `bind_memory_access()` after the SecurityManager is initialized and before handing Memory capabilities to agents. Direct MemoryEngine, LongTermMemory and SQLite APIs remain callable by trusted in-process code and are not themselves SAEL-enforced. Python privacy conventions are not a sandbox against hostile code running in the same process.

Therefore the accurate security statement is:

> The Runtime can now issue a narrow policy-gated Memory facade when explicitly bound to a trusted authenticated Principal. Read, verified write, update, and delete operations exposed by this facade are policy-checked. The repository does not yet claim automatic enforcement over every direct Memory API or isolation from malicious in-process Python code.

Do not describe the current state as complete Memory isolation.

## 9. Tests and verification

Relevant test modules:

- `ENGINEERING.MEMORY.test_memory_classification`
- `ENGINEERING.MEMORY.test_memory_deduplication`
- `ENGINEERING.MEMORY.test_memory_access_facade`
- `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access`
- `ENGINEERING.AGENTS.ORCHESTRATION.test_authorized_memory_gateway`
- `ENGINEERING.AGENTS.ORCHESTRATION.test_verified_memory_gateway`

The CI workflow is `.github/workflows/brahma-agentic-ai-tests.yml`.

The 2026-12-05 workflow run #286 passed all 20 CI steps for the prior Memory facade and Runtime read/write binding. The update/delete extension passed the full BRAHMA Agentic AI workflow #287 (21 steps), including Memory mutation audit, facade tests and Runtime-to-SAEL mutation integration: https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47532554321. A second PR-triggered run #288 also completed successfully: https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47532558763.

## 10. Next engineering work

1. Run and pass the corrected deduplication suite.
2. Add multi-process SQLite mutation concurrency and audit reconciliation tests.
3. Put all public Memory reads and writes behind a policy-aware facade.
4. Extend durable audit coverage to every direct internal Memory operation and add reconciliation for pending mutation events.
5. Persist the provenance SHA-256 digest in the same atomic pending intent as the idempotency key. Reconciliation now validates that audit digest before querying authoritative Memory, so a malformed or tampered audit binding cannot be resolved as an absent write.
6. Add a trusted HMAC provenance keyring with key-ID/signature persistence, rotation-aware verification, fail-closed legacy handling, and explicit Runtime bootstrap injection. This is not yet implemented: the current SHA-256 digest is an integrity consistency check, not a keyed authenticity guarantee.
7. Document and test Runtime bootstrap wiring for trusted principal identity and SAEL authorizer construction.

## 11. Durable verified-write audit

`VerifiedMemoryGateway.store_verified()` now requires an audit sink before it can begin a verified Memory write. Runtime binding constructs `SQLiteMemoryWriteAuditStore` and passes it through `MemoryAccessFacade` to the gateway.

The SQLite journal records principal ID, task ID, agent name, classification, provenance reference, authorization reference, outcome, reason, and UTC timestamp. A successful write produces a durable `pending` intent before the adapter call and a `stored` terminal event afterward. Authorization denial/exception and adapter failure are also recorded when the sink is available.

Failure behavior:
- Missing audit sink or failed intent write: do not call the Memory adapter.
- Adapter failure: return failure and attempt a terminal `failed` event.
- Terminal audit failure after the Memory adapter returns: report an ambiguous result with the memory reference, leave the durable `pending` intent, and require reconciliation. Never treat it as a clean success.
- If the SQLite audit store sees an unresolved pending task intent, it blocks another write for that task until a trusted reconciler resolves it. This is conservative task-level blocking; production reconciliation and task-level idempotency coordination remain follow-up work.

The write audit is a separate journal from read and update/delete mutation audit. It is not an atomic cross-database transaction with Memory persistence.

Focused tests:
- `ENGINEERING.AGENTS.ORCHESTRATION.test_verified_memory_gateway`
- `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access`

The Runtime's `bind_memory_access()` accepts `write_audit_database` (default `memory_write_audit.db`) and registers `memory_write_audit_store`. Deployments should configure durable storage paths and backup/retention controls rather than rely on the process working directory.

## 12. Trusted reconciliation for verified-write audit

The verified-write audit now carries the deterministic Memory idempotency key in every audit event. The key is calculated from the same canonical fields used by `MemoryEngine.remember_verified()`: task ID, agent name, source, normalized content, and classification. The gateway passes that exact key to MemoryEngine and the SQLite journal stores it alongside the pending intent.

`MemoryEngine.get_long_term_by_dedupe_key()` exposes a read-only lookup through the existing LongTermMemory storage owner. `TrustedMemoryWriteReconciler` is bound by `RuntimeContext.bind_memory_access()` and registered as `memory_write_reconciler`. It only accepts the native MemoryEngine contract that supports both verified writes with dedupe keys and authoritative lookup; generic `store()` adapters are not automatically reconciled.

Reconciliation behavior:

- `stored_reconciled`: the authoritative dedupe lookup found a record and its task ID, agent, classification, authorization reference, and source provenance all match the durable pending intent. A terminal `stored` event is appended.
- `absent_retry_may_be_authorized`: the authoritative lookup completed and found no record for the exact dedupe key. The reconciler appends `reconciled_absent`; this does not itself write Memory or bypass a fresh SAEL authorization decision.
- `manual_review_required`: the intent lacks a usable idempotency key or a matching key resolves to metadata that does not match the pending intent. The pending state remains unresolved and the gateway continues blocking retries.
- `no_pending_intent`: there is no unresolved pending intent for that task.

If the reconciler cannot append its terminal audit event, the exception is not converted into success; the pending intent remains unresolved. Legacy audit rows are migrated with an empty idempotency key and therefore require manual review rather than unsafe automatic recovery.

The reconciler is a recovery primitive, not a distributed transaction. New verified-write intents use `SQLiteMemoryWriteAuditStore.begin_intent()`: it opens a SQLite `BEGIN IMMEDIATE` transaction, checks for an unresolved pending intent for the task, and inserts the pending row before committing. SQLite serializes competing writers across independent connections/processes, so only one same-task claimant can acquire the intent. A losing claimant does not call the Memory adapter. This is a task-level exclusion boundary; it does not make the audit database and Memory database one atomic transaction. Non-SQLite audit adapters retain a compatibility check-then-write path and do not gain cross-process exclusion from this change. Audit DB access controls, backups, retention and tamper-evidence remain deployment responsibilities.

Focused tests now cover an authoritative match, authoritative absence, and metadata mismatch. They complement the existing terminal-audit-failure/no-blind-retry and SQLite reopen tests.

## 13. Next engineering work

1. Add multi-process reconciliation-vs-retry race tests and verify terminal audit append is serialized with task intent state.
2. Add provenance integrity binding and verification.
3. Continue migrating public Memory access to the policy-aware facade and document remaining direct internal APIs.
4. Run and record the authoritative full CI workflow for the commit containing these changes.


## 14. Multi-process concurrency and crash verification

The verified-write test suite now includes two OS-process tests using Python's `multiprocessing` spawn context and independent SQLite connections:

- `test_sqlite_begin_intent_is_atomic_across_processes` starts two child processes at a shared barrier. Both attempt to claim the same task intent. Exactly one claim must succeed, the other must be rejected, and the journal must contain exactly one pending row.
- `test_crashed_process_leaves_pending_intent_and_retry_blocked` starts a child process that commits a pending intent and then exits abruptly without a terminal event. The parent verifies that the pending state survives process termination and a subsequent atomic claim is rejected.

These tests exercise the SQLite journal's cross-process serialization and durable pending-intent behavior, rather than only thread-level contention. They do not simulate power loss, filesystem corruption, or a crash at every instruction boundary. They also do not yet prove that reconciliation and a new retry are serialized as one cross-resource operation; that remains the next concurrency hardening target.

## 15. Atomic reconciliation and retry coordination

`SQLiteMemoryWriteAuditStore.resolve_pending_atomically()` now owns the terminal transition for an unresolved verified-write intent. It opens a SQLite `BEGIN IMMEDIATE` transaction, reads the latest unresolved pending intent, performs the reconciler's read-only authoritative Memory lookup while the SQLite write lock is held, and appends the terminal `stored` or `reconciled_absent` event before committing.

This serializes a concurrent `begin_intent()` call against reconciliation across independent SQLite connections/processes. A retry attempting to acquire the same task while reconciliation is in progress waits for the transaction; after commit, it observes the terminal event and may acquire a new pending intent. If reconciliation reports a metadata mismatch, missing idempotency key, or the authoritative lookup raises, no terminal event is written and the pending intent remains unresolved.

`test_reconciliation_serializes_with_concurrent_retry_claim` exercises the critical ordering with a blocked authoritative lookup and a concurrent retry thread. It verifies that reconciliation commits its terminal event before the retry claim can succeed. This is still not a distributed transaction with Memory storage: the authoritative read is performed while holding the audit DB write lock, but the Memory DB does not participate in the SQLite transaction. Deployments should keep the lookup bounded and read-only.


## 16. Verified-write provenance integrity binding

Verified Memory writes now compute a canonical SHA-256 provenance digest over the task ID, agent name, Memory classification, source provenance reference, and SAEL authorization reference. Canonical JSON uses sorted keys, compact separators, UTF-8 encoding, and normalized surrounding whitespace on the two references. The digest is stored in the SQLite verified-write audit journal and is also copied into protected Memory metadata as `provenance_integrity_sha256`.

The audit schema is migrated additively with a non-null `provenance_digest` column defaulting to an empty string for legacy rows. All audit insertion, atomic intent acquisition, atomic reconciliation, and list/read paths must preserve this field. A legacy pending intent with no digest cannot be auto-reconciled and remains pending for manual review.

During reconciliation, the digest is recomputed from the durable audit references and compared with `hmac.compare_digest`. The authoritative Memory record must also contain the same protected digest metadata and match the task, agent, classification, authorization reference, and source provenance. A missing or mismatched digest fails closed and leaves the pending intent unresolved.

This is an integrity consistency check, not proof of source authenticity: SHA-256 is unkeyed, so an attacker able to modify both the audit database and Memory metadata can recompute it. Production authenticity requires a separately protected signing/HMAC key or trusted attestation service, key rotation and verification policy, plus access controls and tamper-evident audit retention. Do not describe the current digest as a digital signature.


## 17. HMAC Provenance Authentication and key lifecycle

The verified-write gateway now supports keyed provenance authenticity in addition to the canonical SHA-256 consistency digest.

- `HMACProvenanceKeyring` accepts deployment-supplied key IDs and secrets. Every HMAC-SHA256 secret must contain at least 32 bytes. The keyring object contains key material only in process memory; keys and secrets are never written to SQLite audit rows or Memory metadata.
- Runtime bootstrap must explicitly inject a trusted keyring into `RuntimeContext.bind_memory_access(..., provenance_keyring=...)`. Missing or invalid keyring configuration rejects the Runtime Memory facade binding. Direct `VerifiedMemoryGateway` writes also fail closed when no keyring is present.
- The canonical signed payload binds principal ID, task ID, agent name, classification, source provenance, and authorization reference. Audit records persist only the SHA-256 digest, key ID, and HMAC signature. Memory metadata carries the same key ID/signature for reconciliation.
- SQLite schema migration adds `provenance_key_id` and `provenance_signature` without changing existing rows. Historical rows with blank key ID/signature are deliberately not trusted: reconciliation returns `manual_review_required` before authoritative Memory lookup.
- Rotation uses a new active key while retaining prior keys for verification. Key IDs are immutable within a running keyring: reusing an existing ID is rejected. Signing and verification take a lock-protected key snapshot, and each Memory write pins one key ID/signature for its pending audit, Memory metadata, and terminal audit—even if rotation occurs while the Memory adapter is executing. Operators must retain each retired key for at least as long as any audit/Memory record signed with it may need reconciliation. Removing an old key too early makes those records unverifiable and therefore manual-review only.
- Compromise response is distinct from routine rotation: `revoke_key(key_id)` immediately denies signing and verification for that key in the current keyring; revocation is irreversible for that key ID in that keyring. Rotate to a fresh trusted key ID to restore signing. The environment provider can ingest an operator-managed revoked-ID list from `BRAHMA_PROVENANCE_REVOKED_KEY_IDS_JSON`; revocation changes must be deployed to every Runtime instance and reconciler, not only one process.
- `retire_key(key_id)` removes an inactive key's in-process verification material and keeps its ID revoked; it refuses to retire the active key and unknown IDs. Before retirement, operators must confirm audit/Memory retention and reconciliation windows have elapsed, and preserve any required key backup under separately controlled custody. Retirement is not the same as compromise revocation: compromised keys should be revoked immediately, while routine retirement is governed by retention policy. The current keyring refreshes provider revocation state before every sign/verify operation and merges revocations monotonically (a revoked ID cannot be re-enabled by refresh). Provider refresh errors fail closed. This improves detection for long-lived processes that share a provider source, but it is not a distributed push service: propagation latency depends on the provider's consistency and read availability, and revocation must still be published to every deployment's trusted provider. Key and active-key changes require Runtime re-bootstrap; refresh rejects such changes rather than silently replacing key material.
- Runtime accepts either a prebuilt `HMACProvenanceKeyring` or a `ProvenanceSecretProvider`; supplying both is rejected. The provider contract accepts `load_provenance_keys() -> (mapping[key_id, secret_bytes], active_key_id)` or the extended tuple `(mapping, active_key_id, revoked_key_ids)`. The built-in `EnvironmentProvenanceSecretProvider` reads a JSON map of hex-encoded key bytes from `BRAHMA_PROVENANCE_KEYS_JSON`, the active ID from `BRAHMA_PROVENANCE_ACTIVE_KEY_ID`, and optional revoked IDs from `BRAHMA_PROVENANCE_REVOKED_KEY_IDS_JSON` by default. It fails closed when either value is missing or malformed and does not include secret values in errors. Custom secret-manager/HSM adapters can implement the same provider contract without changing Runtime or Memory code.
- The environment adapter is a deployment-injection fallback, not a full secret manager: environment variables may be exposed to privileged process inspection, crash dumps, diagnostics, or misconfigured deployment logs. Prefer a managed secret store or HSM-backed provider with workload identity, least-privilege access, audit trails, and rotation controls. Do not commit secrets, paste them into chat, or store them in repository configuration or the audit database. Key distribution, access control, backup, and retirement remain deployment responsibilities.

The implementation provides HMAC authentication only when a trusted keyring is supplied. A SHA-256 digest alone is not an authenticity guarantee. Tests cover valid signatures, tampering, unknown and revoked key IDs, rotation (including mid-write rotation), key retirement, environment-provider parsing and fail-closed behavior, live provider revocation refresh and refresh-error denial, Runtime secret-provider bootstrap, and legacy unsigned SQLite migration.


## 18. Authenticated revocation and trust boundary

The revocation prototype is implemented in `ENGINEERING/AGENTS/ORCHESTRATION/authenticated_revocation.py` and is wired into `HMACProvenanceKeyring` and `RuntimeContext.bind_memory_access()`.

### Snapshot contract

`RevocationSnapshot` canonicalizes issuer, strictly positive version, sorted revoked key IDs, issue time, and expiry. The controller validates the trusted issuer and validity window, rejects rollback and same-version/different-payload equivocation, permits identical same-version replay as an idempotent operation, and merges accepted key IDs irreversibly. A SQLite transaction serializes version acceptance and persists the high-water mark, digest, and cumulative revoked IDs.

### Signature modes

- **Preferred production mode:** `Ed25519SnapshotVerifier` accepts only a 32-byte public key and verifies raw Ed25519 signatures. The Runtime does not receive a signing private key. The private key must remain in a separate control-plane publisher or HSM-backed service.
- **Legacy compatibility mode:** the controller can still be initialized with a symmetric HMAC verification key. In this mode, any process holding that key can also mint snapshots. Do not use this mode where Runtime compromise must not grant revocation-publisher authority.
- Public-key mode intentionally has no signing method. Snapshot signatures must be produced outside Runtime.

The `cryptography` package is declared in the root `requirements.txt` and installed by the BRAHMA Agentic AI workflow before tests.

### Runtime and Keyring behavior

`RuntimeContext.bind_memory_access(..., provenance_secret_provider=..., authenticated_revocation_controller=...)` injects the controller into the Keyring. Runtime registers both `provenance_keyring` and `authenticated_revocation_controller` for trusted internal resolution. The Keyring reads the durable revocation checkpoint before signing or verifying, including when no secret provider is configured on that Keyring. In authenticated mode, unsigned provider revocation IDs and unsigned initial revocation IDs are rejected. A missing/unreadable checkpoint fails closed. Applying a signed snapshot persists it through the controller before the Keyring merges the returned revoked IDs.

Legacy deployments that omit the controller retain the previous provider-fed, process-local revocation behavior. That compatibility mode is not authenticated or rollback-proof.

### Concurrency enforcement update (2026-12-06)
A Runtime-to-Runtime regression test now starts a second process with its own `AuthenticatedRevocationController` and `HMACProvenanceKeyring` against the shared checkpoint. The parent accepts a signed revocation for that Runtime's active key before releasing the child to sign. The expected result is denial by the child process after it reads the shared durable revocation state. This complements the lower-level test that checks SQLite transaction contention directly.


A further review found a race window when Keyring signing/verification refreshed the durable revocation checkpoint, released its lock, and only then used the key. Snapshot acceptance could interleave between those operations. The Keyring now holds its re-entrant lock across checkpoint refresh and the cryptographic sign/verify operation; snapshot acceptance uses the same lock while verifying and persisting the snapshot. This establishes both an in-process and a shared-database serialization boundary when authenticated revocation is enabled. The Keyring holds its re-entrant lock and the controller holds a SQLite `BEGIN IMMEDIATE` transaction across checkpoint read and the short cryptographic key-use operation. Snapshot acceptance also uses `BEGIN IMMEDIATE` on the same checkpoint database. Thus, for processes sharing the same SQLite database on a filesystem with working SQLite locking, key use and snapshot acceptance serialize: an already-started key-use transaction may complete first, or an accepted revocation commits first and subsequent key use observes the revoked ID.

A threaded regression test covers same-instance ordering. A multiprocessing regression test holds a key-use transaction in a child process and confirms that a concurrent snapshot acceptance waits until the transaction releases. This is not a distributed lock service: all participating processes must use the same trusted SQLite database on a filesystem that correctly supports SQLite locking. Network filesystems with unreliable SQLite locking, separate database copies, privileged database tampering, and external key-use operations performed outside this transaction are not covered. Keep the transaction limited to the cryptographic operation; do not perform network calls or slow I/O while holding it.

### Implementation follow-up (2026-12-06)

The Ed25519 verifier is now implemented and connected to the Runtime bootstrap path:

- `Ed25519SnapshotVerifier` accepts a raw 32-byte public key and verifies raw Ed25519 signatures using `cryptography`. In public-key mode, `sign_for_testing_or_control_plane()` explicitly refuses to sign; the Runtime holds no private signing key through this interface.
- The Runtime integration test generates a test-only private key outside the controller, injects only the public verifier, applies a signed revocation through the Runtime-registered Keyring, and asserts that the revoked active key cannot sign.
- The Keyring serializes snapshot acceptance with signing/verification under its re-entrant lock. It also reads the controller's durable checkpoint before key use even when no secret provider is configured, allowing separate Keyring instances sharing the trusted checkpoint to observe accepted revocations.
- The workflow installs the declared root `requirements.txt` dependency before running tests. The focused Ed25519 and Runtime tests are included in the existing workflow test modules.

The control-plane private key is not generated, stored, or managed by this repository Runtime. Production must provision it to a separate publisher/HSM and provision only the pinned public key to Runtime. The included tests generate ephemeral private keys solely for test signing.

### Remaining security boundaries

1. The SQLite checkpoint is durable across normal process restarts and serializes concurrent writers, but it is not protected from a privileged attacker who can modify or delete the database. Production deployments need filesystem/database access controls, backup, integrity monitoring, and preferably a separately protected monotonic checkpoint service.
2. The Runtime currently receives the Ed25519 public key through an injected verifier object. Secure provisioning, pinning, key rotation, multi-issuer policy, and emergency trust-root replacement remain deployment/bootstrap responsibilities.
3. The snapshot is a complete cumulative revocation set in this prototype. The controller unions each accepted set with prior IDs, so a later signed snapshot cannot silently un-revoke a key.
4. Runtime-level integration tests cover public-key bootstrap, cross-layer snapshot application, and denial of signing with a revoked key. Full CI results must be checked on the exact commit before describing this as verified.
5. The Ed25519 verifier is the recommended trust boundary; the HMAC path remains only for compatibility and controlled tests.

Do not describe this subsystem as distributed push revocation or fully tamper-proof. It provides authenticated Ed25519 snapshot verification, durable local anti-rollback state, and fail-closed Keyring enforcement when configured with the public-key verifier and a protected checkpoint.

### Revoked provenance enforcement regression coverage (2026-12-06)

The verified-memory gateway test suite now includes two focused revocation-boundary checks:

- test_revoked_key_blocks_verified_memory_write accepts a signed revocation for the active provenance key, then confirms VerifiedMemoryGateway.store_verified() fails closed before the Memory adapter receives a write.
- test_revoked_key_cannot_verify_previously_signed_memory_provenance signs a provenance payload, verifies it before revocation, accepts a signed revocation, and confirms the same historical signature is rejected afterward.

These are regression tests for the Keyring-to-Gateway boundary. They do not by themselves prove that a deployed SAEL authorization decision is revoked or that an already-running agent execution is cancelled. Those require separate authorization lifecycle and execution-interruption tests. The tests added in commit 7f1e82e have not yet been confirmed by a workflow run; do not describe them as CI-passing until the exact commit's Actions result is checked.

### SAEL authority revocation gate (2026-12-06)

SecurityManager now exposes a monotonic, process-local deny override for an exact (principal_id, action, resource) tuple through revoke_authority(). Subsequent authorize() calls for that tuple return a denied AuthorizationDecision with reason authority_revoked. The override is not removable through an agent-facing API and is checked before ordinary permission and policy matching.

Regression coverage:
- test_revoked_authority_denies_subsequent_authorization
- test_revocation_is_exact_to_principal_action_and_resource
- test_revocation_requires_non_empty_identity_tuple
- test_authority_revocation_between_runs_blocks_second_agent_execution

The Runtime-to-SAEL E2E test executes once, revokes the same principal/action/resource tuple, resets the orchestrator, and confirms the next execution is denied before agent.execute() is called.

Important scope limitation: this is a process-local enforcement primitive, not a durable or distributed revocation service. It does not interrupt an agent already inside execute(), and does not invalidate a decision already consumed by an external system. Production rollout requires authenticated control-plane delivery, durable monotonic revocation state, cross-process consistency, and cooperative cancellation/checkpoints for in-flight work. Check CI against the exact implementation commit before treating these tests as passing.

