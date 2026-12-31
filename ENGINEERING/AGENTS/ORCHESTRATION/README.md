# ORCHESTRATION

> *"Intelligence does not emerge from isolated agents.  
It emerges from the harmony of specialized systems working together."*

**Project BRAHMA**

---

# PURPOSE

This directory contains the orchestration layer of Project BRAHMA.

Its responsibility is to coordinate multiple cognitive agents into a unified intelligent system.

Individual agents possess capabilities.

The orchestrator creates intelligence from those capabilities.

---

# THE FUNDAMENTAL PHILOSOPHY

A single agent can reason.

A single agent can plan.

A single agent can execute.

But no single agent can fully represent universal intelligence.

Universal intelligence emerges from the interaction of specialized cognitive systems.

Project BRAHMA therefore treats orchestration as a first-class architectural component rather than a utility layer.

---

# WHY ORCHESTRATION EXISTS

Different agents possess different strengths.

Examples include:

- Mathematical reasoning
- Scientific reasoning
- Code generation
- Long-context understanding
- Vision
- Audio
- Robotics
- Symbolic reasoning
- Memory retrieval

No individual implementation should attempt to excel at everything.

Instead,

Project BRAHMA coordinates specialized agents according to the problem being solved.

---

# POSITION IN THE ARCHITECTURE

```
Universal Intelligence

        ↓

Universal Agent Architecture

        ↓

Specialized Agents

        ↓

ORCHESTRATION

        ↓

Unified Cognitive Behaviour
```

Orchestration exists above individual implementations.

It does not belong to Gemini.

It does not belong to OpenAI.

It belongs to Project BRAHMA.

---

# RESPONSIBILITIES

The orchestration layer is responsible for:

- Selecting appropriate agents
- Routing cognitive tasks
- Coordinating multiple agents
- Managing execution order
- Synchronizing results
- Handling failures
- Maintaining execution state
- Monitoring workflows
- Producing unified outputs

It never performs reasoning itself.

Reasoning belongs to agents.

---

# WHAT ORCHESTRATION DOES NOT DO

The orchestration layer does not:

- Replace cognitive agents
- Implement reasoning
- Store long-term knowledge
- Define intelligence
- Perform provider-specific operations

Those responsibilities remain inside their dedicated modules.

---

# COGNITIVE VIEW

```
Observation

↓

Reasoning Agent

↓

Planning Agent

↓

Execution Agent

↓

Reflection Agent

↓

Learning Agent

↓

Unified Intelligence
```

The orchestrator governs the flow between these stages.

---

# MULTI-AGENT PHILOSOPHY

Project BRAHMA views intelligence as a distributed phenomenon.

Individual agents behave similarly to specialized regions of the human brain.

Examples:

Vision

↓

Language

↓

Memory

↓

Motor Planning

↓

Decision Making

Each subsystem remains specialized.

The orchestrator produces coherent behaviour.

---

# ORCHESTRATION PRINCIPLES

Every orchestration decision should satisfy the following principles:

- Right agent for the right task
- Minimal coupling
- Maximum modularity
- Independent evolution
- Reproducible execution
- Observable workflows
- Recoverable failures
- Deterministic coordination

---

# FUTURE EXPANSION

Future orchestration may coordinate:

- Multiple LLM providers
- Symbolic reasoning engines
- Mathematical solvers
- Robotics controllers
- Quantum computation modules
- Scientific simulation systems
- Human collaborators
- Autonomous research laboratories

The architecture should remain unchanged regardless of future participants.

---

# KNOWLEDGE FLOW

```
Problem

↓

Agent Selection

↓

Task Routing

↓

Execution Coordination

↓

Result Integration

↓

Reflection

↓

Learning

↓

Knowledge Evolution
```

The orchestrator manages flow.

Agents generate cognition.

---

# LONG-TERM OBJECTIVE

The orchestration layer is intended to become the cognitive operating system of Project BRAHMA.

As new laboratories, agents, and intelligence models are introduced,

they should participate in the ecosystem without requiring architectural redesign.

---

# PROJECT BRAHMA PRINCIPLE

Individual agents possess abilities.

Orchestration produces intelligence.

Intelligence produces knowledge.

Knowledge drives evolution.

---

# FINAL STATEMENT

Project BRAHMA does not pursue the construction of a single universal agent.

It pursues the construction of a universal cognitive ecosystem.

The orchestration layer is the mechanism through which independent cognitive systems become a coherent intelligence.

It transforms specialization into cooperation,

and cooperation into intelligence.

---

*"The future of intelligence is not a larger model.  
It is a better architecture for cooperation."*

**Project BRAHMA**

---

# SECURITY-GATED MEMORY INTEGRATION

The orchestration package includes two explicit Memory trust boundaries:

- `VerifiedMemoryGateway` accepts only verified execution records with task/agent identity, authorization reference, provenance, valid classification, and a positive injected `memory.write` decision.
- `AuthorizedMemoryGateway` filters retrieved records by classification and a per-record `memory.read` decision. An allowed record is returned only after its audit event is successfully written.

The gateways are adapters, not substitutes for Runtime bootstrap. The principal identity and SAEL authorizer must be supplied by trusted Runtime wiring; agent-generated content must never choose its own principal.

Read details, schemas, persistence/migration behavior, and known limitations in [Memory Security, Classification & Deduplication](../../MEMORY/README.md).

## Task execution and authorization boundary

The orchestration execution gate authorizes an agent execution before it begins. Memory read/write authorization is a separate resource-level policy check. Passing one gate does not imply permission to access every Memory record or write arbitrary knowledge.

## Known limitation

Direct access to LongTermMemory and SQLite storage APIs is not yet universally routed through these gateways. Do not expose raw storage handles to untrusted agents. The next milestone is a Runtime-owned policy-aware Memory facade that mediates public reads/writes and emits durable audit events.

## Verification

Memory security tests:

- `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_verified_memory_gateway`
- `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_authorized_memory_gateway`
- `python -m unittest -v ENGINEERING.MEMORY.test_memory_classification`
- `python -m unittest -v ENGINEERING.MEMORY.test_memory_deduplication`

The authoritative current CI result is the workflow run attached to the commit being reviewed. Historical failures must not be represented as passing verification.


## Memory mutation capability boundary

`MemoryAccessFacade` now exposes `update(record)` and `delete(uid)` in addition to authorized retrieval and verified writes. Update and delete require distinct Kernel SAEL actions (`memory.update` and `memory.delete`), are scoped to the record's current classification and UID, and write durable mutation audit events. The update operation rejects classification changes. Authorized reads return defensive copies so an Agent cannot mutate a Memory-owned object in place after a read.

Runtime bootstrap registers `SQLiteMemoryMutationAuditStore` alongside the read audit store. Mutation events follow a `pending` → `success` / `failed` lifecycle. If a final event cannot be written after storage has changed, the pending event remains for reconciliation; this is not an atomic cross-database transaction.

Focused tests: `ENGINEERING.MEMORY.test_memory_access_facade` and `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access`. The full workflow must pass before this increment is marked CI-verified.

## Retry-time Runtime Session revocation

The coordinator revalidates its Runtime Session Registry and SAEL authorizer
through the task context's cancellation checkpoint after an agent attempt
fails and before retry/backoff proceeds. A regression test now simulates a
provider failure that revokes the active session during the first attempt.
With an idempotent task configured for three attempts, the expected behavior
is that only the first attempt reaches the agent; the post-failure checkpoint
observes revocation, marks the task cancelled/denied, and suppresses retries.

This test establishes retry suppression at the coordinator's cooperative
checkpoint. It does not forcibly stop a non-cooperative agent or roll back
external side effects already performed during the failed attempt.

### Durable cancellation after Runtime Session revocation

A Runtime-bound regression test now covers the complete retry-denial lifecycle
with the SQLite Task State Store. The first attempt revokes its own Runtime
Session and raises a transient failure. The coordinator's post-failure
cooperative authority checkpoint must prevent attempts two and three, return
a cancelled result, persist the task as `CANCELLED`, and emit exactly one
`STATE_CANCELLED` event. This verifies both execution suppression and the
durable lifecycle outcome; it does not claim interruption of non-cooperative
code or rollback of external effects from attempt one.
### Crash recovery with prior Runtime Session identity

A restart regression test now creates and claims a task bound to an explicit
Runtime session ID and Principal ID, simulates revocation of that old session,
then reopens the SQLite journal as a new Runtime instance. The interrupted
RUNNING task must be quarantined as `RECONCILIATION_REQUIRED`; its original
session and Principal bindings remain visible for audit, but even a claim
using those same old identifiers must fail. A second recovery pass must not
create duplicate quarantine events.

This test verifies durable task-store behavior and preservation of identity
metadata. The store does not independently consult the live Session Registry;
Runtime startup and every recovery/reconciliation action must still validate
the current session and fresh authorization through trusted Runtime wiring.


### Recovery requires a fresh Runtime session

Task reconciliation is a privileged Runtime operation. A coordinator must
revalidate its currently authenticated Runtime session and Principal through
the live Session Registry before accepting external outcome evidence, operator
approval, or a fresh SAEL decision. The interrupted task's historical session
and Principal bindings are retained for audit only; they are not credentials
for recovery. Missing or inactive current-session context fails closed and the
uncertain task remains in `RECONCILIATION_REQUIRED`.


### Recovery session revalidation boundary

The coordinator checks the currently authenticated Runtime session before
trusted recovery verification and checks it again immediately before asking
the durable Task State Store to reconcile the uncertain task. If the second
check fails, reconciliation is denied and the task remains
`RECONCILIATION_REQUIRED`. This narrows the revocation window but does not
make Session Registry state and the SQLite task transition one atomic
transaction: a revocation can still race after the final check. A strict
cross-store guarantee requires a shared transaction boundary or a monotonic
revocation fencing token enforced by the durable commit path.


### Recovery commit uses a verified task snapshot

The coordinator passes the attempt count and idempotency key from the task
snapshot used during evidence, approval, and SAEL verification. The SQLite
reconciliation update compares both values together with the
`RECONCILIATION_REQUIRED` state inside its write transaction. If the task
snapshot changed, the compare-and-set affects no row and no terminal audit
event is written. This prevents stale recovery evidence from finalizing a
newer task attempt or a task with a different idempotency identity.

This compare-and-set does not make the Session Registry and Task State Store
one atomic system. A strict revocation fence still requires a shared
transactional authority or a fencing token checked by the durable commit path.

### Monotonic Principal Revocation Epoch — design gate

The current recovery path has two independent SQLite transaction boundaries:
the Runtime Session Registry and the durable Task State Store. A final
`assert_active()` immediately before reconciliation narrows the race window,
but it cannot prevent a Principal revocation from committing between that
check and the task-store commit.

A Principal-scoped monotonic revocation epoch is the intended fencing token,
but adding an epoch read to the coordinator alone would **not** close this
race. The durable task transition must compare the expected epoch against the
authoritative current epoch inside the same database transaction that writes
`TASK_RECONCILED`.

The implementation must therefore satisfy these requirements before this
milestone is considered complete:

1. **Versioned signed lease contract.** The signed Runtime lease must carry the
   Principal authority epoch at issuance. The epoch must be covered by the
   canonical signed payload; it must not be inferred from caller input or
   silently assigned to an old signed lease at registration time.
2. **Principal epoch ledger.** Maintain a durable, non-negative integer epoch
   per Principal. A Principal-wide authority revocation increments it
   monotonically and records its audit event in the same transaction.
   Session-only revocation remains a separate operation and must not
   accidentally invalidate every session for that Principal.
3. **Admission and liveness.** Registration and every active-session check
   must reject a lease whose signed epoch differs from the current Principal
   epoch. Existing database migration must preserve current session state and
   fail closed if epoch state is missing or inconsistent.
4. **Atomic recovery fence.** The Session Registry epoch ledger and Task State
   Store must share one SQLite database file and one transaction boundary for
   the final recovery commit. The transaction must compare the captured
   Principal epoch, task state, attempt count, and idempotency key before
   updating the task and appending `TASK_RECONCILED`. A separate-database
   callback or a second pre-commit read is not an atomic fence.
5. **Trusted bootstrap wiring.** Runtime construction must ensure both stores
   use the same authoritative database path. If a deployment cannot provide
   that shared transaction boundary, strict revocation-fenced recovery must
   remain disabled rather than claim a guarantee it cannot enforce.
6. **Regression coverage.** Test signed-epoch tampering, stale-lease admission,
   monotonic Principal-wide revocation, session-only revocation semantics,
   migration of existing databases, and a concurrent revocation-versus-recovery
   commit race. The race test must prove that either revocation commits first
   and recovery is denied, or recovery commits first and revocation follows;
   no stale-epoch recovery may commit after the revocation transaction.

The existing `AuthorityRevocationStore` is a separate signed snapshot
checkpoint for exact `(principal, action, resource)` tuples. Its global
snapshot version is not a substitute for a Principal-scoped session epoch,
and it is not currently part of the Task State Store transaction.

**Status update:** the original design gate above has been superseded by the
Registry epoch implementation and the atomic recovery transaction described
below. RuntimeBuilder now accepts a trusted, preconstructed Session Registry
and binds the Task State Store to that exact file-backed SQLite database.
This does not create signing keys, issue leases, or authenticate Principals;
those remain deployment-owned trust-boundary responsibilities.


### Principal authority epoch — Registry primitives implemented

