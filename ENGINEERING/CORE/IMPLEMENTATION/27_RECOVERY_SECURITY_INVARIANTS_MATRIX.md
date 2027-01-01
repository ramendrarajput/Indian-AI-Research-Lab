# BRAHMA Recovery Security Invariants Matrix

**Scope:** Execution Authorization Gate recovery evidence and reconciliation  
**Branch:** `agentic-ai/execution-authorization-gate`  
**Status:** Engineering verification matrix; not a production certification.

This matrix records the security properties enforced by the current recovery implementation and the regression coverage maintained in `test_independent_witness_service.py`. A passing test demonstrates the tested software behavior under its test configuration; it does not certify deployment key custody, external infrastructure, or operational controls.

## Invariant matrix

| ID | Security invariant | Enforcement point | Regression evidence | Remaining boundary |
|---|---|---|---|---|
| REC-01 | Recovery status observation is read-only; the adapter must not execute or retry the external restore. | `ExternalRecoveryEvidenceAdapter.observe/reconcile` | Adapter and reconciliation tests; result reports `automatic_retry: false`. | A production transport must independently guarantee that its status-query endpoint is read-only. |
| REC-02 | Only explicitly allowlisted target IDs may be queried. | Adapter trusted-target allowlist. | Trusted-target and receipt target-binding tests. | Production allowlist provisioning and change control. |
| REC-03 | Receipt schema is exact; missing or unexpected fields are rejected. | `_RECEIPT_FIELDS` validation. | Invalid receipt schema tests. | Versioned schema migration policy for future receipt versions. |
| REC-04 | Receipt signature and target identity must verify before evidence is accepted. | Injected `verify_receipt` callback; production verifier is deployment-supplied. | Real Ed25519 receipt verification, tampering, and wrong-key tests. | Production public-key distribution, rotation, revocation, and HSM/KMS custody. |
| REC-05 | Receipt is bound to the durable intent: target, grant, operation, requester, payload digest, and idempotency key. | `ExternalRecoveryEvidenceAdapter.observe`. | Identity-substitution and idempotency-key mismatch tests. | External target must persist and honor the same idempotency contract. |
| REC-06 | Receipt observation time must be a non-negative integer and cannot be in the future relative to the trusted caller time. | `observe` timestamp validation. | Timestamp validation tests. | Trusted clock source and cross-system clock-skew policy. |
| REC-07 | Only unambiguous `EXECUTED` or `NOT_EXECUTED` outcomes are accepted. | Adapter outcome validation. | Both outcome end-to-end tests; ambiguous outcome rejection coverage. | Target-specific semantics for partial execution must be documented before integration. |
| REC-08 | `EXECUTED` evidence carries a result digest; `NOT_EXECUTED` evidence carries no result digest. | Adapter result-digest validation. | Signed executed/not-executed integration tests. | Independent validation of the external result artifact and its digest. |
| REC-09 | Operator approval is cryptographically verified and bound to the receipt evidence. | Dual-control verifier supplied to authority. | Real Ed25519 dual-control and receipt-digest binding tests. | Production operator identity proofing, separation of duties, key custody, and approval revocation. |
| REC-10 | Expired or future-dated approvals are rejected. | Dual-control approval verifier. | Expired and future-dated approval tests. | Trusted time source and policy-configured maximum approval lifetime. |
| REC-11 | Reconciliation is permitted only for a quarantined execution and is a one-way durable state transition. | Authority transaction and conditional state update. | Duplicate/conflicting receipt replay tests. | Operational recovery runbooks and operator escalation policy. |
| REC-12 | Concurrent workers cannot both win the same reconciliation transition. | SQLite write transaction and conditional state update. | Thread-level and independent-process concurrency tests. | Multi-host deployment requires a database/locking design with equivalent guarantees. |
| REC-13 | Reconciliation evidence is append-only and its hash chain is verifiable. | Reconciliation event persistence and chain verifier. | Chain-validity and single-event assertions in recovery tests. | Hash chains detect modification but do not alone prevent a privileged database administrator from rewriting the entire database; independent anchoring is required. |
| REC-14 | Startup remains closed if required durable security ledgers fail verification. | `ExecutionAuthorizedRecoveryIPCHandler.reconcile_on_startup`. | Startup reconciliation and ledger-verification tests. | Deployment must ensure this startup gate is actually used by the service entrypoint. |
| REC-15 | Authenticated recovery IPC requests are integrity-protected, time-bounded, and single-use. | `RecoveryIPCAuthenticator`. | IPC tampering, expiry/future-time, nonce replay, key rotation, and revocation tests. | Production IPC secret provisioning and host-level isolation. |

## Current evidence and interpretation

The active GitHub Actions workflow is **BRAHMA Agentic AI Tests**. The recovery test suite is part of a broader workflow that also exercises authorization, Runtime-to-SAEL integration, durable state, memory, Knowledge, and scientific revalidation components.

The matrix deliberately distinguishes:
- **Code invariant:** what the current implementation checks.
- **Regression evidence:** what automated tests exercise.
- **Deployment boundary:** what cannot be established by unit/integration tests alone.

A green CI run is evidence that the workflow passed for the commit and environment shown by that run. It is not evidence that a real external recovery target, production identity provider, HSM/KMS, or multi-host database has been deployed and independently validated.

## Release gates before production use

