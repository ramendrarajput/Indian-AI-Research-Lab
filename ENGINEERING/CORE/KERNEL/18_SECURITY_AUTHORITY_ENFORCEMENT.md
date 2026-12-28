# PROJECT BRAHMA — SECURITY & AUTHORITY ENFORCEMENT LAYER

**Status:** Initial implementation (foundation; not production security certification)  
**Layer:** Core Kernel  
**Implementation:** `ENGINEERING/CORE/IMPLEMENTATION/security_manager.py`

## 1. Purpose

The Security & Authority Enforcement Layer (SAEL) is the Kernel's independent policy enforcement point between intelligent decision-making and protected execution.

Its constitutional rule is:

> **Intelligence may propose an action; only independently verified authority may permit execution.**

Agents, models, prompts, retrieved content and tool outputs cannot grant themselves permissions.

## 2. Architectural position

```text
User / Application
        |
        v
Agent / Workflow (reasoning and planning only)
        |
        v
Security & Authority Enforcement Layer
  | Identity context
  | Permission check
  | Policy decision
  | High-impact approval verification
  | Audit record
  | Emergency stop
        |
        v
Kernel execution boundary
        |
        +--> Memory
        +--> Services and Tools
        +--> Event Bus
        +--> Providers
        +--> Laboratories / Devices
```

The enforcement layer is a Kernel service, not an agent tool. Protected components must call it before side effects. Merely having a SecurityManager object in RuntimeContext does not automatically secure every execution path; each service, tool, memory adapter and event publisher must be integrated and tested.

## 3. Current implementation

The initial Python implementation provides:

- immutable `Principal`, `AuthorizationRequest`, `PolicyRule`, `AuthorizationDecision`, and `AuditRecord` data structures;
- explicit permission **and** policy matching;
- deny-by-default authorization;
- rejection of unauthenticated principals;
- mandatory approval-provider verification for the configured high-impact action set;
- emergency stop that blocks subsequent authorization requests;
- audit records for allow and deny decisions;
- fail-closed behavior when an injected audit sink fails;
- RuntimeBuilder construction and StartupSequence initialization.

A policy rule and principal permission must both match. A wildcard is supported in policy rules for trusted bootstrap configuration; avoid broad wildcards in production.

## 4. High-impact actions

The first implementation treats these action identifiers as high-impact:

- `finance.transfer`
- `data.export_sensitive`
- `data.delete`
- `security.permission_change`
- `system.execute_physical_action`
- `external.send_sensitive`

These require an injected `ApprovalProvider` to verify a reference against the exact principal, action and resource. A string reference by itself is not approval. No approval provider is configured by the default RuntimeBuilder, so these operations are denied.

## 5. Trust and identity boundary

`Principal.authenticated` is a trusted assertion from the authentication boundary, not proof of identity by itself. Never accept a Principal constructed from an untrusted model response, user prompt, web page or tool output. Production integration must inject a verified identity produced by a real authenticator (for example, a signed token or mutually authenticated service identity).

The initial module does not implement password authentication, OAuth/JWT verification, cryptographic identity, role/attribute policy language, secret vault, persistent tamper-evident audit storage, approval UI, distributed revocation or sandboxing.

## 6. Runtime lifecycle

1. RuntimeBuilder constructs SecurityManager with no grants by default.
2. StartupSequence initializes it before Event Bus, Memory and Kernel activation.
3. A missing manager blocks startup.
4. Protected operations request authorization immediately before side effects.
5. On an emergency, an authorized operator invokes the stop control through a trusted administrative boundary.
6. Re-enabling after emergency stop requires a controlled restart/re-bootstrap procedure; agents cannot clear it.

## 7. Integration contract

Before a protected action:

```python
decision = context.security_manager.require(
    AuthorizationRequest(
        principal=trusted_principal,
        action="memory.read",
        resource="memory:public",
    )
)
# Perform the protected side effect only after require() succeeds.
```

Never authorize once and reuse the decision for unrelated actions, resources or long-lived sessions. Check immediately before the operation and bind the request to the exact resource.

## 8. Audit