The Runtime Session Registry now includes a signed `authority_epoch` field on
`RuntimeSessionLease`, a durable per-Principal epoch ledger, and append-only
Principal-wide revocation events. The epoch is included in canonical signed
lease bytes. Registration rejects a lease whose signed epoch differs from the
ledger; active-session checks reject sessions made stale by a Principal-wide
epoch advance. `revoke_principal()` increments the epoch and appends its audit
event inside one SQLite `BEGIN IMMEDIATE` transaction. Existing session
databases are migrated additively, with pre-existing Principals initialized at
epoch zero.

Session-scoped `revoke(session_id=...)` remains distinct and does not advance
the Principal epoch. The Task State Store now compares the captured epoch and
session state in the same SQLite write transaction as the task transition and
`TASK_RECONCILED` event. RuntimeBuilder supplies the shared file-backed
database binding when a trusted Registry is injected.


### Atomic Runtime authority-fenced recovery — implementation increment

The Task State Store now exposes `reconcile_with_runtime_authority()`. It
opens `BEGIN IMMEDIATE` on its SQLite database and, inside that same write
transaction, checks the current Principal epoch, the Runtime session's
Principal binding, ACTIVE state, expiry, and session epoch. Only then does it
compare-and-set the task's `RECONCILIATION_REQUIRED` state, attempt count, and
idempotency key, update the terminal outcome, and append `TASK_RECONCILED`.

Principal-wide revocation and session revocation already use
`BEGIN IMMEDIATE` through the Runtime Session Registry. When both stores
share the same SQLite file, these write transactions serialize: if revocation
commits first, stale recovery is denied; if recovery commits first, revocation
follows it. The coordinator's trusted `from_runtime_context()` construction marks the
coordinator as Runtime-bound. Normal execution setup remains usable even when
the durable recovery database has not yet been configured. At the recovery
boundary, Runtime-bound reconciliation fails closed unless both stores use the
same file-backed database and the Registry exposes the required epoch-fencing
primitives. It then reads the signed session's epoch and uses the fenced
commit API; lightweight isolated test doubles remain outside this production
trust boundary.

Regression coverage now includes stale Principal epoch rejection, session
revocation rejection, successful same-transaction task/audit finalization, and
a concurrent Principal revocation-versus-recovery race. The concurrency test
accepts only the two serialized outcomes described above.

**Verification boundary:** this is a local SQLite transactional guarantee for
components configured against the same database file. It is not distributed
consensus across machines or independent databases. Trusted Runtime deployment
wiring must actually inject the shared file-backed store; deployments that do
not meet this requirement cannot claim atomic authority-fenced recovery.


### RuntimeBuilder shared authority database binding

`RuntimeBuilder.build(session_registry=...)` is now the supported composition
point for the trusted session registry and durable task journal. It accepts an
already constructed Session Registry from the deployment trust boundary,
validates the Registry's database path and fencing primitives, and creates
`SQLiteTaskStateStore` against that exact database file. An optional
`authority_database` argument is an assertion of the expected path, not a
second database selector; a mismatch is rejected. Supplying a database
without a trusted Registry is also rejected.

`RuntimeContext` exposes both `session_registry` and `task_state_store`.
`OrchestrationCoordinator.from_runtime_context()` automatically adopts the
Runtime-bound task store when the caller does not explicitly provide one.
The builder deliberately does not generate signing keys, verify identities,
issue leases, or manufacture authenticated Principals. A deployment must
construct and inject a real trusted Registry and register a signed lease for
the Runtime session before authenticated orchestration is bound.

Tests cover same-file binding, mismatched database rejection, and rejection
of a database path without an injected Registry.


### Signed lease contract v2 and Runtime bootstrap

The trusted control plane can use `RuntimeSessionLeaseIssuer` with its
deployment-owned signer to issue a v2 lease. The canonical signed payload
contains the Principal authority epoch and explicit contract version. The
issuer uses the Registry's current epoch and enforces its maximum lifetime.
The private signing key is injected and remains outside RuntimeBuilder.

When a Session Registry is injected into `RuntimeBuilder.build()`, the
builder requires the signed lease and raw signature, checks that the lease's
session ID equals the Runtime metadata session ID, and registers it before
exposing the Runtime-bound task store. This prevents a random Runtime UUID
from being mistaken for a registered authenticated session. The caller of
`OrchestrationCoordinator.from_runtime_context()` must still provide the
trusted authenticated Principal; the coordinator's session check enforces
that its Principal ID matches the signed lease.

Lease contract version 1 is not accepted by the v2 canonicalizer. Existing
SQLite rows are retained for audit/migration, but they are not silently
upgraded into authenticated v2 leases. Deployments must explicitly reissue
leases through the trusted control plane.

### Coordinator Principal binding to trusted Runtime

`OrchestrationCoordinator.from_runtime_context()` now treats its `principal`
argument as a consistency assertion only. The authoritative Principal must
already be present as `runtime_context.authenticated_principal`, populated by
trusted Runtime bootstrap. Both canonical Principal ID and permissions must
match; otherwise coordinator binding fails closed. The authorization closure
captures the Runtime-owned Principal, preventing a caller from substituting a
different authenticated Principal at coordinator construction.

This change applies to `OrchestrationCoordinator`; other orchestration entry
points (including the higher-level `Orchestrator`) require their own equivalent
Runtime Principal binding review before being considered covered. Regression
coverage and CI verification for this change are pending.

### Trusted Principal binding in both orchestration entry points

Both `OrchestrationCoordinator.from_runtime_context()` and
`Orchestrator.from_runtime_context()` now require the authenticated Principal
stored by trusted Runtime bootstrap. The Principal argument supplied to either
factory is treated only as a consistency assertion: canonical ID and
permissions must match the Runtime-owned Principal. The authorization closures
capture the Runtime-owned identity. Missing or mismatched Runtime identity
fails closed.

Regression coverage in `test_runtime_sael_e2e.py` verifies that the
higher-level Orchestrator rejects a substituted Principal and rejects a
Runtime context without an authenticated Principal. Existing positive and
negative execution-gate tests now initialize the trusted Runtime Principal
explicitly.

This closes the Principal-substitution gap at these two factory entry points;
it does not yet establish that every direct constructor or alternate
orchestration API is protected. Those surfaces require separate inventory and
review. CI for these latest changes is pending.

### Direct-construction authorization surface audit

The direct constructors of `Orchestrator` and `OrchestrationCoordinator`
remain available for trusted host embedding and tests. They do not establish a
Runtime identity by themselves. A caller that supplies an execution-authorizer
callback is therefore part of the trusted host boundary; such callbacks must
never be sourced from an Agent, request payload, plugin, or other untrusted
input. Direct instances without an explicit authorizer remain deny-by-default.

For production Runtime-bound orchestration, use the corresponding
`from_runtime_context()` factory. Those factories require the authenticated
Principal stored by trusted Runtime bootstrap, verify its match with the
consistency argument, validate the live Runtime session, and construct the
SAEL callback from the Runtime SecurityManager.

This audit found no basis to claim that arbitrary direct construction is
cryptographically restricted: Python module-private conventions are not a
security boundary against hostile in-process code. The trust model is therefore
explicitly documented rather than relying on an unforgeable-looking module
sentinel. Applications that load untrusted in-process extensions must isolate
them at a process or service boundary and must not expose constructor access
or authorizer injection.

The two Runtime factories are the supported production path. The direct
constructor path remains an embedding API whose callback provenance is the
responsibility of the trusted host. Further hardening should focus on
untrusted extension isolation and inventory of alternate public execution APIs.


## Runtime execution-path integration audit — capability gate pending

The Runtime security work currently has two distinct composition paths that must
not be treated as interchangeable:

- `ENGINEERING/CORE/IMPLEMENTATION/runtime_builder.py` constructs the
  security-aware `ENGINEERING/CORE/IMPLEMENTATION/runtime_context.py`.
  This context owns the trusted authenticated Principal, Kernel
  `SecurityManager`, signed `Session Registry`, and optional
  `AgentCapabilityService`. Its `bind_agent_capabilities(authority=...)`
  method requires deployment-injected signing authority and trusted Runtime
  identity.
- The public `ENGINEERING/RUNTIME/runtime.py` imports
  `ENGINEERING/RUNTIME/runtime_kernel.py`, whose context is the separate
  `ENGINEERING/RUNTIME/runtime_context.py`. That context has legacy runtime
  services and metadata, but does not expose the trusted Principal, signed
  Session Registry, Kernel SecurityManager, or Agent capability service
  contract.

The higher-level `Orchestrator.from_runtime_context()` currently binds to the
security-aware Core Implementation context. Its existing end-to-end tests
exercise that context directly; they do not establish that the public
`ENGINEERING/RUNTIME/Runtime` entry point builds and supplies the same trusted
security dependencies.

The public Runtime execution method also calls `self.orchestrator`, while
the inspected `Runtime.__init__` and `boot` methods do not construct or bind
that attribute. `RuntimeServices` exposes
`context.orchestrator`, but service exposure alone is not an orchestrator
construction or trusted security binding.

### Required integration sequence

1. Identify and designate the canonical Runtime composition root. Do not add
   another parallel RuntimeContext or copy security state into the legacy
   context as an ad-hoc bridge.
2. Define one explicit bootstrap contract for authenticated Principal,
   signed Runtime session, SecurityManager, capability signer/service, and
   resource identity. These must be deployment-owned or Runtime-owned trusted
   inputs, never Agent-controlled values.
3. Construct the Orchestrator through the trusted Runtime factory and bind it
   to the same context and lifecycle used by the public execution entry point.
4. At the execution boundary, derive the canonical Agent identifier from
   `AgentIdentity.uid`, use the exact Runtime-approved action/resource scope,
   and verify the short-lived capability immediately before protected
   execution. Missing service, identity, token, session, or policy approval
   must deny execution in the protected mode.
5. Add end-to-end tests that boot the designated public Runtime path and prove
   allow, deny, expired/mismatched capability, session revocation, policy
   revocation, and missing-bootstrap fail-closed behavior.
6. Keep the legacy path explicitly unsupported for protected production
   execution until it satisfies the same contract. Do not describe the
   capability service as globally enforced before these tests pass.

### Current status

The capability primitive and Runtime-bound service exist, and the Core
Implementation Orchestrator has a Runtime-bound SAEL gate. The capability
service is not yet wired into the Orchestrator execution boundary, and the
public Runtime composition path has not yet been shown to satisfy the trusted
bootstrap contract. This is an integration gap, not a completed security
guarantee. The next code change must implement the designated composition
root and prove it with end-to-end tests rather than merely adding another
authorization callback.


### Scoped Agent capability verification at the Orchestrator boundary

The Core Implementation `Orchestrator` now accepts an optional
Runtime-bound `AgentCapabilityService` when constructed through
`Orchestrator.from_runtime_context()`. When that service is present, the
execution stage requires a capability token and verifies it against:

- the canonical `agent.identity.uid` (not the display name);
- the fixed Kernel action `agent.execute`; and
- the exact resource supplied to the trusted Runtime Orchestrator factory.

Capability verification occurs before the agent executor is entered. The
Orchestrator's cooperative cancellation checkpoint also re-verifies the same
token, live Runtime session, and current SAEL decision. A missing token,
malformed/expired token, scope mismatch, session revocation, or policy denial
blocks the protected execution path. The capability signing authority remains
deployment-owned and is not passed to Agents.

The existing SAEL authorizer remains active as a separate check. A capability
does not replace policy evaluation, and the capability service is not
automatically created by RuntimeBuilder: trusted deployment bootstrap must
bind it explicitly with `RuntimeContext.bind_agent_capabilities(authority=...)`.

The capability argument is currently an explicit
`execute_pipeline(agent, capability_token=...)` input. The public
`ENGINEERING/RUNTIME/Runtime` entry point has **not** yet been migrated to
the Core Implementation Runtime composition root and does not yet issue or
forward this token. Therefore this increment protects only Core Orchestrator
instances whose Runtime context has the capability service bound; it does not
establish universal enforcement across every BRAHMA execution path.

Regression coverage has been added for missing capability, successful scoped
use, Agent identity mismatch, and current-policy revocation after token
issuance. CI status must be checked against the workflow run for the exact
test commit before this increment is marked verified.


### Agent-visible Knowledge Gateway binding

The trusted `Orchestrator.from_runtime_context()` factory now resolves only the Runtime-registered `knowledge_access_gateway` and places that facade on `OrchestrationContext.knowledge_gateway`. Agent reasoning/planning/execution methods already receive this context, so they can request knowledge through the policy-checked facade. Task forks preserve the same facade reference (not a deep copy of the backend), while mutable task knowledge remains isolated. Context reset clears the facade; a new trusted Runtime binding is required before reuse. The raw SQLite graph and audit database connection are never placed in Agent context. This is an optional integration: contexts without a registered gateway expose no Knowledge access.


Lifecycle correctness: Orchestrator initialization resets task working state but preserves the Runtime-owned Knowledge Gateway reference established by `from_runtime_context()`. Explicit `reset()` still clears the context and gateway; callers must create/rebind through trusted Runtime bootstrap before starting another orchestration. A regression test guards this distinction.

 
## Capability-preserving task routing

Task capability requirements now survive every planning boundary:

1. TaskDecomposer validates and records each TaskSpec.required_capabilities.
2. TaskPlan.to_schedule() copies those requirements into ScheduledTask.
3. TaskRoutingPlanner selects a registered Agent satisfying the full requirement set and RoutedPlan.to_schedule() preserves that exact contract.
4. OrchestrationCoordinator rechecks the selected Agent's advertised capability_names before authorization and again at the immediate pre-dispatch checkpoint. If capabilities have drifted since planning/routing, the task fails closed and the Agent is not called.