1. Define and review the external target receipt contract, including partial/unknown outcomes and idempotency retention.
2. Integrate production key registries with explicit key IDs, versions, rotation, revocation, and protected private-key custody.
3. Bind operator approval to a trusted identity-provider subject and enforce independent requester/approver separation.
4. Establish trusted time and clock-skew policy across Runtime, operators, TSA, and external targets.
5. Select a multi-host durable database and prove atomic state-transition semantics under failover.
6. Anchor audit checkpoints outside the database trust domain and test restore/tamper detection.
7. Exercise the real service entrypoint to prove startup verification is mandatory and fail-closed.
8. Complete threat modelling, operational runbooks, incident response, and independent security review.

## Universal Intelligence architecture relationship

The recovery authorization layer is a safety boundary for agentic execution. It is not the reasoning engine or multi-agent coordinator. As BRAHMA gains planning, delegation, tools, memory, and autonomous workflows, privileged side effects must pass through the same explicit authority model:

`Plan → Capability Check → Authorization → Execution → Evidence → Audit → Review`

Agents should receive only scoped capabilities, never direct access to privileged recovery executors, signing keys, or unrestricted storage. This keeps greater agent autonomy compatible with least privilege, verifiable actions, and human-governed recovery.

---

**Project BRAHMA — Indian AI Research Lab**  
*Architecture becomes software here.*

| REC-16 | A duplicate protected execution ID is never dispatched again after a prior durable claim, including when the prior process crashed with status `started`. | `SecureAgentExecutor.execute` atomic journal claim and duplicate-ID rejection. | `test_started_journal_record_from_crashed_process_is_not_replayed`, duplicate execution, and uncertain-operation regression tests. | The journal is local SQLite; startup ownership/fencing, cross-host coordination, provider idempotency, and operator-controlled cross-system reconciliation remain separate deployment/integration requirements. |

### Protected execution crash-recovery boundary

The Secure Agent Executor's `started` row is deliberately treated as an ambiguous outcome after process death. The current regression test simulates that condition by reopening the same SQLite journal with a fresh executor and verifies that the operation callback is not invoked a second time. The row remains `started` in this test; it is not evidence that an external operation definitely did or did not occur.

Do not interpret this as distributed exactly-once execution. A provider-side idempotency contract, independently verifiable outcome receipt, explicit operator authorization, and an atomic reconciliation path are still required before safely resolving an ambiguous external side effect. See `ENGINEERING/CORE/KERNEL/16_FAILURE_RECOVERY.md`.


| REC-17 | A consumed dual-control approval set cannot be replayed under a different authorization ID; approval ordering does not change its identity. | Canonical SHA-256 digest of the sorted signed approvals, bundle digest, sequence and expiry; unique partial index on `approval_set_sha256`. | `test_dual_control_approval_set_cannot_be_replayed_with_new_authorization_id` verifies replay rejection even when approval order is reversed. | Existing pre-migration rows have a null approval-set digest and cannot be retroactively proven unique; production rollout should review legacy consumed authorizations before relying on the new index. |

### One-time approval-set consumption update

The recovery authorization ledger now stores an `approval_set_sha256` alongside the authorization ID. The digest is computed from the exact signed approval records in deterministic authority order, plus the bound bundle digest, checkpoint sequence, and expiry. A unique SQLite index prevents the same approval set from being consumed again under a fresh authorization ID. The consumption event records this digest for audit correlation.

Approval timestamps are also validated as actual non-negative integers; Python booleans are rejected rather than accepted as integers. The new regression tests cover approval-set replay with reordered approvals and boolean timestamp rejection.

This change protects the local witness database's one-time consumption semantics. It does not make a local SQLite database tamper-proof or replace independent checkpoint anchoring. CI for the corresponding commits currently reports `startup_failure` with no jobs created; test execution has therefore **not** been confirmed by GitHub Actions.


| REC-18 | A signed external checkpoint cannot be advanced over a retained record whose signature is invalid, whose signer is unknown, or whose signer is revoked. | `SignedExternalCheckpointStore.put_if_newer` verifies the current retained envelope via `get_latest()` before creating a newer signed record. | `test_signed_checkpoint_refuses_to_overwrite_tampered_retained_record` tampers with the retained head and verifies that the next write fails and the old record remains. | This detects invalid retained evidence at the application boundary; it does not prevent a privileged attacker from rolling back both the checkpoint database and its backups. Use independently administered remote/WORM storage and protected sequence custody for that threat. |

### Retained checkpoint write-path hardening

Before signing and publishing a new external checkpoint, the signed store now verifies any existing retained checkpoint. A malformed envelope, invalid signature, unknown signer, or revoked signer causes the write to fail closed rather than allowing a higher sequence to replace the evidence. A regression test confirms that a tampered retained record is not overwritten.

This is application-level tamper-evidence, not protection against rollback of the external store itself. The trust anchor must remain outside the Runtime and witness database trust domains.


| REC-19 | A privileged execution trust snapshot explicitly binds the exact recovery authorization ID in addition to operation, requester, payload, receipt, approvals, approvers, and policy version. | `VerifiedPrivilegedExecutionGrantGateway.issue` derives the authorization ID from the two already-verified matching approvals and includes it in the signed snapshot's expected context. | `test_grant_issued_only_after_receipt_two_signatures_policy_and_snapshot` asserts the complete context, including `authorization_id`. | Approval signature verification and snapshot signature verification remain separate mandatory checks; this binding does not replace either one. |

### Explicit authorization identity in trust snapshots

The privileged execution grant gateway now extracts the single authorization ID shared by the two verified approvals and includes it explicitly in the expected cross-database trust snapshot context. A snapshot issued for another recovery authorization therefore cannot satisfy this gateway's context check, even if the other request has similar operation or payload metadata.

The grant-issuance test now asserts the complete expected snapshot context. GitHub Actions startup failures still prevent treating this regression test as executed or passed.