The in-memory audit list is useful for tests and development only. Production must inject a durable audit sink with access controls, retention policy, integrity protection, clock strategy and monitoring. Audit records must not contain secrets or raw sensitive payloads.

If a configured audit sink fails, an allow decision is converted to denial. Denial records are retained locally; production deployments must alert if durable audit delivery fails.

## 9. Testing

Run the focused tests from the implementation directory/package context:

```bash
python -m unittest test_security_manager.py -v
```

The test suite covers explicit allow, missing policy denial, unauthenticated denial, high-impact approval denial, emergency stop, exception on denied require, and audit record creation.

These tests are source-level unit tests. They do not establish full Runtime integration or production security.

## 10. Required next phases

1. Implement and inject a real authentication provider; make trusted principal creation inaccessible to agents.
2. Define typed resource identifiers, policy versioning, policy administration and safe policy reload.
3. Add a human approval service with signed, expiring, single-use, action/resource-bound approvals.
4. Add durable tamper-evident audit storage and alerting.
5. Add secret management backed by OS vault / managed secret store.
6. Integrate enforcement into Tool, Service, Memory, Event Bus, Provider, Plugin and device execution boundaries.
7. Add capability revocation, session expiry, rate limits, sandboxing and resource quotas.
8. Add integration, abuse-case, concurrency, failure-injection and penetration tests.
9. Conduct independent security review before enabling high-impact autonomous actions.

## 11. Security status

**Implemented in this commit:** authorization foundation, explicit policy/permission checks, fail-closed high-impact approval gate, emergency stop, in-memory audit, startup construction and unit tests.

**Not yet implemented:** production authentication, durable audit, cryptographic approvals, secrets vault, complete enforcement across every runtime subsystem, sandboxing and external security assessment.

Do not describe the Runtime as fully secured until these gaps are closed and verified.


## 12. Memory access integration (current implementation)

`RuntimeContext.bind_memory_access()` can bind a narrow `MemoryAccessFacade` to an authenticated `Principal`. The read and write authorizer closures construct `AuthorizationRequest` objects for the exact Memory action and resource and delegate to the Runtime Kernel `SecurityManager`. The facade uses separate SQLite-backed read and mutation audit sinks and is registered in RuntimeContext for controlled distribution.

This is an explicit bootstrap method, not automatic default Runtime wiring. `RuntimeBuilder` still starts with no configured policy grants and no Memory facade. The authentication boundary must produce the Principal, bootstrap must supply policy rules and permissions, initialize the SecurityManager, then bind and distribute only the facade.

The facade exposes `retrieve`, `store_verified`, `update`, `delete` and aggregate `summary`. Read access is individually authorized and durably audited. Update and delete use separate `memory.update` / `memory.delete` decisions and a SQLite mutation audit journal. Classification changes are rejected by the update API. Mutation intent is recorded before storage changes; a final outcome record follows the change. A failure to write the initial audit event blocks the mutation. The update/delete integration and full workflow passed in CI run #287. It does not expose public raw MemoryEngine or storage properties. This is an application-level capability boundary, not a Python sandbox: trusted code in the same process can still access raw objects if it is given them.

Focused tests: `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access` and `ENGINEERING.MEMORY.test_memory_access_facade`. System-wide enforcement remains incomplete until every Runtime consumer is migrated and direct raw APIs are kept inside trusted infrastructure.


## 13. Authenticated durable Authority Revocation (2026-12-06)

The implementation now includes
`ENGINEERING/CORE/IMPLEMENTATION/authority_revocation.py`.

- `AuthorityRevocationSnapshot` signs the canonical exact tuple
  `(principal_id, action, resource)`, issuer, version and validity window.
- Runtime verifies Ed25519 signatures with a deployment-injected public-key
  verifier. The signing private key belongs to the trusted control plane and
  must never be placed in an agent or Runtime configuration.
- `AuthorityRevocationStore` persists the monotonic high-water mark and
  revoked tuples in SQLite. It rejects invalid signatures, untrusted issuers,
  expired/future snapshots, rollback and same-version equivocation.
- Accepted revocations are merged monotonically. A later snapshot cannot
  silently restore a previously revoked tuple.
