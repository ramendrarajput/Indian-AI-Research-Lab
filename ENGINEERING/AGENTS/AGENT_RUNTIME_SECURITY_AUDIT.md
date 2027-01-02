# BRAHMA Agent Runtime & Orchestration Security Audit

**Branch:** `agentic-ai/execution-authorization-gate`  
**Audit scope:** Runtime public facade, protected BootManager, Agent capability service, Orchestrator, orchestration context/pipeline, and Master Agent Architecture.  
**Status:** Source-level audit with selected regression tests and CI evidence. Not a penetration test, hard-preemption proof, or production certification.

## Executive summary

BRAHMA already has meaningful protected-runtime building blocks: trusted bootstrap inputs, signed Runtime session validation, a Runtime-bound capability service, explicit SAEL authorization, and fail-closed execution when no authorizer is configured. The protected BootManager path issues an Agent-scoped capability and passes it to the Orchestrator; the Orchestrator verifies capability, session, and policy before entering the EXECUTION stage.

The audit found enforcement gaps that should be closed before describing Agent execution as comprehensively capability-secured.

## Findings

### AR-01 — Authorization is stage-scoped, not side-effect-scoped

**Evidence:** Orchestrator.execute_pipeline() calls agent.reason(), agent.plan(), agent.reflect(), and agent.learn() directly. Explicit capability and SAEL checks occur in _authorize_execution() only at the EXECUTION stage.

**Risk:** The architecture assumes reasoning/planning/reflection/learning are cognition-only. Python Agent implementations can perform network, filesystem, database, or tool side effects from any of these methods. The Orchestrator does not technically prevent those side effects.

**Required action:** Separate pure cognition from effects. Route every tool, network, filesystem, memory mutation, and inter-agent dispatch through Runtime-owned capability-checked gateways. Add hostile-Agent tests whose non-execution methods attempt side effects; deny calls without the appropriate capability.

### AR-02 — One broad capability covers the entire Agent execute call

**Evidence:** BootManager.execute_agent() issues one token with action agent.execute and the configured Runtime execution resource. AgentCapabilityService revalidates token scope, live Runtime session, and current SAEL policy. The Orchestrator checks it before execution and installs a cooperative cancellation checkpoint.

**Risk:** This authorizes entry into agent.execute() as a whole. It does not prove that individual tools/actions invoked inside that method are each checked against their own action/resource scopes. A broad executor can become a confused-deputy boundary if it exposes powerful tools directly.

**Required action:** Complete a Runtime-owned Tool/Action Gateway. Each invocation must declare canonical tool ID, action, resource, requesting Agent ID, task/correlation ID, and bounded input digest. Verify live capability and SAEL policy immediately before dispatch. Add cross-Agent, cross-tool, cross-resource, revoked-session, and policy-change tests.

### AR-03 — Cooperative cancellation is not a sandbox

**Evidence:** authorization_checkpoint is attached to OrchestrationContext; the Orchestrator calls raise_if_cancelled() immediately before and after agent.execute(). Long-running Agent code must voluntarily call the checkpoint to observe revocation during execution.

**Risk:** Arbitrary Agent code can ignore the cooperative checkpoint, block indefinitely, or perform side effects after revocation. This is not process isolation, preemption, or a hard execution deadline.

**Required action:** Run untrusted or third-party Agent/tool implementations in a separately supervised process/container with OS-level identity, resource limits, bounded IPC, kill/timeout handling, and revocation-aware dispatch. Treat in-process cooperative checks as defense-in-depth only.

### AR-04 — Shared orchestration context needs an explicit data contract

**Evidence:** OrchestrationContext carries observation, objective, reasoning, planning, execution, reflection, learning, memory, knowledge, environment, constraints, metadata, and knowledge_gateway. fork_for_task() deep-copies most mutable state but intentionally shares cancellation_token, cancellation_check, and knowledge_gateway.