This is a defense against stale or changed registry metadata, not a substitute for OS-level isolation or cryptographically attested Agent code. Agent capability_names is still trusted Runtime registry metadata; a malicious in-process Agent can lie about its implementation. Real capability enforcement must continue through the per-tool SAEL gateway and, for untrusted workers, process isolation.
 
Focused regression coverage:
- `test_task_routing_planner.test_routed_capabilities_are_preserved_in_execution_schedule`
- `test_orchestration_coordinator.test_execution_denies_agent_when_routed_capability_was_lost`

## Dependency output handoff contract

In dependency-mode execution, a successful task's output is copied into a coordinator-owned output map keyed by its stable task ID. Each downstream Agent receives only the outputs of its declared direct dependencies through `task_context.metadata['dependency_outputs']`.

- The coordinator snapshots the producer output before storing it.
- Each downstream task receives a separate deep copy, so mutation by one consumer cannot affect the producer's returned object or another consumer's view.
- Failed or skipped dependencies block the dependent task and their outputs are not exposed.
- If an output cannot be deep-copied, the producer remains recorded as successful, but downstream receives an explicit unavailable marker instead of a live object.
- This handoff is limited to direct dependencies; it is not a global shared-memory channel.

Regression coverage verifies successful handoff, consumer isolation, and failed-dependency blocking. This is an in-process data-isolation contract, not a process boundary. Treat all Agent outputs as untrusted data, validate schemas before using them for privileged actions, and do not interpret a dependency result as authorization.

 
## Bounded dependency output snapshots

Dependency handoff accepts only exact built-in JSON-like values: null, booleans, strings, integers, finite floats, string-keyed dictionaries, lists, and tuples. Tuples are normalized to lists. Custom Python objects and subclasses are rejected without invoking user-defined copy hooks. Snapshots are bounded to 10,000 visited values, nesting depth 32, strings/keys up to 1,000,000 characters, and integers up to 4,096 bits. Rejected outputs remain unavailable to downstream tasks through an explicit marker; the producer's completed execution status is preserved.

This is data-contract validation within the coordinator process, not a sandbox. It does not make downstream content trustworthy or authorize privileged actions. Schema validation and SAEL authorization remain required at each consuming boundary.

 
## Coordinator-mediated Agent message envelopes

Dependency outputs are now also delivered as versioned `AgentMessageEnvelope` records in `task_context.metadata['dependency_messages']`. Each envelope carries a generated message ID, orchestration ID, recipient task ID, coordinator-observed sender and recipient Agent names, message type, UTC creation time, direct dependency task provenance, and a bounded JSON-like payload snapshot.

The envelope is immutable as a dataclass and `to_dict()` returns a fresh bounded payload copy. The coordinator constructs the envelope from its registered task schedule and completed dependency outputs; Agents cannot supply or override the sender/provenance fields through this path.

Trust limitations: this metadata is coordinator-observed provenance, not a digital signature or cryptographic attestation. It is not proof that a claimed fact is true, and it never grants execution authority. Validate payload schemas and use SAEL for every privileged action. Authenticated cross-process transport and durable message audit are future work.

## Agent Message Envelope isolation across retries

Coordinator-delivered dependency_messages are now copied through the shared
bounded JSON-like snapshot contract when each Agent attempt receives its task
context. This gives every retry an independent message snapshot: mutation by a
failed attempt cannot alter the next attempt's input or the coordinator's
message envelope. Unsupported objects, non-finite numbers, excessive nesting,
and oversized payloads continue to fail closed under the shared snapshot
limits.

Focused regression test:

    python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_orchestration_coordinator.CoordinatorDependencyTests.test_dependency_messages_are_isolated_between_retry_attempts

This is an in-process isolation guarantee, not authenticated transport,
cryptographic sender identity, or durable replay protection. Those remain
separate security milestones and must not be inferred from envelope metadata.

## Strict versioned Agent Message parsing

AgentMessageEnvelope.from_dict() is the strict boundary for serialized
messages. It accepts only the exact schema-v1 field set, rejects unknown or
future schema versions, validates canonical routing identifiers and UUID
message IDs, requires timezone-aware ISO-8601 timestamps, rejects duplicate
provenance task IDs, and snapshots payloads through the bounded JSON-like data
contract. This parser validates structure; it does not authenticate the sender,
prove provenance, authorize delivery, or prevent replay. Those require separate
trusted transport, cryptographic verification, SAEL policy, and durable replay
state.

Focused tests cover valid round-trip parsing, unknown fields, unsupported
versions, malformed identity/timestamps, and unsafe payloads.

## Ed25519-authenticated Agent message records

`agent_message_auth.py` adds deterministic UTF-8 JSON signing and verification
for `AgentMessageEnvelope` transport records. The signer uses Ed25519 and
returns an envelope, registered `key_id`, and base64 signature; private key
material is never included. The verifier resolves only a deployment-supplied
trusted public-key mapping, verifies the exact canonical envelope bytes before
parsing the envelope, and can enforce the receiving Agent's expected identity.
Unknown keys, malformed signatures, tampered payloads, and recipient mismatch
fail closed.

The trusted key mapping and private-key custody are deployment control-plane
responsibilities. This module does not implement key enrollment, rotation,
revocation, durable replay prevention, authenticated network transport, or
SAEL authorization. A valid signature proves possession of the corresponding
registered signing key for the signed bytes only; it does not prove payload
truth or grant permission to execute tools. Every privileged operation still
requires independent Runtime/Kernel SAEL authorization.

Focused tests: `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_agent_message_auth`

## Trusted Agent signing-key lifecycle

`SQLiteAgentKeyRegistry` provides a durable registry for Ed25519 public keys.
It supports explicit enrollment, atomic key rotation, revocation, active-key
resolution, and restart-persistent state. Enrollment is idempotent only for
identical active key material. An Agent may have one active key; a second key
requires explicit rotation, which revokes the previous key and activates the
next version in one SQLite transaction. Only public key bytes and their
SHA-256 fingerprints are stored; private keys remain deployment-owned.

`verify_registered_agent_message()` resolves the sender's active key by both
Agent identity and key ID, verifies the Ed25519 signature, then enforces the
expected sender and recipient identities. Unknown, mismatched, or revoked keys
fail closed. Registry access is not a substitute for SAEL authorization and
this local SQLite reference implementation is not a distributed consensus
service. Multi-host deployments need a separately protected registry/control
plane and explicit backup/restore governance.

Focused tests cover enrollment, idempotency, rotation, revocation, wrong-Agent
resolution, persistence after restart, sender/recipient binding, and revoked
key rejection. Durable message replay protection remains a separate milestone.

## Durable authenticated-message replay protection

`SQLiteMessageReceiptLedger` provides a persistent, transactional acceptance
record keyed by the envelope `message_id`. The first acceptance stores sender,
recipient, orchestration identity, a SHA-256 digest of the canonical envelope,
and UTC acceptance time. A subsequent delivery with the same ID is rejected;
if the same ID is presented with different canonical content, the ledger raises
a message identity conflict. SQLite `BEGIN IMMEDIATE` and a primary-key
constraint make concurrent duplicate acceptance atomic within this database.

`verify_and_accept_registered_agent_message()` composes the security order:
resolve the active registered sender key, verify the Ed25519 signature, enforce
sender and recipient binding, and only then record acceptance in the durable
ledger. Invalid signatures do not create receipts. The operation returns only
a first-accepted message; duplicate delivery raises a replay error.

This reference ledger protects a single SQLite database and its durable state.
It does not provide distributed consensus across multiple independent hosts,
retention/compaction policy, transport delivery guarantees, or SAEL execution
authorization. Production multi-node deployments need a shared transactional
store or consensus-backed receipt service, protected backups, and explicit
retention governance. A message receipt proves acceptance history, not that
its payload is true or that an Agent may execute a privileged action.

Focused tests cover first acceptance, duplicate replay, ID/content conflict,
restart persistence, concurrent duplicate delivery, invalid lookup, and the
end-to-end signature/key/recipient/receipt acceptance order.

## Durable Agent message delivery and recovery

`SQLiteAgentDeliveryStore` adds a persistent delivery state machine for one
SQLite-backed deployment. Messages are enqueued idempotently by `message_id`
with immutable canonical JSON content, a recipient, a bounded attempt budget,
and a timezone-aware expiry. Recipient-scoped workers claim pending messages
using expiring lease tokens. Acknowledgement and rejection require the current
lease token; stale or forged tokens fail closed. Retry releases a valid lease,
records the failure reason, and schedules another attempt; exhausting the retry
budget or reaching expiry prevents further claims. Expired leases can be
reclaimed after process interruption, while pending messages survive restart.

States: `pending` → `leased` → (`accepted` | `rejected`), with retry returning
`leased` to `pending`, and expiry/retry exhaustion moving work to `expired`.
The store uses SQLite write transactions to serialize claim/transition updates
within its database. It does not provide distributed consensus, cross-database
atomicity with the authenticated receipt ledger, exactly-once side effects, or
proof that the receiver completed its task. Consumers must authenticate and
verify messages, then use idempotent task execution keyed by message identity;
SAEL authorization remains a separate gate before privileged actions.

Focused tests: `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_agent_delivery_store`

## Authenticated durable Agent message transport bridge

`AgentMessageTransport` composes the signed-envelope, key registry, durable
receipt ledger, and delivery queue boundaries. Producers enqueue a strict
versioned signed envelope under its signed `message_id` and recipient. On
claim, the receiver resolves the registered sender key, verifies the Ed25519
signature and sender/recipient binding, checks that the signed message ID equals
the queue ID, and records the authenticated envelope in the durable receipt
ledger before acknowledging delivery.

Crash window handling: if the receipt transaction commits but queue
acknowledgement fails, the transport leaves the delivery lease to expire rather
than marking the message permanently rejected. A later claimant re-verifies
the signature and compares the canonical envelope digest to the existing
receipt; only a matching receipt allows it to complete queue acknowledgement.
A reused message ID with different authenticated content is a conflict. Invalid
signatures and routing mismatches are rejected without a receipt.

This bridge does not execute Agent tasks. The caller must still pass accepted
messages to the trusted Coordinator, validate task-specific schemas, and obtain
fresh SAEL authorization before privileged execution. Delivery and receipt
stores remain separate SQLite databases, so a distributed multi-host setup
requires a shared transactional/consensus-backed service. The transport does
not guarantee exactly-once external side effects; task execution must be
idempotent and independently recoverable.

Focused tests: `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_agent_message_transport`

## Protected Runtime entrypoint and Agent execution boundary

Authenticated transport is an ingress boundary, not an execution grant. A
message accepted by `AgentMessageTransport` must be handed to a trusted
Runtime/Coordinator integration; its sender identity, signature, recipient,
and receipt do not themselves authorize `agent.execute` or any tool side
effect. The receiving Runtime must resolve the exact registered Agent instance,
validate the task payload against the application contract, and dispatch via
`Runtime.execute()` / `BootManager.execute_agent()` so the Runtime issues a
short-lived Agent-scoped capability and the Orchestrator rechecks the live
Session Registry and SAEL policy.

`UniversalAgent.run()` is a convenience cognitive entrypoint for compatible
legacy/unprotected compositions. It does not mint a protected Runtime
capability. When its Orchestrator is bound to a protected Runtime capability
service, a direct `run()` call without a Runtime-issued capability is denied
before `agent.execute()`; protected deployments must use the Runtime dispatch
API. Runtime registration also requires the exact registered Agent instance,
so a different object claiming the same `AgentIdentity.uid` cannot substitute
for the registered implementation.

Regression coverage in `test_runtime_sael_e2e.py` exercises the direct
UniversalAgent entrypoint and asserts that it cannot bypass the capability
gate or reach the execution method. This is a fail-closed bypass test; it does
not yet implement transport-to-Coordinator task dispatch. That integration
remains a separate milestone requiring a trusted recipient resolver and an
explicit message-to-task schema.

## Protected authenticated-message task dispatch

`ProtectedAgentMessageDispatcher` is the trusted bridge from authenticated
transport ingress to the protected Runtime execution API. It accepts only
`agent.task.execute` envelopes with the exact `observation` and `objective`
payload fields. It never accepts a Python Agent object or an execution method
from message data. A deployment-owned resolver maps the recipient identity to
the registered Agent instance, and the dispatcher checks that the resolved
object's `identity.uid` exactly matches the signed recipient.

The dispatcher requires a BootManager that completed protected bootstrap and
an authenticated Runtime Principal/session. It records a durable task under
the immutable message UUID, binds that task to the Runtime session and
Principal, atomically claims PENDING work, and calls only
`BootManager.execute_agent()`. That method remains responsible for issuing the
short-lived Agent capability and entering the existing SAEL-protected
Orchestrator. Successful execution is recorded as SUCCEEDED. An exception or
ambiguous execution outcome is recorded as RECONCILIATION_REQUIRED; RUNNING
work is not automatically replayed because external side effects may already
have occurred.

The dispatcher is invoked through the transport's `on_authenticated` callback:
cryptographic verification and durable receipt acceptance happen first, task
dispatch happens next, and delivery acknowledgement happens last. This avoids
acknowledging a message before durable task registration/execution outcome is
recorded. The internal envelope dispatch method is not a public ingress API;
callers must use `dispatch_next()` so the transport authentication boundary
cannot be skipped.