- `SecurityManager` can receive the store through the optional
  `authority_revocation_store` constructor argument and checks it on every
  authorization decision. Store read failures deny authorization.

Processes configured with the same SQLite database can observe accepted
revocations through SQLite's transactional locking and durable storage
semantics. This is a shared-host/local-filesystem coordination mechanism, not
distributed consensus; do not assume equivalent guarantees on arbitrary
network filesystems.

## 14. Cooperative execution cancellation checkpoints

The orchestration context supports a trusted cancellation-check callback.
The single-agent Orchestrator revalidates SAEL authority immediately before
and after its execution stage. The multi-agent coordinator installs the same
check on each task context before calling `agent.run()`, and checks again
after the call returns.

A cooperative Agent can call:

```python
task_context.raise_if_cancelled()
```

at safe points inside a long-running task. A revoked authority or failed
checkpoint cancels the shared token and raises `InterruptedError`. Task
contexts created by `fork_for_task()` retain the shared cancellation token
and trusted checkpoint callback.

This mechanism does **not** forcibly terminate arbitrary Python code or
interrupt a blocking native call. Agents that do not call cooperative
checkpoints can only be stopped at the orchestrator's before/after checks.
External side effects already committed cannot be rolled back by cancellation.

Focused verification:

```bash
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_authority_revocation
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_runtime_sael_e2e
```

The multiprocessing test verifies that a separately spawned process reads
the same revocation from the shared SQLite checkpoint. The cooperative
execution test verifies that a task stops at a checkpoint after its authority
is revoked during execution.

These changes strengthen the SAEL integration but do not constitute a
production security certification. Production rollout still requires
controlled key provisioning/rotation, deployment-specific SQLite durability
validation, monitoring, and independent security review.


## 15. Revocation-aware retry suppression and task outcomes (2026-12-06)

The multi-agent coordinator now performs an authority checkpoint after every
failed Agent attempt, before it considers retrying or entering retry backoff.
If SAEL no longer authorizes the exact task resource, the retry is suppressed
immediately, even when the failed attempt was configured as idempotent.

`AgentExecutionResult` distinguishes cancellation from ordinary
failure through its explicit `cancelled` flag. Coordinator task-state
persistence maps that outcome to `CANCELLED`, while ordinary execution
errors remain `FAILED` and dependency-blocked work remains `SKIPPED`.
Pending tasks stopped by an orchestration cancellation are also recorded as
cancelled. This avoids reporting an authority revocation as a normal retryable
failure.

Focused regression coverage:
```bash
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```

The new regression test revokes the exact SAEL authority during a failing
Agent attempt and asserts that the Agent is invoked once, no retry occurs,
and the durable task state is `CANCELLED`. Existing bounded-retry and
idempotency tests remain in the same test module.

This remains cooperative enforcement: it prevents subsequent retries and
recognizes revocation at safe checkpoints, but it cannot undo external side
effects already performed by an Agent.


## 16. Durable task identity and atomic execution claims (2026-12-06)

The SQLite task journal now supports atomic schedule registration and
single-winner execution claims:

- `create_pending_batch()` registers a complete schedule in one
  `BEGIN IMMEDIATE` transaction. If any task ID already exists, the entire
  batch is rolled back and the existing task is not modified.
- `claim_pending()` transitions only a fresh `PENDING` task with zero
  attempts to `RUNNING` and records the claim in the append-only task
  timeline in the same SQLite transaction.
- The coordinator registers all task identities before starting execution
  and rejects any reused task ID. A stale or competing claim is denied
  without overwriting the pre-existing task state.
- Retries occur inside the already claimed task execution and do not attempt
  to claim the original task identity a second time.

This provides a local SQLite single-claim gate for one task identity. It is
not a general exactly-once guarantee for external side effects: a process
may crash after a side effect but before durable success is recorded. Such
interrupted work remains `RECONCILIATION_REQUIRED` and must be resolved
using trusted external evidence and a fresh SAEL decision before any
operator-approved recovery action. The idempotency key is a correlation
identifier; it does not itself make an external API idempotent.

Focused tests:
```bash
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_task_state_store
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```