**Risk:** Task forks do not express per-Agent field visibility or write ownership. Sharing the gateway is acceptable only if every gateway operation independently authenticates the calling Agent/task and applies policy. A shared facade reference must not imply shared authority.

**Required action:** Define immutable task envelopes and per-Agent context projections. Bind gateway calls to authenticated Agent/task identity, not mutable context claims. Add tests for cross-Agent context leakage and unauthorized memory/knowledge access.

### AR-05 — Compatibility Runtime is a distinct trust mode

**Evidence:** Runtime has a protected path when constructed with protected_boot_manager; its compatibility path boots RuntimeKernel directly and follows a different execution route. Orchestrator defaults to no authorizer and denies execution unless explicitly configured.

**Risk:** The two modes have materially different bootstrap guarantees. Callers must not mistake a compatibility Runtime for a protected Runtime.

**Required action:** Add tests proving compatibility mode cannot perform protected side effects, and expose an explicit Runtime security mode/health report. Production deployments requiring privileged actions must reject compatibility mode at the service boundary.


### AR-06 — Learning proposals lack a governed approval and promotion lifecycle

**Evidence:** `GeminiLearning.validate()` now rejects malformed proposals and requires `LearningStatus.CREATED`. `GeminiLearning.apply()` deliberately returns `False`, preventing implicit model-driven self-modification. The shared `AgentLearning` interface defines `learn()`, `validate()`, and `apply()`, but does not define a durable reviewer identity, approval decision, proposal digest, expiry, revocation, or append-only promotion record.

**Risk:** Validation establishes structural acceptability, not truth, safety, provenance, or permission to change trusted Agent behaviour. A future implementation that treats `validate() == True` as approval would collapse proposal review and authorization into one unsafe step. Capability and constraint changes are especially sensitive because they can expand authority or weaken controls.

**Required action:**

1. Keep model output in an untrusted proposal state. Validation must never imply approval.
2. Bind every review decision to the exact immutable proposal digest, proposal ID, reviewer Principal, policy version, decision timestamp, and allowed change scope.
3. Require explicit authorization from a separately trusted review boundary. Reject self-approval by the proposing Agent and reject stale, replayed, expired, or already-consumed decisions.
4. Record proposal creation, review, rejection, revocation, and any later promotion in a durable append-only audit trail. Do not rely on mutable `LearningResult.metadata` as the audit record.
5. Separate knowledge promotion from changes to capabilities, constraints, tools, Runtime policy, or executable code. Authority-expanding changes require a stronger approval policy and independent verification.
6. Make revocation and rollback explicit. If the approval service, audit store, policy source, or provenance check is unavailable, promotion must fail closed.
7. Add adversarial tests for digest substitution, reviewer spoofing, proposer self-approval, replay, expiry, revoked approval, policy-version drift, concurrent approval consumption, and audit-store failure.

**Current implementation status (2026-12-30):** The Gemini knowledge-only path now binds authorization to a SHA-256 proposal resource, requires a provider exposing atomic `verify_and_consume()`, and requires an audit sink whose `append()` returns literal `True`. Regression tests cover malformed proposals, proposal digest changes, verify-only providers, single-use consumption, and audit append returning false or raising. This is still an authorization eligibility check; `GeminiLearning.apply()` remains disabled and no Memory mutation is performed.

**AR-06A — Approval consumption and audit append are not one transaction**

**Evidence:** `SecurityManager.authorize()` invokes `verify_and_consume()` before calling the Learning audit sink's `append()`. If the audit append fails, authorization is denied but the approval may already be consumed. The existing `PostgreSQLAuditCheckpointStore` in `ENGINEERING/CORE/IMPLEMENTATION/audit_checkpoint.py` is an external compare-and-set anchor specifically for the Delegation audit hash-chain; it is not a Learning approval ledger or a transactional outbox for Learning events.