This is a single-process/single-deployment integration, not a distributed
exactly-once guarantee. Delivery and receipt remain separate SQLite stores;
there is no cross-database atomic commit. Task state is bound to a Runtime
session/Principal and uses the message UUID as idempotency key. On crash after
external side effects but before SUCCEEDED is committed, the task remains
RUNNING or RECONCILIATION_REQUIRED and requires explicit reconciliation; do
not blindly retry it. The resolver, BootManager, and task store must be
constructed and protected by trusted deployment bootstrap.

Focused tests: `python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_protected_agent_message_dispatcher`

### Cross-session replay identity binding

The protected dispatcher checks the durable task's original Runtime session,
authenticated Principal, and idempotency key before returning any existing
task-state response. A message UUID alone is not sufficient to disclose prior
task status across Runtime identities. A mismatch fails closed before Agent
execution. Regression coverage:
`test_existing_task_from_different_runtime_identity_is_rejected` in
`test_protected_agent_message_dispatcher.py`.


### Runtime reconciliation is bound to the task owner

The authority-fenced reconciliation transaction now requires the task row's
stored `principal_id` and `orchestration_session_id` to equal the currently
authenticated Principal and active Runtime session, in addition to checking
the Principal authority epoch, session state/expiry, expected task attempt
count, and idempotency key. A valid operator session cannot reconcile another
Principal's task by supplying its task ID and evidence references. The task
owner binding is part of the same SQLite compare-and-set transaction as the
terminal state update and audit event. Regression coverage:
`test_runtime_reconciliation_rejects_different_task_owner`.

### Reference-only reconciliation is disabled

The legacy `SQLiteTaskStateStore.reconcile()` entrypoint accepted caller-supplied
`evidence_ref` and `approval_ref` strings and could finalize a task without
checking their underlying records or a live Runtime Principal/session. These
strings are labels, not evidence or approval credentials. The method now fails
closed with `PermissionError` for otherwise well-formed terminal requests.
Callers must use the Runtime-authority-fenced API; deployments must additionally
verify evidence integrity and approval policy before invoking that API. This
change prevents the legacy compatibility method from bypassing the protected
recovery boundary. Tests:
`test_reference_only_reconciliation_is_disabled`,
`test_reference_only_reconciliation_cannot_finalize_even_matching_snapshot`,
and `test_reference_only_reconciliation_rejects_invalid_outcome`.


## Cryptographic recovery evidence and approval attestations

`recovery_attestation.py` verifies deployment-supplied evidence and approval
records using trusted Ed25519 public keys. Evidence is bound to the exact
evidence reference, task ID, attempt number, outcome, and SHA-256 digest of the
evidence bytes. Operator approvals are bound to task ID, attempt, idempotency
key, outcome, evidence reference and digest, and a bounded validity interval.
Distinct trusted operator signatures can be required with
`minimum_approvals=2` for dual control.

The verifier returns a `VerifiedRecoveryAuthorization` only after both signed
records pass verification. It does not fetch records, manage key enrollment or
revocation, or itself commit a task state transition. Deployments must obtain
records from trusted registries, enforce current key revocation state, invoke
the verifier, and then call the Runtime-authority-fenced task-state API. This
keeps cryptographic attestation separate from live Runtime authority and task
owner binding.

Focused tests:
`python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_recovery_attestation`.

### Recovery signing-key revocation and dual-control key independence

`RecoveryAttestationVerifier` now accepts deployment-supplied revoked evidence
issuer and operator key ID sets. A revoked evidence issuer key fails the
verification; signatures from revoked operator key IDs do not count toward
approval. Dual control also requires distinct public-key fingerprints, not
merely distinct principal labels or key IDs, preventing one signing key from
being aliased under two identities to satisfy the threshold.

Revocation snapshots must be sourced from a trusted, current key registry by
the caller. The verifier does not itself provide online revocation freshness,
key enrollment, or atomic coordination with task reconciliation; those remain
deployment integration responsibilities.

Regression tests cover revoked evidence keys, revoked operator keys, and
public-key alias substitution.

### Live durable revocation integration for recovery attestations

`RecoveryAttestationVerifier.verify_with_revocation_controller()` reads the
current monotonic revocation set while holding the controller's SQLite
`key_use_transaction()` write reservation. It merges the caller's explicitly
configured deny lists with the durable revoked-key set and verifies both
Evidence issuer and Operator approval signatures under that lock. Snapshot
acceptance uses the same database reservation, so a concurrent revocation
cannot be committed between the revocation check and signature verification.
The lock is held only for local cryptographic verification; callers must not
perform network I/O inside it.

Use a controller configured with the production Ed25519 snapshot verifier and
a trusted, protected checkpoint database. The HMAC mode is retained for
existing tests/compatibility and must not be treated as a production control
plane. The task-state transition is still a separate operation; a future
integration must coordinate this verification with task reconciliation so
that authorization cannot go stale between verification and commit.

Regression coverage:
`test_controller_backed_verification_observes_revoked_evidence_key` and
`test_controller_backed_verification_observes_revoked_operator_key`.

### Recovery test compatibility boundary

The coordinator's legacy reference-only reconciliation path is intentionally
disabled in production. Unit tests that exercise orchestration sequencing
without a Runtime Session Registry now use an explicitly named test-only task
store double; they do not re-enable the production compatibility API. Runtime-
bound coordinator construction continues to require the shared durable
Runtime/Task State database and the authority-fenced reconciliation method.

The recovery-attestation test module also imports its filesystem test
dependencies explicitly so controller-backed revocation cases can execute.

## CI follow-up — missing-prefix assertion

The journal test suite exposed one stale assertion in
`test_journal_detects_missing_intermediate_version`: the verifier correctly
raises a continuity-specific `PermissionError` before reaching the later
checkpoint comparison, but the test expected only the latter message. The
assertion now accepts either denial reason while still requiring
`PermissionError`. The independent skipped-version/checkpoint-rewrite test
continues to require the continuity denial specifically.

## CI follow-up — journal continuity assertion

Run #2303 reached the revocation tests and exposed an assertion-message
mismatch: the implementation correctly rejected a missing intermediate
journal version using the newer continuity-specific error, while the older
test expected only the checkpoint mismatch message. The test now accepts the
continuity or checkpoint-authentication denial while still requiring
`PermissionError`. No production security behavior was weakened.

## CI stabilization and revocation version-gap enforcement

The continuity CI run exposed a stale test fixture: the rollback/equivocation
test initialized the checkpoint directly at version 2, which is now correctly
rejected because the journal must start at version 1 and remain contiguous.
The fixture now accepts version 1 before testing rollback and equivocation.
The same-version idempotency fixture now starts at version 1.

The controller also rejects an incoming snapshot whose version is greater
than the current high-water mark plus one. A regression test confirms that
a skipped initial version does not advance the checkpoint or revoke any key.
This aligns ingestion with journal replay's contiguous-history requirement.

## Revocation journal continuity and anti-truncation checks

Journal replay now requires strictly contiguous versions beginning at version 1;
merely increasing version numbers are insufficient. This prevents a database
writer from deleting an intermediate signed row and rewriting the checkpoint
to match a remaining signed tip.

A regression test simulates deletion of version 1 followed by checkpoint
rewriting to the surviving version-2 payload. Verification must reject the
history because its authenticated prefix is incomplete. This is an integrity
check within the current trust model; it does not provide an external anchor
against replacement of the entire database and all locally stored signed rows.

## Revocation journal CI corrections and audit binding

The first journal CI attempt exposed a Python syntax error in the checkpoint
tampering test's SQL literal. The test now uses a parameterized SQL statement.
The atomic recovery audit-event path also reads the verified checkpoint
version and digest inside the same transaction before recording those values.

Additional negative tests cover a missing intermediate journal version and a
checkpoint row that claims unsigned legacy state. These changes strengthen
the integrity checks; CI must pass before the journal is considered validated.

## Authenticated append-only revocation journal

An append-only `provenance_revocation_journal` now records each accepted
snapshot's canonical payload, signature bytes, signature kind and SHA-256
digest in the same SQLite transaction that advances the checkpoint.

During verified recovery, `TaskStateStore` asks the controller to re-verify
the complete journal while holding the task store's existing
`BEGIN IMMEDIATE` transaction. The controller reconstructs the cumulative
revoked-key set from verified snapshots and checks that journal version,
latest digest, cumulative set and validity metadata exactly match the durable
checkpoint. This closes the previously documented gap where the latest
snapshot signature did not authenticate the cumulative revoked-key union.

Regression tests cover valid multi-snapshot replay, cumulative checkpoint
tampering and forged journal signatures. Legacy databases without a journal
remain fail-closed for verified recovery until fresh authenticated snapshots
populate the journal and checkpoint consistently. Historical signature
verification uses the configured control-plane verification key; key rotation
for journal history requires an explicit trusted key-history design before
production use.

## Revocation checkpoint integrity audit — cumulative state binding

A follow-up integrity review identified a remaining design limitation in the
current checkpoint representation. `snapshot_digest` is calculated from the
latest signed `RevocationSnapshot`, while `revoked_key_ids_json` stores the
monotonic union of all previously accepted revocations and the latest snapshot.
The latest snapshot signature therefore does not, by itself, authenticate the
entire cumulative set persisted in the row.

Expiry and issuance timestamps are now persisted and checked inside the atomic
recovery transaction, but this does not solve cumulative-state tampering or
prove that the stored union is exactly the state authorized by the signed
control-plane history.

Do not treat the current SQLite row as independently tamper-evident against an
attacker with write access to the database. Before claiming that property, the
revocation journal must bind the full effective state to authenticated history.
Preferred designs to evaluate:
- store an append-only sequence of individually signed snapshots and derive
  the effective revoked-key set by replaying the verified sequence; or
- require each signed snapshot to contain the complete cumulative revoked-key
  set and verify that exact canonical payload on every checkpoint read.

The chosen design must preserve monotonic versioning, rollback/equivocation
rejection, expiry enforcement, and serialization with recovery under the same
SQLite transaction. Add tamper tests that alter the persisted revoked-key set,
digest, validity metadata, and version independently. Until those tests pass,
the guarantee is limited to atomicity and validation of the stored checkpoint
fields, not cryptographic integrity of the cumulative database state.

## Recovery checkpoint validity and legacy database migration

The authenticated revocation checkpoint persists the signed snapshot validity
window (`issued_at`, `expires_at`) alongside its version, digest and monotonic
revoked-key set. Verified recovery reads that metadata inside the same
`BEGIN IMMEDIATE` transaction used for the task-state transition and rejects
a checkpoint when it is not yet valid or has expired.

Existing databases are migrated by adding the two validity columns. Legacy
rows receive the fail-closed defaults `issued_at=0`, `expires_at=0`; these
rows cannot authorize verified recovery. A fresh, authenticated control-plane
snapshot must be accepted before recovery can proceed.

Regression coverage now verifies validity-window persistence and legacy-schema
migration, in addition to the expired-checkpoint recovery denial test.

## Recovery Security Implementation Status (2026-12-24)

This status table distinguishes code present in this branch from controls that
are integrated and production-validated. A unit-test file or a verifier class
alone is not evidence of an end-to-end production security guarantee.