## 17. Evidence-based Runtime task recovery (2026-12-06)

Runtime restart recovery is quarantine-first and never replays an interrupted
Agent automatically.

- `mark_interrupted_running()` uses a SQLite `BEGIN IMMEDIATE` transaction
  to move every `RUNNING` task to `RECONCILIATION_REQUIRED` and append a
  `TASK_QUARANTINED` event. Repeated recovery scans do not duplicate the
  quarantine event or reclassify an already quarantined task.
- `reconcile_interrupted_task()` is a separate privileged coordinator
  operation. It requires a trusted external-evidence verifier, an independent
  operator-approval verifier, and a fresh SAEL authorizer. All three are
  mandatory; missing, false, or throwing verifiers fail closed.
- Recovery authorization is requested for the exact task resource with
  action `task.reconcile`. The prior `agent.execute` decision is not reused.
- The SQLite store uses an atomic compare-and-swap transition from
  `RECONCILIATION_REQUIRED` to a terminal `SUCCEEDED` or `FAILED` state.
  Concurrent or repeated reconciliation attempts cannot finalize the same
  task twice. Evidence and approval references are retained in the task
  timeline and state record.
- Recovery does not execute the Agent, reset attempts, or return the task to
  `PENDING`/ `RUNNING`. A task may be marked `FAILED` only when trusted
  evidence establishes that outcome; uncertainty remains quarantined.

The verifier callbacks are trusted infrastructure dependencies and must be
injected only by Runtime bootstrap, never by an Agent, model output, prompt,
or task payload. The current implementation stores evidence/approval
references and verifier decisions, not the underlying external documents.
Production deployments must bind references to immutable records in their
evidence and approval systems, retain operator identity, and monitor denied
reconciliation attempts.

Focused tests:
```bash
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_task_state_store
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```

The tests cover restart quarantine, duplicate recovery scans, terminal-only
state changes, durable audit references, missing verifier denial, invalid
evidence denial, fresh SAEL action/resource checks, and no Agent replay.

## 18. Monotonic task lifecycle and immutable identity (2026-12-06)

The durable task journal now enforces an explicit state-transition policy inside a SQLite BEGIN IMMEDIATE transaction. Terminal states (SUCCEEDED, FAILED, CANCELLED, and SKIPPED) cannot be reopened through the generic record() API. A RECONCILIATION_REQUIRED task cannot be reset to an executable state; it must use the dedicated evidence/approval/SAEL reconciliation path.

Once an idempotency key is assigned to a task ID, generic state updates cannot replace it. This prevents accidental rebinding of an existing task identity to a different external-side-effect key. Existing records retain their assigned key when callers omit the key on a later state update.

This is a local durable-journal invariant, not a distributed exactly-once guarantee. External systems must still honor idempotency keys, and deployments must use a shared, reliable SQLite storage location with appropriate backup and concurrency practices.

Focused tests:
```bash
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_task_state_store
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```

Regression coverage includes terminal-state replay rejection, immutable idempotency-key binding, and quarantine reopening rejection.

## 19. Task claim identity and monotonic attempts (2026-12-06)

The single-claim path now validates the registered idempotency key inside the same SQLite write transaction used to claim a PENDING task. A caller cannot claim a task using a different key from the one already registered. Task attempt counters are also monotonic: generic state updates cannot decrease the persisted attempt count.

These checks close two mutation-path gaps beyond the generic state transition policy. They remain local journal guarantees; they do not make external side effects exactly-once and do not replace idempotency enforcement by downstream services.

Regression tests cover claim-key mismatch rejection and attempt-counter rollback rejection.


## 20. Runtime session and Principal binding for task claims (2026-12-06)

`RuntimeMetadata.session_id` is now initialized with a fresh UUID for each newly
constructed Runtime metadata object. This value is an instance identifier only;
it is not a credential, signature, attestation, or proof of Runtime authenticity.

The durable SQLite task journal now stores two ownership attributes on each
newly registered task:

- `orchestration_session_id`: the Runtime session identifier associated with
  the schedule (or the direct orchestration context session when no Runtime
  binding is configured);