**Risk:** A transient audit-store outage can burn a valid one-time approval without producing a durable promotion authorization record. Retrying safely then requires a new approval. Treating the Delegation checkpoint store as if it solved this problem would create a false assurance.

**Required action:** Design a Learning-specific transactional lifecycle with a durable approval state machine and audit/outbox record committed atomically in one trusted datastore, or use an explicit two-phase protocol with recoverable pending/committed states and idempotency keys. Define crash recovery and reconciliation before enabling promotion. Keep the current fail-closed behavior until this is implemented and tested against real PostgreSQL.



### AR-06A implementation contract — Learning approval transaction boundary

The next implementation must not compose `verify_and_consume()` and `AuditSink.append()` as two independent commits. The Learning authorization path needs one transaction-owning service (or repository) that performs the complete decision lifecycle against one trusted PostgreSQL database connection:

1. Begin a database transaction and lock the approval row for the supplied approval reference (for example, `SELECT ... FOR UPDATE`).
2. Validate the approval issuer/reviewer identity, authenticated requesting Principal, exact action, exact proposal digest/resource, allowed scope, policy version, issue/expiry window, revocation state, and unused status. Reject proposer self-approval.
3. Insert the immutable authorization/audit event and its outbox delivery record in the same database transaction. The event must include a unique event ID, approval reference, proposal ID and digest, reviewer ID, requesting Principal ID, action/resource, policy version, decision, timestamp, and idempotency key.
4. Mark the approval consumed and associate it with that event/idempotency key in the same transaction. Commit once. Any validation, uniqueness, insert, or update failure rolls back all three effects.
5. Return an allowed decision only after the commit succeeds. A retry with the same idempotency key must return the original committed outcome without consuming another approval or creating a duplicate event; a different key must not reuse a consumed approval.
6. Deliver the outbox record to any independently administered append-only audit destination asynchronously with retry, deduplication, monitoring, and reconciliation. External delivery failure must never erase the locally committed audit/outbox record or cause the approval to become reusable.

**Minimum durable records (logical schema, not yet implemented):**

- `learning_approvals`: approval reference (unique), proposal ID/digest, reviewer identity, permitted action/scope, policy version, issued/expiry timestamps, status (`ISSUED`, `CONSUMED`, `REVOKED`), consumed event/idempotency key, and revocation metadata.
- `learning_authorization_events`: append-only event ID, approval reference, proposal digest, principal/reviewer IDs, action/resource, policy version, decision, timestamp, and idempotency key (unique).
- `learning_audit_outbox`: event ID (unique), canonical event payload/digest, delivery status, attempts, and last error/time; workers may update delivery metadata but may not rewrite the event payload.

**Concurrency and recovery invariants:** Concurrent requests for one approval must serialize on the approval row; at most one distinct idempotency key may consume it. A process crash before commit leaves no consumed approval and no event; a crash after commit leaves a durable consumed approval plus event/outbox row for replayable delivery. Revocation and consumption must serialize against each other. Policy-version drift, database unavailability, ambiguous commit outcome, malformed rows, and audit integrity failures all fail closed for new authorization. An ambiguous commit must be resolved by querying the idempotency key, never by blindly consuming again.

**Trust boundary:** The approval/authorization transaction service owns the database connection and transaction. Agents, Gemini adapters, and callers receive neither raw SQL access nor database credentials. The existing Delegation checkpoint CAS store is not reused as this ledger. Add real-PostgreSQL integration tests for concurrent consumption, rollback at every write boundary, crash/restart recovery, duplicate idempotency retries, revocation races, expiry, policy drift, and outbox redelivery before any promotion implementation is enabled.

**Status:** This section is a design contract only. No Learning PostgreSQL ledger, migration, transactional service, outbox worker, or real-PostgreSQL integration test is claimed to exist yet.

**Implementation constraint:** Do not enable `apply()` merely because an approval data class exists. Keep application disabled until the trusted reviewer, durable audit, replay protection, revocation, and policy-enforcement path are integrated and tested end to end.