| Control | Repository status | Boundary / remaining validation |
|---|---|---|
| Legacy reference-only reconciliation | Implemented; fail-closed | Production API rejects reference-only finalization. |
| Runtime Principal/session/epoch and task-owner fencing | Implemented in Task State Store | Requires Runtime Session Registry and Task State Store to share the same file-backed SQLite database; concurrency tests must remain green. |
| Signed Evidence and Operator Approval verification | Implemented as verifier primitives | Registry retrieval and production key lifecycle are caller/deployment responsibilities. |
| Evidence content digest and task/attempt binding | Implemented in verifier | Evidence bytes and signed record must come from a trusted registry. |
| Dual-control signer independence | Implemented in verifier | Requires distinct trusted principal identities and distinct public-key fingerprints. |
| Revocation snapshot authentication and monotonic checkpoint | Implemented in revocation controller | Production must configure the Ed25519 signature-verifier path; HMAC helper is for tests/compatibility only. |
| Revocation-aware signature verification | Implemented in two forms: standalone `verify_with_revocation_controller()` and store-transaction `verify_with_revocation_state()` | The atomic store method reads the durable checkpoint row itself; it does not call the controller object's `key_use_transaction()`. |
| Coordinator recovery sequence and SAEL check | Implemented | Evidence/approval callbacks remain injected interfaces; a concrete trusted-registry adapter is not yet wired by default. |
| Atomic revocation + task reconciliation | Implemented at Task State Store API level | `reconcile_with_verified_recovery()` holds `BEGIN IMMEDIATE`, reads the authenticated checkpoint row, verifies against that set, checks Runtime authority, and commits task state plus audit together. Coordinator integration remains incomplete. |
| Durable audit integrity / tamper evidence | Partial | Task events are durable SQLite rows; cryptographic chaining, external anchoring, and independent audit verification are not established here. |
| End-to-end CI validation of latest recovery changes | Not yet verified | The last observed recovery workflow (#2265) failed in dependency-aware coordinator tests. Test-isolation/import fixes were committed afterwards, but a successful run for those fixes has not been observed. |

### Required deployment invariants

1. Runtime-bound recovery must use one protected file-backed SQLite database
   for Runtime session/authority state and Task State Store.
2. Production revocation snapshots must be authenticated with the configured
   Ed25519 verifier and a protected checkpoint database; do not use the
   test/compatibility HMAC signing helper as a production control plane.
3. Evidence and approval records must be loaded from authenticated registries;
   caller-provided reference strings are identifiers only.
4. Do not report recovery as production-ready until revocation freshness is
   fenced through the task-state commit and the full CI workflow passes.

### Next implementation milestone

The Task State Store now performs this high-water-mark read and verification
inside its own `BEGIN IMMEDIATE` transaction. The next milestone is not another
store-level fence: it is Runtime bootstrap and Coordinator integration so that
trusted providers and the pinned verifier are supplied only by a Runtime-owned
Recovery Authority. Preserve the same-database invariant and add integration
races proving that revocation acceptance and Coordinator reconciliation have
a single, testable order.

## Atomic verified recovery transaction

`SQLiteTaskStateStore.reconcile_with_verified_recovery()` is the store-level
atomic recovery entry point. It checks that the supplied revocation controller
identifies the same database file, starts `BEGIN IMMEDIATE` on the Task State
Store database, reads the durable authenticated revocation checkpoint directly
from that database, and calls `verifier.verify_with_revocation_state()` against
the in-transaction revoked-key set. It does not call the controller object's
`key_use_transaction()` method. It then checks that the authorization exactly
matches the requested task,
attempt, idempotency key, outcome and references, validates the live Runtime
Principal authority epoch and ACTIVE session, then updates terminal task state
and inserts the audit event before committing the same transaction.

Revocation snapshot acceptance by a controller using the same SQLite database
serializes on SQLite's write reservation. A revocation accepted before recovery
begins is observed and blocks the transition; a revocation racing after
recovery begins is serialized after the recovery commit. This defines a clear
linearization order; it does not retroactively invalidate a transition that
committed before the revocation was accepted.

The caller must pass verification arguments loaded from trusted registries and
must use production Ed25519 snapshot verification. The controller's HMAC helper
is for tests/compatibility only. Runtime session and authority tables must
already be provisioned in this same database by the trusted Runtime registry.

Focused E2E tests:
`python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_verified_recovery_transaction`.
The test suite covers valid atomic commit, revoked evidence key, revoked
operator key, separate-database rejection, and task-attempt substitution.

### Recovery concurrency and crash-consistency regression coverage

The atomic recovery E2E suite now additionally tests two simultaneous attempts
to reconcile the same task and injects an audit-event insert failure. Exactly
one concurrent recovery may transition the task and append its verified audit
event. If the audit insert fails, the terminal task-state update must roll
back, leaving the task in `RECONCILIATION_REQUIRED`.

These are deterministic SQLite transaction tests; they do not yet simulate
process termination or power loss at every SQLite durability boundary. Those
remain separate crash-recovery and filesystem durability tests.

### CI regression: lifecycle events are part of the append-only task timeline

The first full CI run for atomic recovery reached the durable Task State Store
suite and exposed three stale assertions. The implementation correctly records
`STATE_RUNNING` when a task is claimed, before later reconciliation. Tests
incorrectly expected an empty event list or only the terminal event. Updated
the assertions to retain the full append-only lifecycle timeline:
`STATE_RUNNING` followed by `TASK_RECONCILED`, or only `STATE_RUNNING` when
Runtime authority rejects reconciliation. No production event behavior was
changed; this is a test expectation correction.


## Recovery integration boundary — Runtime Coordinator

The repository currently contains two distinct recovery commit APIs:

- `SQLiteTaskStateStore.reconcile_with_verified_recovery()` verifies signed Evidence and Operator Approval using the supplied verifier and the revocation checkpoint row read directly under the Task State Store's SQLite write transaction. The controller object is used for same-database identity validation; its `key_use_transaction()` method is not invoked by this API. Runtime session and authority epoch are checked in the same transaction.
- `SQLiteTaskStateStore.reconcile_with_runtime_authority()` checks Runtime session and authority epoch in the same transaction, but it does **not** verify signed Evidence or Operator Approval. Its evidence and approval references are audit labels only at this layer.

Before the fail-closed guard was added, `OrchestrationCoordinator.reconcile_interrupted_task()` used separately injected Evidence, Approval, and SAEL callbacks, then committed through `reconcile_with_runtime_authority()`; it did not call `reconcile_with_verified_recovery()`. The Runtime-bound path now rejects recovery before invoking those callbacks and records `TASK_RECONCILIATION_DENIED`. This deliberately prevents the known non-atomic path from finalizing a task while Runtime-owned Recovery Authority integration is incomplete. The legacy callback sequence remains only for unbound compatibility/test construction and is not a trusted Runtime recovery path.

This is an explicit integration gap, not a completed Runtime-owned Recovery Authority implementation. Do not describe the Coordinator recovery path as atomically verifying signed attestations with revocation state until the following are implemented and tested:

1. Trusted Runtime bootstrap owns construction and lifecycle of the recovery verifier, trusted evidence/approval record providers, and authenticated revocation controller.
2. The Coordinator receives a narrow Runtime-owned recovery service rather than arbitrary verifier/authorizer callbacks supplied by an untrusted caller.
3. The service supplies the signed evidence/approval records and exact verification arguments to `reconcile_with_verified_recovery()`, while independently enforcing fresh SAEL authorization and the active Runtime session.
4. Integration tests prove that missing or caller-substituted authority fails closed, revoked keys block recovery, and Coordinator recovery reaches the verified transaction rather than the reference-only Runtime-authority method.

Until this integration is complete, retain the existing fail-closed checks and treat the standalone verified-recovery transaction tests as store-level coverage only. They are not proof of end-to-end Coordinator integration.


## Runtime bootstrap integration contract — implementation gate

A follow-up source audit confirms that the current Runtime composition does not yet construct or bind a Recovery Authority:

- `RuntimeBuilder.build()` binds the signed Session Registry and `SQLiteTaskStateStore`, but has no recovery verifier, evidence/approval record provider, or authenticated revocation-controller dependency.
- `RuntimeContext` exposes `session_registry` and `task_state_store`, but has no typed/dedicated recovery-authority binding.
- `OrchestrationCoordinator.from_runtime_context()` accepts `recovery_evidence_verifier`, `recovery_approval_verifier`, and `recovery_authorizer` as caller arguments and stores them on the Coordinator.
- `reconcile_interrupted_task()` currently invokes those callbacks and commits through `reconcile_with_runtime_authority()`; it does not route through `reconcile_with_verified_recovery()`.

The existing RuntimeBuilder bootstrap tests cover authenticated Principal/session binding, and the Coordinator tests exercise callback-based recovery. They do not establish the required Runtime-owned verified-recovery composition.

### Required contract before changing the public bootstrap API

1. A deployment-owned bootstrap component must supply trusted Evidence and Approval record providers, an Ed25519 `RecoveryAttestationVerifier` configured from pinned issuer/operator keys, and an `AuthenticatedRevocationController` using the exact same file-backed SQLite database as the Session Registry and Task State Store.
2. RuntimeBuilder must validate the concrete service dependencies and bind one Recovery Authority instance to RuntimeContext only after database identity, key-registry integrity, and session identity checks succeed. Agents and ordinary Coordinator callers must not be able to replace this binding.
3. The Recovery Authority must derive the durable task attempt and idempotency key from Task State Store, derive Principal/session/authority epoch/time from the authenticated Runtime, load evidence/approval records by reference from trusted providers, and build the exact verification arguments required by `RecoveryAttestationVerifier.verify()`.
4. Coordinator recovery must perform fresh SAEL authorization and then call only the Runtime-bound Recovery Authority. The Authority must invoke `reconcile_with_verified_recovery()`; the old callback-based path must not remain a fallback for Runtime-bound Coordinators.
5. Add integration tests for successful signed recovery, missing provider, caller-supplied callback substitution, invalid evidence digest/signature, wrong task attempt/idempotency key, expired approval, revoked issuer/operator key, inactive session, changed authority epoch, replay/concurrent reconciliation, and audit rollback.

### Important transaction boundary

The verified store API checks task state, signed attestation verification, revocation checkpoint and Runtime authority fencing under the Task State Store transaction. Its revocation controller must share the same SQLite database file. The Runtime Authority should therefore treat cross-database controllers or externally fetched, unauthenticated revocation state as a hard configuration error. The service must not claim process isolation against arbitrary malicious Python code running inside the trusted Runtime; its boundary is trusted bootstrap composition and restricted dependency exposure.

This section is an implementation contract, not evidence that the integration or its tests already exist.


### Runtime recovery fail-closed gate — 2026-12-24

The Coordinator now enforces an explicit Runtime-bound recovery stop:

- `reconcile_interrupted_task()` checks the authenticated Runtime-bound flag and refuses the legacy callback sequence before any Evidence, Approval, or SAEL callback can execute.
- The denial is appended as `TASK_RECONCILIATION_DENIED`; the task remains in `RECONCILIATION_REQUIRED`.
- A regression test supplies callbacks that record invocation and verifies that none are called, the task state is unchanged, and the denial event is durable.
- This is an intentional availability trade-off: interrupted tasks cannot be reconciled through the Runtime Coordinator until the Runtime-owned Recovery Authority and atomic verified-recovery route are implemented.

The first CI run after this gate reached `test_task_state_store` and exposed a stale assertion reading the first event's detail for `authority_epoch=0`. The first event is `STATE_RUNNING` ("Execution claimed"); the authority epoch is recorded on the terminal `TASK_RECONCILED` event. The test now checks the final event. No production task-state behavior was changed by this test correction.

Do not treat the recovery work as complete until a fresh full CI run passes and the Coordinator is integrated with the Runtime-owned Recovery Authority.


### Authenticated revocation CI follow-up — multiprocessing clock isolation

The 2026-12-24 authenticated revocation CI logs showed that two spawned-process
regressions constructed child controllers with the production wall clock,
while the parent test controller used a deterministic fixed timestamp. The
persisted test checkpoint was therefore treated as expired by the child
processes, preventing the intended SQLite serialization and shared-revocation
assertions from being reached.

The multiprocessing helpers now receive the fixture timestamp explicitly and
use it as their controller clock, so parent and child evaluate the same signed
validity window. The serialization test also advances from its seeded version-1
baseline to version 2 when accepting the competing revocation snapshot. These
are test-fixture corrections; production expiry enforcement is unchanged.
The CI workflow must be rerun and pass before this regression suite is
considered validated.


### Verified memory gateway tests — authenticated checkpoint prerequisites

The follow-up CI run confirmed that the authenticated revocation controller's
multiprocessing tests now pass (21/21). The next test group exposed two older
verified-memory gateway tests that attempted protected key use before creating
any authenticated checkpoint. Since key use now verifies the complete durable
revocation journal and its validity window, those fixtures were incomplete.

The affected concurrency and historical-provenance tests now seed a signed,
empty version-1 checkpoint before signing, then apply the test revocation as
version 2. This preserves the production fail-closed requirement and makes the
test sequence model the actual control-plane lifecycle. CI validation remains
pending for the updated gateway suite.


### Authenticated revocation read API hardening

The convenience `revoked_key_ids()` read previously returned the cumulative
JSON field directly from the durable checkpoint. That meant callers using this
read API could observe attacker-modified revocation state without authenticating
the append-only signed journal. It now acquires a SQLite write reservation and
calls the same complete checkpoint/journal verifier used by protected key use,
including current validity-window checks. Security-sensitive cryptographic
operations must still use `key_use_transaction()` so verification and key use
remain in one serialized transaction.

A regression test tampers with the cumulative checkpoint JSON while leaving
the signed journal intact and requires `revoked_key_ids()` to fail closed.
The implementation and regression test are committed; CI validation is
pending.


### Runtime bootstrap and authenticated revocation read separation

CI exposed that eagerly calling the authenticated `revoked_key_ids()` API
inside the provenance keyring constructor prevented a Runtime from bootstrapping
before its first control-plane checkpoint was published. It also made legacy
checkpoint migration reads fail immediately, even though such legacy state must
remain unusable for protected operations.

The keyring constructor now validates the controller interface but does not
read revocation state. The first refresh and every sign/verify operation still
perform authenticated checkpoint/journal verification, and protected key use
remains inside `key_use_transaction()`. Missing, expired, legacy-invalid, or
tampered checkpoint state therefore continues to deny protected key use.
A tampering regression test covers direct `revoked_key_ids()` reads. CI is
required to validate this bootstrap/read-boundary correction.


### Fail-closed semantics for unauthenticated revocation reads

The authenticated revocation suite identified two assertions that still expected
legacy or absent checkpoints to return a revocation set. The read API now
verifies checkpoint validity and the signed journal, so a migrated legacy
checkpoint with zero validity metadata and a database with no accepted snapshot
must both raise `PermissionError`. Tests now assert this explicit fail-closed
contract rather than treating unauthenticated state as a valid empty or legacy
revocation set. No production validation was weakened.


### Agent signing-key lifecycle serialization — 2026-12-24

A source audit found a race in registered Agent-message authentication: the
receiver resolved an active public key, closed the registry read, and only then
verified the signature. A concurrent rotation or revocation could therefore
commit between key resolution and cryptographic verification.

The registry now exposes `key_use_transaction()`, which holds a SQLite
`BEGIN IMMEDIATE` reservation while the caller uses the resolved Ed25519 key.
Registered-message verification performs signature and sender/recipient checks
inside that transaction. Existing `rotate()` and `revoke()` operations use the
same SQLite write-reservation mechanism, so the operations have a defined order:
verification completes before a competing lifecycle change, or a later
verification observes the revoked status and fails closed.

A concurrency regression test pauses signature verification, starts rotation
on another thread, confirms rotation is blocked, then releases verification
and verifies that the old key is rejected after rotation. This guarantee
requires Runtime instances to share the same protected file-backed registry
database. It does not make registry state portable across independent database
copies, nor does it replace deployment-level key distribution, backup, or
control-plane audit requirements.



## Durable Agent signing-key lifecycle audit trail

The SQLite Agent Key Registry records successful enrollment, rotation, and
revocation in `agent_key_audit_events` in the same `BEGIN IMMEDIATE`
transaction as the corresponding key-state mutation. A rotation event binds
the new key ID and fingerprint to the prior key ID and incremented key version.
Idempotent enrollment does not create a duplicate event, and failed lifecycle
operations roll back without adding an event.

The audit table has SQLite triggers that reject UPDATE and DELETE operations.
The registry exposes a bounded, ascending `audit_events()` reader with an
`after_event_id` cursor. Tests cover the ENROLLED → ROTATED → REVOKED sequence,
pagination, append-only triggers, and absence of events for failed operations.

**Security boundary:** this is append-only within the SQLite database, not a
cryptographically signed or externally anchored audit log. A database owner
with sufficient filesystem/schema access can replace the database or remove
triggers. Production forensic guarantees require protected database custody,
independent backups, and external integrity anchoring. This registry audit
trail is also separate from SAEL execution authorization.


## Agent key audit hash-chain integrity

The Agent Key Registry audit trail now includes a global, ordered SHA-256 hash
chain. Each canonical event payload binds its event ID, type, Agent identity,
key IDs, fingerprint, key version, timestamp, and previous event digest. The
first event uses a zero-digest genesis value. New lifecycle events extend the
chain in the same SQLite transaction as the key mutation. Audit reads verify
the complete chain before returning a page, so changing event fields or
removing an intermediate event is detected.

Existing audit rows are migrated in event-ID order and receive a deterministic
hash chain before append-only triggers are restored. The chain is tamper-evident
against accidental or unsophisticated database edits, but SHA-256 chaining is
not a digital signature: an attacker able to rewrite the entire database and
recompute every digest can forge a replacement history. Independent signed
checkpoints and external anchoring remain required for stronger forensic
assurance. This mechanism does not grant SAEL execution authorization.


### Audit-chain startup integrity correction

Chain backfill is now a one-time schema migration for legacy audit tables that
lack digest columns. Normal Registry construction no longer drops append-only
triggers or recomputes existing event digests. This prevents a restart from
silently blessing modified audit history. A regression test tampers with an
existing event, reopens the Registry, and requires the subsequent audit read to
fail closed rather than rewriting the chain.


### Agent lifecycle events in the signed Runtime audit chain

When `SQLiteAgentKeyRegistry` and `RuntimeSessionRegistry` are configured
against the same SQLite database file, each successful Agent key enrollment,
rotation, and revocation is now mirrored into the Runtime's existing
`runtime_audit_chain` using the `agent_key_registry` domain. The mirror is
appended on the same SQLite connection and inside the same transaction as the
Agent key-state mutation and local Agent audit event. A failure to append the
Runtime chain event therefore rolls back the key mutation as well.

This deliberately reuses the existing `RuntimeAuditCheckpoint`,
`RuntimeAuditCheckpointStore`, signed checkpoint creation, external monotonic
store, and verification implementation in
`ENGINEERING/CORE/IMPLEMENTATION/runtime_session_registry.py`; it does not
create a second checkpoint format or another checkpoint database. A deployment
must inject a deployment-owned signer, verifier, and independently protected
checkpoint store. The external store must atomically reject sequence rollback,
sequence gaps, and a mismatched previous-checkpoint hash. A local file beside
the SQLite database is not an independent trust anchor.

If the Agent Key Registry uses a different database file, the Runtime chain
mirror is not activated; only the Agent Registry's local hash chain applies.
Production deployments seeking signed Agent-key audit evidence must therefore
use the same trusted Runtime authority database and verify the external signed
checkpoint at startup or before relying on the evidence. The checkpoint proves
the Runtime audit-chain prefix; it does not itself authorize Agent execution.


### Authenticate the previous checkpoint before extending the chain

The Runtime checkpoint writer now requires a trusted signature verifier whenever
an external checkpoint already exists. It verifies the previous checkpoint's
signature and its anchored local audit-chain prefix before using its sequence
number or hash as the predecessor of a new checkpoint. A missing verifier,
forged prior signature, or checkpoint inconsistent with the local chain fails
closed and leaves the external checkpoint unchanged. Deployments using
revocable checkpoint-signing keys should also pass the trusted key registry so
verification applies the signing key's lifecycle policy. The first checkpoint
still starts from the explicit genesis state. This prevents the Runtime signer
from blindly extending an unauthenticated value returned by checkpoint storage.


## Runtime Memory Principal identity binding

Runtime Memory binding now requires object identity with the exact authenticated
Principal installed by trusted Runtime bootstrap. A caller-created or substituted
Principal is rejected even when its `authenticated` flag is true. This matches the
identity checks already enforced by Knowledge, scientific-history, queue, and
orchestration bindings. The regression test verifies rejection before Memory
facade construction or keyring use.


## Task-scoped Agent capabilities

Agent capability tokens may optionally bind to a canonical task ID. Task-bound
capabilities use token version 2 and are accepted only when the caller supplies
the exact same task ID during verification. A task-bound token cannot be replayed
for another task or used through the unscoped verification path. Version-1 tokens
remain supported for existing non-task-scoped operations. Capability verification
still requires a live Runtime session and a fresh SAEL allow decision; task binding
is not a substitute for delegation-chain validation or parent/child authority
attenuation.

Task-scoped capability verification additionally rejects non-canonical signed task identifiers and inconsistent version/task-field combinations. This prevents a trusted issuer's malformed payload from silently entering the delegation path; callers must still validate parent-child attenuation, delegation depth, and budgets separately.


### Exact task binding at the Orchestrator execution boundary

The Runtime-bound Orchestrator now accepts an optional canonical `task_id`
for pipeline execution and passes that exact identifier to capability
verification. When a task-scoped capability is supplied, verification rejects
a missing or different task ID before the agent executor is invoked. The same
task scope is rechecked at cooperative authorization checkpoints during
execution. This prevents a valid capability issued for one task from being
replayed against another task through the pipeline API.

Callers using task-scoped capabilities must pass the same task ID to
`execute_pipeline(..., task_id=...)` that was bound at issuance. This change
does not yet implement parent-to-child capability attenuation or delegation
depth/budget enforcement; those remain separate requirements and must not be
inferred from task binding alone.


### Mandatory canonical task identity for capability-protected orchestration

When a Runtime-bound Orchestrator has an AgentCapabilityService configured,
execution now requires a normalized, non-empty `task_id`. That exact task
identifier is passed to capability verification both before execution and
at cooperative authorization checkpoints. Task-scoped tokens cannot be
used with a missing task identity or replayed against another task.

This is a task-binding guarantee, not parent-child delegation. It does not
by itself attenuate permissions, enforce delegation depth or resource budgets,
or propagate parent revocation to descendants. Those controls remain future
work and must be implemented through trusted Runtime/SAEL enforcement.


Compatibility clarification: capability tokens issued without a task scope remain
usable only through the legacy unscoped API path and do not acquire a task scope
implicitly. A task-scoped token must be presented with its exact canonical
`task_id`; omitting or changing that identifier is rejected by capability
verification. Runtime deployments that require per-task isolation should issue
only task-scoped tokens and require callers to provide task IDs.


### Runtime-bound orchestration requires task-scoped capabilities

When an `AgentCapabilityService` is bound to a Runtime Orchestrator,
`execute_pipeline()` requires a canonical non-empty `task_id`. Capability
tokens for this execution boundary must be issued with that exact task ID;
legacy unscoped tokens are not accepted for Runtime-bound pipeline execution.
The task ID is verified before the agent is invoked and again at cooperative
authorization checkpoints. This closes the unscoped-token compatibility path
at the Runtime execution boundary without removing legacy token support from
the lower-level authority API.

This is not parent-child delegation. Capability attenuation, delegation depth,
per-child budgets, and transitive descendant revocation remain separate
implementation requirements.


## Parent–Child Agent delegation — security design gate

The current Runtime-bound capability path is a **single-Agent, single-task
execution grant**, not yet a Parent–Child delegation system. The audit of
`ENGINEERING/CORE/IMPLEMENTATION/agent_capability.py`,
`agent_capability_service.py`, and the Runtime-bound Orchestrator confirms:

- Capability tokens are HMAC-authenticated and bind the authenticated
  Principal, canonical Agent ID, action, resource, expiry, and (version 2)
  exact task ID.
- The Orchestrator requires a normalized non-empty task ID whenever its
  Runtime-bound capability service is active. The same token/task scope is
  checked again at the cooperative authorization checkpoint.
- Every capability use revalidates the live Runtime session and current
  Kernel SAEL decision.
- The token schema has no parent Agent ID, child Agent ID, delegation lineage,
  delegation depth, inherited budget, or parent-expiry constraint.
- The capability service has no durable per-delegation revocation record or
  descendant-revocation traversal. Short token lifetime and live SAEL checks
  are useful controls, but they are not equivalent to transitive delegation
  revocation.
- The separate `ENGINEERING/AGENTS/CORE/agent_identity.py` and
  `agent_capability.py` files describe Agent identity and abstract abilities;
  neither is a cryptographic delegation authority. Do not overload abstract
  capability metadata as an authorization token.

Therefore, **do not treat child-agent creation or delegation as authorized
merely because a parent Agent possesses an execution token**. Until the
following contract is implemented and tested, Runtime-bound child creation
must remain denied by default.

### Required delegation contract

1. **Trusted parent identity:** resolve the parent from the Runtime's
   registered Agent instance and canonical `AgentIdentity.uid`; never accept
   parent identity from Agent-controlled task payloads.
2. **Unique child identity:** child identity must be newly registered by the
   trusted Agent registry. A child cannot claim an existing Agent ID or
   replace the registered implementation.
3. **Cryptographic lineage:** the signed child grant must bind the parent
   grant ID, parent Agent ID, child Agent ID, Principal, task ID, action set,
   resource set, issuance time, and expiry. The signing authority remains
   Runtime/control-plane owned.
4. **Permission attenuation:** child actions/resources must be strict subsets
   of the parent's effective grant. Wildcards, normalization tricks, duplicate
   scopes, and privilege widening must be rejected. The child cannot delegate
   further unless the parent grant explicitly carries that authority.
5. **Bounded depth and lifetime:** enforce a configured maximum delegation
   depth; child expiry must not exceed parent expiry. Validate trusted clock
   values and reject malformed or non-canonical lineage.
6. **Resource budgets:** compute, tool calls, wall-clock time, and spend must
   be bounded by a child budget no greater than the parent's remaining budget.
   Reservations and consumption need durable, concurrency-safe accounting;
   a caller-provided counter is not authoritative.
7. **Durable revocation:** persist grant lineage and revocation state. Revoking
   a parent must atomically make all descendants unusable at the authorization
   boundary. A stale cache or disconnected worker must fail closed when it
   cannot establish current revocation state.
8. **Live authorization and ethics:** every child creation, delegation, and
   privileged child action must pass current SAEL policy. Existing deterministic
   ethical deny rules remain non-overridable; high-impact delegation requires
   explicit trusted human approval and durable audit.
9. **Auditable lifecycle:** record grant, attenuation, use, budget reservation/
   consumption, denial, expiry, approval, and revocation with immutable IDs,
   parent/child lineage, policy decision, and timestamps. Audit failure must
   not silently turn a denied operation into an allowed one.
10. **Fail-safe supervision:** provide a Runtime-level stop/revoke operation
    that blocks new work and cooperative checkpoints. Document that in-process
    Python code cannot be forcibly interrupted safely and that external side
    effects cannot be rolled back merely by revoking a token.

### Implementation order

Build this inside the existing Runtime-owned capability authority/service,
rather than introducing a second competing signer:

1. Define and strictly validate a versioned delegation-grant schema.
2. Add attenuation, parent-expiry, and maximum-depth verification with
   adversarial unit tests.
3. Add a durable grant/lineage/revocation ledger and atomic descendant
   revocation tests.
4. Add concurrency-safe budget reservations and exhaustion tests.
5. Integrate child registration and grant issuance through trusted Runtime
   bootstrap, with SAEL and human-approval checks.
6. Add end-to-end tests for cross-parent replay, child identity substitution,
   scope widening, depth overflow, expired parent, revoked ancestor,
   concurrent budget spending, audit-store failure, and emergency stop.

**Verification status:** this section records an architecture audit and a
design gate; it does not claim that Parent–Child delegation, budget accounting,
or transitive revocation has been implemented. The current passing CI run
covers the Runtime task-scoped capability gate only.


## Delegation grant schema — first implementation increment

`ENGINEERING/CORE/IMPLEMENTATION/agent_delegation_grant.py` now defines an
immutable, version-1 `AgentDelegationGrant` data contract and a pure
`validate_child_grant()` attenuation check. It validates canonical grant,
Principal, Agent, and task identifiers; exact non-wildcard action/resource
scopes; unique scopes; parent-grant and parent-Agent lineage; Principal/task
continuity; depth bounds; parent delegation permission; and child issuance/
expiry containment within the parent grant.

Adversarial unit tests are in
`ENGINEERING/CORE/IMPLEMENTATION/test_agent_delegation_grant.py`. They cover
valid attenuation, lineage substitution, Principal/task substitution,
permission/resource widening, depth overflow, parent delegation denial,
expiry extension, non-canonical scopes, duplicate scopes, and immutability.

**Security boundary:** this is deliberately a schema/validation primitive,
not an authorization credential or a complete Delegation Engine. It does not
sign or verify grants, resolve trusted registered Agent instances, persist
lineage, revoke descendants, reserve budgets, call SAEL, or obtain human
approval. Do not issue or execute child grants from this module alone.
Those functions must be integrated through the existing Runtime-owned
capability authority and durable stores. CI verification is pending until the
workflow for the test commit completes.


### Delegation schema hardening — identity and terminal depth

The schema validator now rejects a child grant that reuses the parent's grant
ID or Agent ID. A grant at the configured maximum depth cannot itself carry
further delegation authority. Regression cases cover both identity collisions
and a terminal-depth grant attempting to delegate again.

These are structural checks only. Trusted Runtime registration must still
guarantee that a new child Agent ID maps to a newly enrolled implementation;
the schema cannot prove that fact on its own.


### Durable delegation lineage and subtree revocation — initial implementation

The new `ENGINEERING/CORE/IMPLEMENTATION/agent_delegation_registry.py`
adds `SQLiteAgentDelegationRegistry`. It persists root/child grant lineage,
checks that a parent is active before registering a child, applies the
existing pure attenuation validator inside a SQLite write transaction, and
resolves a grant only when the grant and every ancestor remain active.
`revoke_subtree()` atomically marks a selected grant and all descendants
revoked. Grant registration and revocation append hash-chained audit events;
audit verification runs before registry reads and writes, and database
triggers reject audit updates/deletes.

Tests are in
`ENGINEERING/CORE/IMPLEMENTATION/test_agent_delegation_registry.py`, covering
restart persistence, permission widening, inactive parents, child/grandchild
revocation, root revocation, audit append-only behavior, and tamper fail-closed
behavior.

**Important integration boundary:** the registry accepts validated grant
objects but does not verify cryptographic signatures, authenticate registered
Agent implementations, call SAEL, enforce human approval, or provide
concurrency-safe compute/tool/spend budgets. It is not yet wired into
`AgentCapabilityService` or Orchestrator execution. Runtime integration must
perform signature verification and live authorization before registration,
and must call `resolve_active()` at the authorization boundary before any
child-grant use. External workers must not rely on stale cached status.


### Runtime signing and enforcement integration — first vertical slice

The Runtime-owned `AgentCapabilityAuthority` now signs delegation grants with
HMAC-SHA256 using a dedicated domain-separation prefix, separate from ordinary
capability-token signatures. Verification checks the signature, canonical
JSON representation, schema, trusted-clock validity, and configured maximum
grant lifetime.

`AgentCapabilityService` accepts an optional durable delegation registry.
When configured, `verify_for_use()` fails closed unless the caller supplies a
signed delegation token and task ID; it then verifies the ordinary scoped
capability, verifies the delegation signature, resolves the grant and all
ancestors from durable storage, checks Principal/Agent/task/action/resource
scope, and rechecks the live Runtime session and SAEL. Root/child registration
also verifies signed grants and performs a live `agent.delegate` SAEL check.

Integration regression tests are in
`ENGINEERING/CORE/IMPLEMENTATION/test_agent_delegation_service_integration.py`.
They cover signed root/child registration, authorized child use, ancestor
revocation blocking later use, legacy verification bypass denial, and
tampered grant signatures.

**Remaining security work:** bind each grant's child ID to a newly enrolled
trusted Agent implementation in the Runtime Agent registry; obtain trusted
human approval for sensitive delegation; add durable concurrency-safe
compute/tool/time/spend budgets; integrate emergency stop; and add a full
Orchestrator end-to-end test. Existing AgentCapabilityService deployments
without a delegation registry retain their legacy non-delegated behavior.
This vertical slice does not claim those remaining controls are complete.


### Trusted Agent implementation binding

The existing `OrchestrationRegistry` now exposes
`assert_registered(name, agent)`, which requires both a canonical Agent ID
and object-identity equality with the exact instance currently enrolled.
Unregistered Agents, ID-spoofing replacement objects, and unregistered
post-removal instances are rejected.

When `AgentCapabilityService` is configured with durable delegation and a
trusted Agent registry, `assert_registered_agent(agent)` resolves
`agent.identity.uid` and checks the exact object against that registry.
The Orchestrator invokes this check before delegated execution and again at
its authorization cancellation checkpoint. This binds delegated execution
to the Runtime-enrolled object rather than a caller-supplied ID alone.

Tests: `ENGINEERING/AGENTS/ORCHESTRATION/test_orchestration_registry_trust.py`.

This is an in-process object-identity binding, not remote attestation or a
cryptographic measurement of executable code. A deployment that needs
cross-process Agent identity must add signed workload identity/attestation
and trusted registry synchronization. The Runtime must pass the same
trusted registry instance into AgentCapabilityService; without it, delegated
execution fails closed.


### Orchestrator delegated-token propagation

The Orchestrator now accepts an optional `delegation_token` alongside the
normal capability token and task ID. In delegation-enabled Runtime mode it
fails closed when the signed delegation token is absent, and passes the same
token into the capability service at initial execution authorization and at
each cooperative authorization checkpoint. The service verifies the grant's
signature, exact Agent/Principal/task/action/resource scope, durable ancestor
status, and live SAEL policy on each checkpoint.

Sensitive delegation registration now accepts an approval reference and
forwards it to the SecurityManager's injected ApprovalProvider. Since
`agent.delegate` is classified as high-impact, registration is denied if a
trusted provider cannot validate that reference. This does not create an
approval UI or issue approval credentials; those remain responsibilities of
the trusted human-approval control plane.

Regression tests:
`test_orchestrator_authorization.py` covers token propagation through the
initial gate and execution checkpoints, and denial when the grant is omitted.



### Durable Agent resource budget ledger — initial increment

`ENGINEERING/CORE/IMPLEMENTATION/agent_budget_ledger.py` adds an SQLite-backed
budget ledger for integer compute units, tool calls, API calls, and spend
microunits. Child allocations reserve capacity atomically from the parent's
remaining unallocated budget under `BEGIN IMMEDIATE`; parent consumption
cannot consume capacity already reserved for descendants. Consumption and
reservations are durable across restart and recorded in an append-only,
hash-chained audit table. Audit verification is required before reads/writes.

Adversarial tests in `test_agent_budget_ledger.py` cover child allocation,
exhaustion, parent-reservation protection, concurrent oversubscription,
restart persistence, invalid values, and append-only audit behavior.

**Integration boundary:** this is an accounting primitive, not a grant
signature verifier, SAEL decision, approval provider, or emergency-stop
mechanism. Trusted Runtime code must authenticate the grant and current
lineage and obtain authorization before calling it. The current increment
uses caller-supplied integer units; a trusted metering adapter must convert
actual runtime/provider usage into these units before this ledger can enforce
real compute, time, API, or monetary consumption. No wall-clock/process
preemption is claimed.


### Budget ledger adversarial regression hardening

The budget ledger regression suite additionally verifies that a parent cannot
consume capacity reserved for a child after partial parent consumption, and
that hash-chain tampering is detected even if a database administrator
bypasses the append-only triggers. The audit hash chain is tamper-evident,
not a keyed signature or external immutable log; privileged database/file
access remains in the threat model and requires separate storage hardening.


### Budget subtree revocation

The SQLite budget ledger now exposes `revoke_subtree(grant_id=...)`, which
atomically marks the selected grant and all descendants revoked in one
transaction and records a hash-chained audit event. Subsequent budget
consumption and snapshots fail closed because lineage checks reject revoked
ancestors. This is budget-ledger revocation only: it does not by itself stop
already-running Python/native code or external processes. Runtime cancellation
and executor-level termination remain separate integration requirements.


### Cooperative Emergency Stop Controller — initial increment

`emergency_stop_controller.py` adds a process-local controller that requires
separate trusted authorization callbacks for stop and resume. It can cancel
one registered orchestration or all currently registered contexts, denies
unknown contexts, and records in-memory stop/resume events. Resume deliberately
does not clear a cancelled token: recovery requires a fresh orchestration
context and fresh authorization.

This is a cooperative cancellation primitive, not a durable control plane,
descendant budget revocation bridge, OS process terminator, or guarantee that
uncooperative/native code stops immediately. Those require Runtime integration,
durable signed audit, and executor-specific cancellation adapters.


### Orchestrator Emergency Stop enforcement

The Orchestrator can now receive an EmergencyStopController, register its
OrchestrationContext, and check controller state before execution authorization
and again at every cooperative authorization checkpoint. The Runtime factory
passes through a controller only when the trusted Runtime context exposes one.
Regression tests verify a pre-execution stop prevents Agent execution and a
stop requested during Agent execution is detected by the post-execution
checkpoint. This remains cooperative: an Agent blocked indefinitely inside
non-cooperative code cannot be forcibly interrupted by this hook.


### Emergency Stop ↔ Budget Ledger integration

The EmergencyStopController can optionally receive the SQLite Agent budget
ledger. Runtime registration may bind an orchestration ID to one immutable
budget grant ID. An authorized stop first signals cooperative cancellation,
then requests atomic revocation of the registered grant and all descendants.
If budget revocation fails, cancellation remains active and the controller
raises an explicit error rather than claiming full revocation. The Orchestrator
accepts a Runtime-provided `agent_budget_grant_id` and passes it to controller
registration.

This is not yet a distributed atomic transaction across cancellation and the
SQLite ledger. A process crash between the two operations, missing grant
binding, or ledger outage requires durable reconciliation. Runtime bootstrap
must ensure the supplied grant ID is trusted and belongs to the orchestration.


### CI regression follow-up — Emergency Stop checkpoint test

The first integration workflow for commit `48c7a236` failed one assertion in
the in-flight-stop test: the test Agent override did not set its inherited
`executed` flag, so the assertion did not measure whether the executor had
actually been entered. The test fixture now sets that flag when its overridden
`execute()` begins, then requests Stop; the Orchestrator must detect the Stop
at its post-execution checkpoint. This corrects the test fixture, not the
cancellation implementation. The follow-up commit's CI result must be checked
before treating the regression as resolved.


### Durable Emergency Stop state and restart enforcement

`durable_emergency_stop.py` introduces a SQLite-backed stop-state store with
an append-only event journal, a SHA-256 hash chain, and tamper verification.
The EmergencyStopController optionally consumes this store: registration
checks persisted global/local stop state, and every execution checkpoint
denies work when the store reports a stop or is unavailable. Authorized
resume is persisted before in-memory state is cleared. Regression coverage
includes restart persistence, journal tampering, append-only enforcement, and
fail-closed database failure.

The journal is tamper-evident, not cryptographically authenticated against a
privileged database attacker. Production deployment still needs OS-level
database protection, externally anchored signatures/backups, and a durable
reconciliation process for crashes between stop persistence and budget
revocation.


### Durable Emergency Stop transactional outbox and reconciliation

The SQLite Emergency Stop store now records pending budget revocations in the
same transaction as the durable STOP state and hash-chained STOP event.
The controller supplies the registered budget grant IDs when persisting a
stop. A crash after that commit cannot lose the revocation request.

`EmergencyStopReconciler` replays pending outbox rows against the budget
ledger's idempotent `revoke_subtree()`, marks successful work completed, and
retains failures with attempt/error details for later retry. Tests cover
restart replay, subtree revocation, transient ledger failure/retry, and
atomic stop-plus-outbox persistence.

Operational requirement: invoke reconciliation during trusted Runtime
startup before enabling any Agent execution. The reconciler is not yet wired
into the deployment recovery daemon; until that wiring and CI verification
are complete, this is an implemented library primitive, not an asserted
production startup guarantee.

### Protected Runtime bootstrap — mandatory Emergency Stop reconciliation

`ProtectedRuntimeBootstrapProvider` accepts the durable Emergency Stop store
and Agent Budget Ledger as a paired dependency. Before requesting an
authentication assertion or creating a new Runtime session, it runs the
Emergency Stop revocation reconciler. Any failed or still-pending revocation
blocks bootstrap. A persisted global stop also blocks Runtime bootstrap;
scoped stops remain enforced at the Orchestration Controller boundary.
Regression tests assert reconciliation-before-authentication, pending work
completion, global-stop denial, and paired dependency validation.

Deployment wiring must supply the actual durable store and budget ledger.
If these optional dependencies are omitted, this provider does not claim
Emergency Stop startup enforcement; production protected deployments must
make them mandatory through their trusted factory configuration.


## Durable Emergency Stop journal hardening

The SQLite Emergency Stop journal permits only the single blank-digest to
final-digest transition required to finalize a newly inserted event. All
subsequent updates and all deletes are rejected by database triggers. This
preserves append-only semantics without blocking the journal's own atomic
event creation.

Repeated STOP operations requeue a previously completed budget revocation
when the same grant is still in scope. This is intentional: a later STOP is
a fresh revocation request and must not inherit a stale completed outbox
status. Reconciliation remains idempotent at the Budget Ledger boundary.

The journal uses an unkeyed hash chain. It detects ordinary record changes,
but a privileged database writer can still rewrite the chain; production
deployments need an independently protected signing key and external audit
checkpoint. Emergency Stop and Budget Ledger are still separate stores, so
their combined state is recovered through the durable outbox rather than a
cross-database atomic transaction.


## Mandatory Emergency Stop production bootstrap profile

`ProtectedRuntimeBootstrapProvider` accepts
`require_emergency_stop=True` as an explicit production profile. When enabled,
construction fails unless both a durable Emergency Stop store and the Agent
Budget Ledger are supplied. Supplying only one dependency remains invalid.
Deployments that do not enable this flag retain the prior compatibility
behavior; therefore production composition must explicitly select this profile.

This gate verifies dependency presence and required interfaces. It does not
prove that a deployment selected a genuinely durable database, protected its
filesystem, or supplied independently authenticated audit keys. Those remain
deployment controls and require operational verification.


## Signed Emergency Stop audit checkpoints

The Emergency Stop hash-chain prefix can now be committed into a portable RuntimeAuditCheckpoint and signed with a deployment-owned Ed25519 key. Verification resolves the key ID and version through the root-authorized AuditSigningKeyRegistry, enforcing the registered validity window and revocation lifecycle. Tests cover successful verification, altered checkpoint payload rejection, and unknown signing-key rejection.

This is a signed checkpoint primitive, not yet automatic BootManager enforcement. Production must keep the signing private key outside the journal database and persist each checkpoint in an independently protected monotonic checkpoint store; a checkpoint stored only beside the SQLite journal does not prevent rollback. The key registry trust root and timestamp policy must also be provisioned by deployment controls.


## Monotonic Emergency Stop checkpoint persistence

`SQLiteRuntimeAuditCheckpointStore` stores signed `RuntimeAuditCheckpoint` records in a database separate from the Emergency Stop journal. It enforces sequential checkpoint numbers, previous-checkpoint hash linkage, non-decreasing event counts, and immutable rows. `verify_integrity()` checks the stored sequence and hash linkage. The store is a local monotonicity control only: an attacker able to roll back or replace both SQLite databases can roll both histories back. Production anti-rollback requires an independent remote/WORM/TPM-backed anchor. Checkpoint creation and signature verification are separate operations; callers must verify with the root-authorized audit key registry before accepting or persisting a checkpoint.


## Verified checkpoint acceptance

`accept_emergency_stop_checkpoint()` is the guarded persistence path: it verifies the checkpoint signature against the root-authorized audit key registry, verifies the local checkpoint-store sequence/hash chain, checks the signed event count and hash against the corresponding prefix of the current verified Emergency Stop journal, and only then persists the checkpoint. Tests cover successful acceptance and rejection when the journal prefix no longer matches. This is not yet wired into BootManager startup and the SQLite checkpoint store is not a remote anti-rollback anchor.


## BootManager signed Emergency Stop checkpoint gate

When `require_emergency_stop=True`, BootManager now requires an independently configured checkpoint store and audit key registry in addition to the durable Emergency Stop journal and Agent Budget Ledger. Before Runtime construction it verifies the checkpoint-store integrity, requires a latest checkpoint, verifies its registered Ed25519 signature/key lifecycle, and checks that its event count and chain hash exactly cover the current verified Emergency Stop journal. Missing, stale, mismatched, or unverifiable checkpoints deny protected boot. This gate is opt-in for compatibility and does not yet provide remote anti-rollback protection; deployment must anchor checkpoint heads outside both local SQLite databases.


## Hierarchical Emergency Stop propagation

EmergencyStopController can now bind orchestration contexts to the existing SQLiteAgentDelegationRegistry lineage. Child registration requires an active child grant whose parent_grant_id matches the registered parent context's grant and whose child_agent_id matches the registered Agent identity. Parent STOP walks the registered orchestration descendants, marks each context cancelled before external revocation work, persists per-context stop records, revokes the parent delegation subtree, and revokes registered budget subtrees. New child registration checks persisted stop state on its ancestors. This is cooperative cancellation: arbitrary native code or detached external processes require their own execution supervisors and must not be represented as stopped merely because a token was set. A durable-store or revocation failure raises EmergencyStopError after local cancellation; operators must reconcile partial durable state before resuming.


## Global STOP and live ancestor authorization checks

Global STOP now attempts delegation-subtree revocation for every registered independent root grant, rather than stopping after a single root. At each orchestration execution checkpoint, the controller checks the local context and every registered ancestor for cancellation/STOP state, checks durable STOP state for each lineage scope, and re-resolves every lineage delegation grant as active. Any missing, revoked, or unverifiable grant fails closed.

The controller's hierarchy is still process-local: this check does not by itself reconstruct orchestration ancestry after a process restart. Durable STOP records and the delegation registry remain authoritative inputs, and Runtime must rebuild trusted orchestration lineage before allowing work. Cooperative cancellation also does not forcibly terminate detached processes or non-cooperative native execution.

Regression coverage includes global cancellation of multiple independent root contexts and revocation of all corresponding root delegation subtrees.


## Restart-safe orchestration lineage (initial implementation)

The existing SQLite Agent Delegation Registry now stores immutable orchestration bindings: orchestration ID, Agent ID, grant ID, parent orchestration ID, and optional budget grant ID. Registration binds an orchestration only after the grant is active and its Agent/Parent grant relationship is checked. An existing orchestration ID cannot be rebound to different identity or authority.

EmergencyStopController.restore_orchestration_bindings(context_factory=...) rebuilds fresh contexts in parent-before-child order. It revalidates each grant against the durable delegation registry before context creation and runs the normal registration/checkpoint path. Missing, cyclic, revoked, or unverifiable lineage fails closed; contexts created during a failed restore attempt are cooperatively cancelled. The factory must preserve each persisted orchestration ID. Restoration does not resume old tasks, restore old cancellation tokens, or authorize execution by itself.

This is an initial durable lineage mechanism, not a complete process supervisor. The orchestration binding table is a trusted Runtime registry input, not a cryptographic credential; grant signatures, live SAEL decisions, session validity, and resource/budget enforcement remain separate mandatory checks. Crash-recovery policy for partially completed external side effects and non-cooperative process termination remains future work. Do not expose this restore API directly to untrusted Agents.


### Fresh authorization on restart recovery

Restart restoration now requires a trusted `authorize_restore` callback. For every persisted orchestration, Runtime must make a new authorization decision with action `restore_orchestration`, the orchestration/Agent/grant identities, and a recovery reason. A historical active delegation grant is necessary but not sufficient. Denial or callback failure aborts restoration fail-closed; no context for the denied orchestration is created, and any contexts created earlier in the same restore attempt are cooperatively cancelled. The callback must be wired to the live SAEL/Runtime authorization path and must not be replaced by an unconditional allow callback in production. Restored contexts are fresh and remain non-executing until ordinary per-action authorization and budget checks succeed.


### Atomic in-memory rollback for failed recovery

A restart recovery attempt is treated as one in-memory registration transaction. If any descendant grant validation, fresh authorization, context creation, or final running checkpoint fails, every context created by that attempt is cooperatively cancelled and its in-memory context, parent/child links, Agent identity, delegation/budget grant maps, and local stop marker are removed in reverse restoration order. This prevents a partially restored Parent from remaining registered after a Child denial and permits a clean retry. Durable orchestration bindings are retained as historical lineage; rollback does not reactivate revoked grants, clear durable STOP state, or resume prior work.


## Runtime budget authority at orchestration checkpoints

An orchestration may bind a budget grant only when a trusted budget ledger is configured and `snapshot(grant_id=...)` verifies that grant and its ancestor lineage as active. `assert_running()` now rechecks each registered budget grant in the orchestration ancestry; an unavailable ledger, revoked grant, revoked ancestor, or audit-integrity error denies execution. `consume_budget(orchestration_id, amount)` first passes the full running/STOP/delegation/budget checkpoint and then atomically charges the bound grant through the SQLite ledger. Budget exhaustion or ledger failure is converted to an execution-denial error.

This adds a controller-level budget gate; it does not yet make it impossible for arbitrary code holding a raw tool/provider handle to bypass the controller. Production Runtime must route every billable/tool/API/compute action through one trusted executor adapter that calls `assert_running`, live SAEL authorization, and `consume_budget` immediately before the side effect. Budget grants must be freshly issued for recovery; old budget identifiers must not be rebound as a substitute for a new allocation. Provider-side spend reconciliation and idempotency for uncertain external outcomes remain separate work.

## Unified Secure Agent Executor (initial implementation)

secure_agent_executor.py adds a Runtime-owned adapter that composes the existing Kernel SecurityManager (SAEL authorization), EmergencyStopController (STOP/delegation/budget checkpoint), and SQLite budget accounting before invoking a trusted operation callable. It records an execution ID, orchestration/principal identity, action/resource and request digest in a SQLite journal. The primary key rejects duplicate IDs; reusing an ID with a different request fingerprint is rejected as a collision. A denied gate is journaled as denied.

If an operation raises after invocation, its outcome is recorded as uncertain, because an external side effect may already have occurred. Such IDs are never automatically replayed. Provider-specific idempotency keys, status reconciliation, durable tamper-evident journal anchoring, and crash recovery remain required before distributed/production use.

Trust boundary: only trusted Runtime infrastructure may construct this executor, supply a verified Principal, and pass a fixed operation callable that closes over the intended tool/provider. Never expose the raw executor, journal path, SecurityManager, budget ledger, or arbitrary operation callback to an Agent. The implementation is a single-process adapter, not a sandbox or a proof that every Runtime tool/provider path is routed through it. Full enforcement requires migrating all invocation entry points and testing that raw handles cannot escape.

Focused tests: python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_secure_agent_executor.
## Trusted Runtime Operation Gateway

runtime_execution_gateway.py adds a bootstrap-owned capability registry above SecureAgentExecutor. Runtime bootstrap registers fixed operation IDs with canonical SAEL action/resource identifiers, fixed resource budgets, and trusted handler callables, then seals the registry. Agent-facing execute requests can select only a registered operation ID and provide canonical JSON arguments; they cannot supply a Python callable, alter the action/resource/budget, or mutate the catalog after sealing. Arguments are fingerprinted into the SecureAgentExecutor replay journal.

Tests cover registered capability execution, unknown operation denial, immutable sealed registry, and rejection of non-JSON arguments. The gateway is an integration primitive, not yet proof that all existing Runtime tool/provider entry points use it. Production rollout must route every invocation path through this gateway and prevent Agents from obtaining raw provider handles, the registration API, or the underlying SecureAgentExecutor. The executor journal and budget ledger are separate SQLite transactions; crash-safe reconciliation of a charged budget with an uncertain provider side effect remains required.

Focused tests: python -m unittest -v ENGINEERING.AGENTS.ORCHESTRATION.test_runtime_execution_gateway.
## Execution journal canonicalization hardening

SecureAgentExecutor no longer uses Python str()/repr()-style fallback serialization for request or result digests. Fingerprints must be strict canonical JSON values (NaN/Infinity and opaque objects rejected). A non-canonical request is rejected before the execution ID is claimed or any side effect occurs. If an invoked operation returns a non-canonical result, its journal status is set to uncertain and the execution ID remains non-replayable, because the side effect has already occurred but its result cannot be safely fingerprinted.

CI audit note: the previously inspected workflow job summaries for runs 2498 and 2499 did not list the two newly added focused test modules by name. Their overall workflow success must not be treated as proof those tests executed. Add explicit workflow steps for test_secure_agent_executor.py and test_runtime_execution_gateway.py, then verify the named steps and results in a subsequent run.
## Secure Executor budget-ledger identity binding

Security review found that SecureAgentExecutor previously checked only that its supplied budget ledger exposed expected methods. EmergencyStopController.consume_budget() actually charges the controller's own ledger, so passing a different ledger to SecureAgentExecutor could make the constructor appear valid while the executor's declared ledger and the charged ledger diverged.

EmergencyStopController now exposes is_bound_to_budget_ledger(), an identity check for trusted bootstrap wiring. SecureAgentExecutor requires the exact same ledger instance to be bound to the controller and requires the expected consume()/snapshot() interface. A regression test proves that a separately initialized ledger is rejected at construction.

This is an in-process dependency-wiring invariant; it does not establish isolation against hostile code already executing inside the Python process. Runtime bootstrap still must keep the controller, ledger and executor handles private to trusted infrastructure.

## Runtime Invocation Envelope: security regression coverage

The Runtime capability boundary issues opaque, one-use invocation envelopes bound to the registered Agent object, task, orchestration, Principal, Runtime session, operation, canonical argument digest, and capability resource. The Gateway must consume the exact issued envelope immediately before dispatch.

Regression coverage in `ENGINEERING/CORE/IMPLEMENTATION/test_agent_capability_service.py` exercises:

- **Replay rejection:** a consumed envelope cannot be consumed again.
- **Runtime session revocation:** a session revoked after envelope issuance blocks consumption.
- **Concurrent consumption:** two simultaneous consumers of the same envelope must produce exactly one winner.
- **Durable delegation revocation:** revoking the signed grant in `SQLiteAgentDelegationRegistry` after envelope issuance must cause consumption to fail closed.

These are automated regression tests, not a claim of formal verification or proof against every concurrency/interleaving scenario. CI status must be checked for the exact commit before marking the tests passed. The current persistence implementation for delegation is SQLite; this documentation does not imply PostgreSQL-backed delegation storage.