- `principal_id`: the authenticated Principal selected by trusted Runtime
  bootstrap, when the coordinator is created through `from_runtime_context`.

`claim_pending()` compares both values against the registered ownership in the
same transaction that claims a fresh task. A different session or Principal
cannot claim the pending task. Generic state transitions do not modify these
ownership columns. Existing SQLite databases are migrated in place by adding
the columns; legacy rows remain unowned and cannot be claimed by a new owned
Runtime session.

The coordinator's Runtime factory now requires an authenticated `Principal`
and a non-empty Runtime session identifier. Direct, non-Runtime coordinator
tests remain compatible and bind their task claims to the
`OrchestrationContext.session_id` with no Principal owner.

This is an ownership-consistency control, not cryptographic session
authentication. The UUID is locally generated and the current implementation
does not sign Runtime sessions, attest process identity, enforce expiry, or
authenticate a distributed Runtime. Production deployments still need a
trusted session issuer/attestation mechanism, session revocation/expiry, and
a clear policy for quarantining tasks from previous sessions.

Focused tests:
```bash
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_task_state_store
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```

## 21. Signed Runtime session leases, expiry and revocation (2026-12-06)

A new `ENGINEERING/CORE/IMPLEMENTATION/runtime_session_registry.py` module
implements a signed lease admission and local lifecycle registry. A lease
binds a trusted issuer, session ID, Principal ID, issue time and expiry time.
The Runtime verifies the canonical lease payload with an injected public-key
signature verifier; the signing private key must remain in a separate trusted
control plane.

The registry enforces issuer and signature validation, current validity
window, maximum lease lifetime, unique session registration, exact
session/Principal matching, durable expiry state and irreversible explicit
revocation state. Unknown, expired, revoked or Principal-mismatched sessions
fail closed. SQLite transactions serialize lifecycle mutations for processes
sharing the same trusted local database.

Focused regression tests are in
`ENGINEERING/CORE/IMPLEMENTATION/test_runtime_session_registry.py` and cover
forged signatures, issuer mismatch, expired and overlong leases, Principal
binding, durable expiry/revocation and duplicate registration.

**Integration boundary:** this is a registry primitive, not yet a universal
Runtime execution gate. `RuntimeMetadata.session_id` remains an identifier;
`OrchestrationCoordinator.from_runtime_context()` currently binds task journal
ownership to the Runtime session and authenticated Principal, but it does not
yet require this signed lease registry on every task claim/checkpoint. Lease
renewal, signing-key rotation, remote control-plane outage policy, audit/event
integration, and enforcement across all Runtime subsystems remain open work.
The local SQLite database is not distributed consensus. Production must not
claim complete session authentication until those integration paths and
failure modes are implemented and tested.

Run focused tests:
```bash
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_session_registry
python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator
```

## 22. Runtime Session Registry enforcement at Orchestration boundaries (2026-12-06)

`RuntimeContext` now exposes an optional `session_registry` dependency intended
for trusted Runtime bootstrap. `OrchestrationCoordinator.from_runtime_context()`
requires a registry implementing `assert_active(session_id, principal_id)` and
checks the current Runtime session and authenticated Principal before returning
a coordinator. The coordinator re-checks the same lease at each SAEL execution
authorization checkpoint, including cooperative pre/post Agent checkpoints.
Unknown, expired, revoked, or Principal-mismatched leases therefore deny the
next execution checkpoint before further Agent work can proceed.

The coordinator tests use a revocable registry test double to prove that a
lease revoked after bootstrap is denied at execution time, and that Runtime
bootstrap without a registry fails closed. The signed lease primitive remains
separately tested in
`ENGINEERING/CORE/IMPLEMENTATION/test_runtime_session_registry.py`.

This enforcement applies to the `OrchestrationCoordinator` factory path only.
Other Runtime execution surfaces must be audited and wired to the same trusted
registry before claiming universal Runtime session enforcement. The registry
still relies on a locally durable SQLite revocation store; distributed
revocation propagation, remote lease refresh, and trust-root rotation remain
separate production requirements.

## 23. Preserve session lease checks at cooperative checkpoints (2026-12-06)