### AR-07 — Delegation lineage and descendant revocation

**Evidence:** `AgentDelegationGrant` binds each child grant to its parent grant, parent Agent, Principal, task, depth, action/resource scope, and bounded lifetime. `validate_child_grant()` rejects lineage mismatch, scope widening, expiry widening, and depth overflow. `SQLiteAgentDelegationRegistry.register_child()` resolves and checks the full active ancestor chain before persisting a child. `resolve_active()` checks every ancestor for active status and validity window on every resolution. `revoke_subtree()` transactionally marks the selected grant and all descendants revoked, writes append-only hash-chained audit events, and queues linked budget revocation for recoverable cleanup.

**Regression evidence:** `ENGINEERING/CORE/IMPLEMENTATION/test_agent_delegation_registry.py` covers (a) revoking an intermediate Parent grant while preserving the root grant, (b) denial of both the revoked grant and its Grandchild, (c) revoking the root and denying the entire descendant chain, (d) rejecting child creation under revoked or expired ancestry, and (e) budget cleanup outbox recovery. `ENGINEERING/CORE/IMPLEMENTATION/test_agent_delegation_service_integration.py` covers signed grant registration, capability issuance/use, and denial after root revocation. CI run [#52815054496](https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/52815054496) passed on commit `7c4a4dc879ef709d172dedb0e4e12bbc08fae67c`.

**Residual risk / boundary:** This is durable grant-lineage enforcement at capability issue/use checkpoints; it is not a hard preemption guarantee for arbitrary in-process Agent code already executing between checkpoints. Cooperative cancellation can be ignored by hostile code. Tool side effects must still pass through the Runtime-owned gateway, and untrusted Agent execution requires a separately supervised process boundary for enforceable termination.

**Required follow-up:** Add end-to-end tests that bind actual registered Agent objects at each delegation depth, exercise child and grandchild tool calls through the protected BootManager/Tool Gateway, revoke an ancestor while work is in flight, and prove the next side-effect dispatch is denied. Test budget-outbox outage/recovery and process restart against the same durable registry before claiming cross-process revocation completeness.


### AR-08 — Runtime operation gateway does not require an explicit Agent/task binding

**Evidence:** `ENGINEERING/AGENTS/ORCHESTRATION/runtime_execution_gateway.py` exposes `RuntimeExecutionGateway.execute(operation_id, execution_id, context, principal, arguments, approval_reference)`. The gateway resolves a bootstrap-registered operation and forwards the operation to `SecureAgentExecutor`, but its public invocation contract does not require an authenticated Agent object/ID, task ID, orchestration ID, or signed delegation grant. The gateway does enforce its registered action/resource through the executor; this finding is specifically about proving which Agent and delegated task are invoking the operation.

**Risk:** A valid Runtime Principal and operation authorization may be insufficient to establish that a particular registered Agent is entitled to invoke that operation on behalf of a particular delegated task. Unless the supplied context is independently authenticated and bound to the Agent/task at a trusted boundary, the gateway contract leaves an identity-propagation gap between Agent delegation and side-effect dispatch.

**Required action:**

1. Introduce an immutable Runtime-issued invocation envelope containing the exact registered Agent identity, task ID, orchestration ID, Principal ID, Runtime session ID, and delegation-grant reference/digest.
2. Do not accept Agent identity or task scope as caller-authored context claims. Resolve or validate them against the trusted Agent Registry and active delegation registry.
3. Require the envelope on every operation dispatch and verify the active signed grant, task, Agent, action, resource, Runtime session, and current SAEL policy immediately before the side effect.
4. Add protected BootManager end-to-end tests for registered Parent, Child, and Grandchild Agents invoking scoped operations through the real RuntimeExecutionGateway.
5. Add adversarial tests for a different registered Agent, same-ID/different-object spoofing, task substitution, grant substitution, ancestor revocation between planning and dispatch, expired ancestry, and replayed execution IDs.
6. Keep the current gateway available only under its existing explicitly documented trust assumptions until the new contract is implemented; do not claim that operation-level budget/SAEL checks alone prove delegated Agent identity.

**Status (2027-01-01):** The core contract is now implemented in `AgentCapabilityService.issue_execution_envelope()` / `consume_execution_envelope()` and `RuntimeExecutionGateway.execute()`. The envelope is Runtime-issued, one-use, bound to the exact registered Agent object, task, orchestration, Principal, Runtime session, operation, canonical arguments, capability resource, and optional delegation grant digest. Live capability/SAEL and active delegation lineage are rechecked immediately before consumption. `test_runtime_execution_gateway.py` covers revoked authority after envelope issue, one-use/replay behavior, and control-plane invalidation; `test_agent_capability_service.py` covers concurrency, session revocation, and durable delegation revocation. Residual: the reviewed tests do not yet prove protected BootManager Parent/Child/Grandchild dispatch through real tool handlers under process isolation.


### AR-09 — Durable execution journal lacks Agent/task attribution

**Evidence:** `ENGINEERING/AGENTS/ORCHESTRATION/secure_agent_executor.py` persists `execution_id`, `orchestration_id`, `principal_id`, action, resource, request digest, status, result digest, and error code. It does not persist a separately authenticated Agent ID, task ID, or delegation-grant reference. The request fingerprint used by `RuntimeExecutionGateway` currently contains the operation ID and canonical arguments, but not a verified Agent/task envelope.

**Risk:** The durable journal can suppress duplicate execution IDs and record the authenticated Runtime Principal, but it cannot independently answer which delegated Agent and task caused a particular side effect. This weakens incident reconstruction, per-Agent accountability, and forensic verification of delegation revocation at dispatch time. It is an audit-attribution gap, not evidence that replay suppression itself is bypassed.

**Required action:**

1. Extend the Runtime-issued invocation envelope with immutable Agent ID, task ID, orchestration ID, Principal ID, Runtime session ID, and delegation-grant digest/reference.
2. Verify the envelope against the exact registered Agent object and active delegation lineage before execution.
3. Include the verified envelope fields in the canonical execution request digest so execution-ID reuse with a different Agent/task/grant is rejected as a fingerprint collision.
4. Persist the verified Agent/task/grant attribution in a backward-compatible journal migration, with explicit handling for pre-migration rows that have no attribution.
5. Add tests for Agent/task substitution, grant substitution, cross-session replay, legacy journal migration, and revocation between envelope issuance and dispatch.

**Status (2027-01-01):** The executor now validates invocation attribution before claiming execution and persists `agent_id`, `task_id`, `runtime_session_id`, `delegation_grant_id`, `delegation_token_digest`, `operation_id`, and `arguments_digest` in `secure_execution_journal`; the canonical request fingerprint includes the verified invocation. Existing tests cover replay, changed-argument collision, revocation, and no-replay after uncertain outcomes. Residual: confirm migration behavior against representative pre-attribution production journals and add a protected multi-depth integration test before claiming forensic completeness.

### AR-10 — Tool Access Gateway does not enforce Emergency Stop or resource budget

**Evidence:** `ENGINEERING/CORE/IMPLEMENTATION/tool_access_gateway.py` verifies a live scoped capability through `AgentCapabilityService.verify_for_use()` immediately before dispatch and resolves handlers only from the immutable Runtime-owned binding registry. However, `ToolAccessGateway.invoke()` has no `EmergencyStopController` or `AgentResourceBudget` dependency and does not call `assert_running()`, `consume_budget()`, or `execute_if_running()`. `RuntimeContext.bind_tool_access_gateway()` currently requires a healthy Kernel SecurityManager, bound capability service, and signed Runtime Session Registry, but does not require the Runtime Emergency Stop controller or budget ledger. By contrast, `RuntimeExecutionGateway` routes registered operations through `SecureAgentExecutor`, which checks STOP, SAEL, and budget before invoking the handler.

**Risk:** A tool registered through `ToolAccessGateway` can pass its capability/SAEL check while bypassing the Runtime execution path's emergency-stop and resource-budget controls. If this gateway is used for side-effecting tools, a stopped orchestration or exhausted resource budget is not independently enforced at this dispatch boundary. This is a source-level gap; it does not prove that every current tool binding is privileged or exploitable.

**Required action:** Unify side-effect dispatch behind a single Runtime-owned execution boundary, or make ToolAccessGateway require an exact Runtime-bound stop controller, orchestration identity, and budget reservation for each invocation. Ensure stop check, budget reservation, capability verification, audit claim, and handler dispatch have a defined ordering and fail-closed behavior. Add tests proving STOP and exhausted budget prevent the tool handler from running, plus revocation/stop races and duplicate execution protection. Do not treat a capability token alone as the complete execution safety envelope.

**Status (2027-01-02):** Runtime-level mitigation and the Agent-facing protected invocation path are implemented. `RuntimeContext.bind_tool_access_gateway()` fails closed on the legacy direct-dispatch gateway. `RuntimeExecutionGateway.invoke_for_agent()` maps an operation ID to the immutable bootstrap registry, issues a one-use envelope using the registered resource, and routes execution through `RuntimeExecutionGateway.execute()` / `SecureAgentExecutor`. New tests cover successful Agent tool invocation and Emergency Stop denial before the handler. Residual: `ToolAccessGateway` remains directly constructible by non-Runtime code; callers must use the Runtime-owned sealed gateway. Add stop-race coverage for this entry point and verify with CI before claiming release readiness. The new dedicated exhausted-budget regression test was added in commit `e470de9`.

## Positive controls observed

- Protected BootManager requires the complete trusted bootstrap set rather than silently constructing partial security state.
- Runtime-bound capability issuance checks live session state and current Kernel SAEL policy.
- Capability use rechecks signature/scope, live session, and current policy.
- Orchestrator denies execution if no authorizer exists or if the decision is not explicitly allowed.
- Protected Runtime verifies the exact registered Agent instance before delegation to BootManager.
- Task forks fail closed if mutable state cannot be safely deep-copied.

## Recommended implementation sequence

1. Tool/Action Gateway contract: make every external side effect pass through a narrow Runtime-owned gateway.
2. Agent identity propagation: bind authenticated Agent ID, task ID, orchestration ID, Principal ID, Runtime session, and correlation ID in a trusted immutable invocation context.
3. Per-tool capability enforcement: verify exact action/resource immediately before dispatch; never pass raw credentials or unrestricted backend handles to Agents.
4. Adversarial regression suite: hostile reasoning/planning/reflection/learning methods; cross-Agent and cross-resource attempts; revoked session during execution; policy change; gateway denial; replay.
5. Process isolation: define IPC protocol and supervised worker boundary for untrusted Agents and plugins.
6. Multi-Agent delegation: only after the gateway exists, implement task assignment, bounded delegation, result validation, cancellation propagation, and shared-memory mediation.

## Universal Intelligence design constraint

BRAHMA should scale intelligence through specialization and collaboration, not by giving every Agent ambient authority. The universal execution contract should be:

`Objective → Plan → Task Envelope → Scoped Capability → Tool Gateway → Verified Result → Reflection → Governed Learning`

Agents may propose plans and collaborate. Only Runtime-owned gateways may perform side effects. Memory and Knowledge remain Runtime-owned services exposed through policy-enforcing facades. Learning must store reviewed evidence, not silently promote arbitrary Agent output into trusted knowledge.

---

**Project BRAHMA — Indian AI Research Lab**  
*Architecture becomes software here.*