The Orchestration task cancellation callback now calls the common
`_authorize_execution()` gate instead of invoking SAEL directly. This ensures
each cooperative pre/post Agent checkpoint revalidates both the signed Runtime
session lease and the current SAEL decision. A session revoked while an Agent
is running is therefore denied when that Agent reaches its next cooperative
checkpoint; the result is not reported as successful.

A regression test now revokes the test lease from inside an Agent and verifies
that the next checkpoint prevents successful completion. This is cooperative
cancellation: it cannot forcibly stop an Agent that never yields to a
checkpoint, and it cannot roll back external side effects already performed.
The post-run checkpoint prevents a success result from being recorded after
revocation, but it is not a substitute for tool-level authorization and
idempotent/compensating side-effect design.

## 18. Direct Agent execution boundary audit (2026-12-07)

A source audit of the Agent package found that the coordinator's authenticated
execution gate must not be treated as a universal Agent execution boundary.

Observed paths:

- `ENGINEERING/AGENTS/CORE/universal_agent.py` implements
  `UniversalAgent.run()` as a direct cognitive pipeline:
  observe → understand → plan → execute → reflect → learn. Its
  `execute()` delegates to the configured `AgentExecutor`; this class
  does not itself require a Runtime Session Registry or a Kernel SAEL
  authorization decision.
- `ENGINEERING/AGENTS/CORE/agent_executor.py` defines a generic abstract
  `execute(plan, context=...)` interface. The interface alone does not
  enforce session identity, authorization, or a pre-side-effect checkpoint.
- `ENGINEERING/AGENTS/universal_agent.py` is a separate public façade
  that delegates to the Orchestrator. Its security depends on the concrete
  Orchestrator wiring and must be audited independently from the CORE
  UniversalAgent implementation.
- `ENGINEERING/AGENTS/ORCHESTRATION/orchestration_coordinator.py`
  has an explicit Runtime-context binding path with authenticated Principal,
  Session Registry validation and a SAEL authorizer. That protection applies
  to executions routed through that configured coordinator, not automatically
  to direct calls to other Agent/Executor interfaces.

Required enforcement work:

1. Define one Runtime-owned execution capability/context contract that
   carries a trusted Principal, active session identity, exact action/resource
   scope, and a callable authorization checkpoint. Agents must not construct
   or replace this trusted context.
2. Enforce the contract at the last trusted boundary before each Executor
   side effect, not only in an Agent's public `run()` method. A wrapper or
   Runtime-owned executor adapter should fail closed when the capability or
   checkpoint is missing.
3. Revalidate session activity and SAEL authority immediately before each
   protected step; long-running executors must use cooperative checkpoints.
4. Add tests for direct `UniversalAgent.run()`, direct
   `AgentExecutor.execute()`, missing/mismatched Principal or session,
   revocation between plan and execute, and revocation between executor
   steps. Verify that no protected side effect occurs after denial.
5. Audit the public façade's Orchestrator construction and every provider
   executor implementation before claiming package-wide coverage.

Current status: this is a documented integration gap, not a completed fix.
The abstract Executor interface is extensible and provider-specific; changing
it globally without inventorying implementations could break existing agents
or create a false sense of security. Until the Runtime-owned enforcement
adapter and bypass tests exist, direct Agent/Executor entry points must be
treated as trusted-code-only interfaces and must not receive untrusted
callers or raw protected capabilities.

This audit does not establish a sandbox or forcibly interrupt non-cooperative
code. External side effects already committed remain outside local rollback
guarantees.


## 52. Read-only Emergency Stop status snapshot

`EmergencyStopController.status_snapshot()` exposes a read-only status
view for Runtime monitoring. It reports registered orchestration identities,
process-local stop state, cancellation state, and durable global/per-orchestration
stop state when a durable stop store is configured.

The method queries the durable store rather than treating the in-memory event
history as authoritative. If any durable read fails, it raises
`EmergencyStopError`; monitoring integrations must report the stop state as
`UNKNOWN` and must not infer `HEALTHY`. The method does not resume,
cancel, revoke, authorize, or otherwise mutate execution state.

This snapshot is point-in-time evidence only. A later execution decision must
still pass the normal `assert_running(orchestration_id=...)` checkpoint,
which revalidates stop state and authority lineage immediately before use.


## 53. Read-only Runtime Authority Monitor

`ENGINEERING/CORE/IMPLEMENTATION/authority_monitor.py` aggregates existing
Runtime-bound security dependencies into a point-in-time, read-only snapshot.
It reports the SecurityManager health, Emergency Stop state, capability
service/session binding, delegation audit verification, budget-ledger audit
integrity, and exact execution-gateway dependency binding.

The monitor does not issue capabilities, authorize actions, change budgets,
revoke grants, stop or resume orchestrations, or invoke execution operations.
Missing interfaces are reported as `UNKNOWN`; failed integrity checks or
verified dependency mismatches are reported as `UNHEALTHY`. Emergency
stop remains an explicit `EMERGENCY_STOPPED` state. A snapshot is
observational evidence only; every protected action must still pass the
normal live SAEL and execution checkpoints.

The capability service's `health_snapshot()` checks its active session,
expected Runtime session and Principal identity, SecurityManager health, and
delegation audit chain when configured. It does not expose capability signing
material or tokens.


### Authority Monitor exact dependency identity checks

The Runtime Authority Monitor must verify object identity, not merely the
presence of similarly named services. The Agent Capability Service exposes
`is_bound_to_security_manager()` so the monitor can compare the exact
SecurityManager instance injected into RuntimeContext. The Emergency Stop
Controller's `is_bound_to_budget_ledger()` similarly verifies the exact
budget ledger used for stop-time budget enforcement.

Missing identity-check interfaces or mismatches must never be reported as
`HEALTHY`. A valid audit chain does not prove that a controller enforces
the same ledger, and a live capability session does not prove that it uses the
same Kernel SecurityManager instance. These are separate trust bindings and
are surfaced independently in the monitor snapshot.


## 54. Per-Agent authority and budget observability

The read-only Runtime Authority Monitor now exposes per-orchestration Agent
authority evidence through `AgentCapabilityService.delegation_bindings_snapshot()`.
The method obtains durable orchestration bindings only after registry audit
verification and re-resolves each grant through `resolve_active()`, which
checks grant status, expiry, and the complete ancestor chain. The snapshot
contains identifiers needed to correlate Runtime orchestration, Agent, grant,
and budget, plus bounded metadata such as task, expiry, depth, action/resource
counts, and delegation ability. It does not expose signed grant tokens or
capability secrets. Failed grant resolution is labelled
`INACTIVE_OR_UNVERIFIABLE`, never active.

For each bound budget grant, the monitor calls the existing ledger
`snapshot()` interface. It reports limit, used, reserved, and calculated
remaining amounts. Remaining is calculated as limit minus used minus reserved.
A failed ledger verification is reported as `INACTIVE_OR_UNVERIFIABLE`.
An orchestration with no budget grant is explicitly labelled
`NOT_CONFIGURED`; deployments that require every Agent to have a budget
must enforce that invariant at orchestration registration, not infer it from
monitoring.

The per-Agent view is observational only. It does not renew grants, extend
expiry, allocate budget, or modify revocation state. All execution paths must
continue to revalidate authority at the live SAEL and execution boundary.


## 55. Authority Monitor emergency-stop precedence

A confirmed emergency stop is the top-level operational status even when
another component is UNKNOWN or UNHEALTHY. The component-level evidence is
retained unchanged in the snapshot, so the operator can see both the active
stop and any additional diagnostic uncertainty. This prevents an unavailable
telemetry dependency from obscuring the most important immediate fact:
execution is stopped. The monitor remains read-only and never resumes work.


## 56. Budget status is subordinate to delegation authority

The Authority Monitor must not report an Agent budget as operationally ACTIVE
unless that Agent's delegation grant is independently verified ACTIVE. A
revoked, expired, missing, or otherwise unverifiable delegation marks the
corresponding budget observation INACTIVE_OR_UNVERIFIABLE without treating
remaining budget capacity as usable authority. Budget accounting evidence may
still be retained in the ledger, but it cannot override delegation revocation.
