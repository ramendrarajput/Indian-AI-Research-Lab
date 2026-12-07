# PROJECT BRAHMA — CORE IMPLEMENTATION

> *"Architecture defines what the system is. Implementation transforms architecture into reality."*

---

# Purpose

The **CORE/IMPLEMENTATION** layer is responsible for converting the constitutional architecture of Project BRAHMA into executable software.

Unlike previous documentation layers, this layer is **code-oriented**.

It bridges the gap between:

```text
Architecture

↓

Implementation

↓

Executable Runtime
```

The objective is no longer to define concepts, but to describe how those concepts are implemented.

---

# Position inside Project BRAHMA

```text
Project BRAHMA

│

├── Documentation

│

├── Core Constitution

│

├── Runtime Specification

│

├── Contracts

│

├── Interfaces

│

└── Implementation

↓

Executable Runtime
```

Implementation is the first layer where documentation and source code evolve together.

---

# Philosophy

Project BRAHMA follows an **Architecture-First Development Model**.

The order is always:

```text
Vision

↓

Architecture

↓

Contracts

↓

Interfaces

↓

Implementation

↓

Testing

↓

Production
```

Implementation must never redefine architecture.

Architecture always remains the source of truth.

---

# Goals

The Implementation layer exists to:

* transform architecture into executable components,
* define construction order,
* describe initialization logic,
* describe object creation,
* define dependency resolution,
* explain Runtime assembly,
* guide developers implementing the Core Runtime.

---

# Scope

This folder documents only the implementation of the Core Runtime.

It does **not** describe:

* business logic,
* AI reasoning,
* workflows,
* plugins,
* applications,
* user interfaces.

Its responsibility ends once a functioning Runtime exists.

---

# Guiding Principles

Every implementation must satisfy the following principles.

## Architecture First

Implementation follows architecture.

Never the reverse.

---

## Contract Driven

Every implementation satisfies previously defined contracts.

No implementation bypasses official interfaces.

---

## Replaceable Components

Every Runtime component should be replaceable without affecting the rest of the Runtime.

---

## Dependency Injection

Object creation must remain centralized.

Components never instantiate one another directly.

---

## Deterministic Startup

The Runtime must start the same way every time.

---

## Graceful Shutdown

Every allocated resource must eventually be released.

---

## Observability

Every implementation should expose:

* logs,
* metrics,
* tracing,
* lifecycle events.

---

## Testability

Every implementation should support isolated testing.

Hidden dependencies should not exist.

---

# Folder Structure

```text
IMPLEMENTATION/

README.md

01_IMPLEMENTATION_PHILOSOPHY.md

02_BOOTSTRAPPER.md

03_RUNTIME_FACTORY.md

04_CONTAINER_BUILDER.md

05_OBJECT_FACTORY.md

06_DEPENDENCY_RESOLVER.md

07_SERVICE_LOADER.md

08_AGENT_LOADER.md

09_PROVIDER_LOADER.md

10_WORKFLOW_LOADER.md

11_PLUGIN_LOADER.md

12_EVENT_INITIALIZER.md

13_MEMORY_INITIALIZER.md

14_CONFIGURATION_LOADER.md

15_RUNTIME_BUILDER.md

16_RUNTIME_LAUNCHER.md

17_RUNTIME_TERMINATOR.md

security_manager.py

test_security_manager.py
```

Each document corresponds to one implementation responsibility.

---

# Development Workflow

Unlike previous folders, development inside **IMPLEMENTATION** follows a different workflow.

```text
Architecture

↓

Implementation Document

↓

Python Code

↓

Tests

↓

Validation

↓

Integration
```

Documentation and implementation evolve together.

The initial Security & Authority Enforcement implementation is provided by `security_manager.py`. Its unit tests are in `test_security_manager.py`. The RuntimeBuilder constructs it and StartupSequence initializes it before the Event Bus and Memory. The implementation is deny-by-default and is not production-complete: trusted authentication, durable audit, approval verification integration, secret storage, and complete protected-subsystem enforcement remain future work. See [Kernel Security & Authority Enforcement](../KERNEL/18_SECURITY_AUTHORITY_ENFORCEMENT.md).

---

# Relationship with Source Code

Every implementation document should eventually correspond to one or more Python modules.

Example:

```text
Document

↓

03_RUNTIME_FACTORY.md

↓

Source

runtime_factory.py
```

The implementation documentation explains *why*.

The source code explains *how*.

---

# Expected Output

Completion of this folder should produce the first executable version of the BRAHMA Runtime.

Initially, this Runtime should include:

* Kernel
* Runtime
* Dependency Injection Container
* Registry
* Event Bus
* Memory Manager
* Service Manager
* Lifecycle Manager
* Security & Authority Enforcement Layer

Later phases will introduce:

* Agents
* Workflows
* Providers
* AI Models
* Distributed Runtime

---

# Long-Term Vision

The Implementation layer is not intended to produce a prototype.

It is intended to build the permanent execution foundation of Project BRAHMA.

Future technologies—including new AI models, distributed systems, robotics, or quantum computing—should integrate without requiring changes to the constitutional Core.

---

# Final Principle

Documentation defined the architecture.

Implementation gives that architecture life.

The **CORE/IMPLEMENTATION** layer therefore serves as the bridge between architectural vision and executable reality, ensuring that every line of code remains faithful to the constitutional principles of Project BRAHMA.

---

**Project BRAHMA**

**Core Implementation**

*"Architecture becomes software here."*


---

# RUNTIME MEMORY ACCESS BINDING

`RuntimeContext.bind_memory_access()` is the explicit bootstrap integration for the policy-gated Memory facade.

The caller supplies:
- the Runtime-owned `MemoryEngine`;
- a `Principal` from the Kernel SecurityManager trusted authentication boundary;
- an optional SQLite audit database path.

The binding rejects a non-Principal object, an unauthenticated Principal, a missing SecurityManager, or a SecurityManager whose health is not `healthy`. It constructs authorizer closures bound to the supplied principal and uses the Kernel `SecurityManager.authorize(AuthorizationRequest(...))` decision for `memory.read`, `memory.write`, `memory.update` and `memory.delete`. Read decisions use `SQLiteMemoryReadAuditStore`; update/delete mutation events use `SQLiteMemoryMutationAuditStore`.

The facade is registered as `context.memory_manager` and `context.resolve("memory_access_facade")`. The audit stores are registered as `memory_read_audit_store` and `memory_mutation_audit_store`. The facade exposes `retrieve`, `store_verified`, `update`, `delete` and aggregate `summary`.

**This binding is explicit and opt-in.** The default RuntimeBuilder still leaves `memory_manager` unset and configures SecurityManager with no grants. A real authentication provider and trusted bootstrap policy must be configured before agents receive the facade. No agent should be handed `MemoryEngine`, `LongTermMemory`, or `SQLiteMemoryStorage` directly.

Tests: `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access` and `ENGINEERING.MEMORY.test_memory_access_facade`. The full CI workflow #287 passed all 21 steps, including both suites: https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47532554321.


---

# RUNTIME AUTHORITY JOURNAL BINDING

`RuntimeBuilder.build(session_registry=...)` is the explicit composition
boundary for atomic Runtime recovery. The deployment injects an already
constructed signed-session Registry; the builder validates that it is
file-backed and exposes active-session, Principal-epoch and validated-clock
checks. It then creates the durable `SQLiteTaskStateStore` using the exact
same SQLite file and exposes both stores through `RuntimeContext`.

An optional `authority_database` parameter asserts the expected database
path. It cannot override the Registry's database: a mismatch fails closed.
A database path without a Registry is rejected. The builder does not create
signing keys, issue signed leases, or authenticate Principals; those remain
owned by the deployment's trusted control plane.

`OrchestrationCoordinator.from_runtime_context()` automatically uses the
Runtime-bound task store unless an explicit store is supplied. Runtime-bound
recovery still validates that both stores share the same file-backed database
at the commit boundary.

Regression tests are maintained in
`ENGINEERING/CORE/IMPLEMENTATION/test_runtime_session_registry.py`.


## Signed Runtime Session Lease issuance and bootstrap

Runtime session lease contract version 2 explicitly signs both
`authority_epoch` and `contract_version` in canonical JSON. Version 1 leases
are rejected by the v2 canonicalizer; there is no silent legacy-signature
reinterpretation. Existing SQLite session rows are preserved by the additive
schema migration, but a pre-existing session without a valid v2 lease must not
be re-issued or treated as authenticated merely because its row exists.

`RuntimeSessionLeaseIssuer` is a control-plane helper. It requires an injected
signer implementing `sign(payload)`, a trusted Principal ID supplied only
after upstream authentication, and the Registry's current Principal epoch.
It enforces a configured maximum lifetime and returns the lease plus raw
signature. It never generates or stores a private key.

`RuntimeBuilder.build()` now requires both the signed lease and signature
whenever a Session Registry is injected. It verifies that the lease session ID
matches the Runtime instance ID, registers the lease through the Registry's
signature verifier, and then binds the Task State Store to the same SQLite
file. The deployment passes the same preselected identifier as `session_id` to
RuntimeBuilder; the builder binds it to Runtime metadata before validating
the signed lease. A mismatch fails closed. The coordinator still
requires the caller to supply the authenticated `Principal` object, whose ID
must match the registered lease.

Tests cover v2 epoch-bound issuance, maximum lease lifetime, v1 rejection,
signed-lease registration, and missing lease denial.

## Trusted Principal authentication boundary

The current `Principal` model is an authorization identity, not proof of authentication.
Its `authenticated` flag must not be set from agent input, a Runtime session ID,
or a caller-controlled claim. The trusted deployment boundary must validate an
identity provider response before constructing a Principal.

The authentication integration contract is intentionally provider-neutral:

1. Validate the provider's response using its configured trust material, issuer,
   audience/client, signature or introspection rules, expiry, and nonce/state
   where applicable.
2. Map the validated subject to one canonical, non-empty BRAHMA Principal ID.
   Do not accept a Principal ID supplied separately by an untrusted caller.
3. Construct the authenticated Principal only from validated claims and trusted
   deployment policy. Permissions are assigned by trusted policy, never copied
   from arbitrary identity-provider profile fields.
4. Bind the same canonical Principal ID to the signed Runtime lease and the
   authorization request. A mismatch must fail closed.
5. Record authentication success/failure through a deployment-owned audit sink;
   never log bearer tokens, assertions, private keys, or raw credential material.

No OAuth/OIDC provider adapter or production identity-provider integration is
claimed by this documentation. A future adapter must have tests for invalid
signature/introspection, issuer or audience mismatch, expiry, subject mapping,
permission over-claiming, Principal/lease mismatch, and audit failure. Until then,
the Runtime accepts only a Principal supplied by the trusted bootstrap boundary;
it does not authenticate end users itself.

## Trusted Principal authentication boundary implementation

`authentication_boundary.py` defines a provider-neutral boundary that accepts
opaque authentication input only through an injected trusted authenticator. The
adapter returns a `VerifiedIdentity`; the boundary checks expiry, maps the
verified issuer/subject to a canonical Principal ID, resolves permissions only
through trusted policy, and constructs the authenticated `Principal`.

Authentication audit is fail-closed: a successful identity result is not
returned if its success audit sink fails. Failure audit entries contain only
coarse error type and do not include the assertion or provider exception text.
The boundary does not implement OAuth/OIDC token verification itself; the
deployment adapter remains responsible for signature/introspection, issuer,
audience, nonce/state, and provider trust validation.

Regression tests: `test_authentication_boundary.py`. This provider-neutral
contract is not a production identity-provider integration.

## Authenticated Principal to Runtime lease binding

`TrustedPrincipalBoundary.authenticate_and_issue_lease()` composes the
provider-neutral authentication boundary with an injected trusted lease issuer.
It passes only the authenticated Principal ID and the deployment-selected
Runtime session ID to the issuer, then verifies that the returned lease binds
both exact values and carries non-empty signature bytes. Any mismatch fails
closed. The private signing key and cryptographic verification remain outside
this boundary.

The returned `AuthenticatedRuntimeSession` bundles the Principal, lease, and
signature for the trusted bootstrap caller. RuntimeBuilder must still verify
the signature through its injected Session Registry; this helper does not
register a lease or claim Runtime startup has completed.

Tests: `test_authentication_boundary.py` covers matching Principal/session
binding and lease mismatch rejection. A concrete provider adapter and a full
RuntimeBuilder-to-Coordinator end-to-end test remain outstanding.

## Agent-scoped capability authority

`agent_capability.py` introduces short-lived, HMAC-SHA256 authenticated
capability tokens scoped to one Principal, one Agent ID, one action, and one
resource. The verifier enforces exact scope matching, signature integrity,
strict payload shape/version, trusted-clock validity, expiry, and a configured
maximum lifetime. Signing secrets must be at least 256 bits and remain inside
trusted Runtime/control-plane code.

This token is a constrained delegation artifact, not an authorization decision
by itself. Issuance must follow an explicit allowed Kernel SAEL decision.
Protected operations must continue to check the live Runtime session and
current policy/revocation state; a valid token does not override emergency
stop, Principal revocation, or a later policy denial. Tokens must not be
accepted from arbitrary Agent-generated claims or logged in plaintext.

Focused tests: `test_agent_capability.py` cover exact-scope success, expiry,
cross-Agent and cross-resource replay rejection, tampering, wrong signing key,
and input/lifetime validation.

Current limitation: this first increment supplies the capability primitive
and tests. Runtime issuance/revocation registry, capability consumption by
Agent execution adapters, nonce/replay controls, and process isolation for
untrusted plugins are not yet integrated. Do not claim those controls are
implemented until their enforcement paths and tests exist.

## Runtime-bound Agent capability service

`agent_capability_service.py` connects the HMAC capability primitive to the
trusted Runtime. `AgentCapabilityService.issue()` first checks the live signed
Runtime session and asks the current Kernel SecurityManager for an explicit
allow decision on the exact action/resource. Only then does it mint a token
bound to the Runtime-authenticated Principal and requested Agent ID.

`verify_for_use()` verifies signature, expiry, Principal, Agent, action, and
resource scope, then re-checks the live session and current Kernel policy.
Consequently a session revocation or policy denial after issuance blocks later
use. The service does not expose the signing secret.

`RuntimeContext.bind_agent_capabilities(authority=...)` is the trusted
composition point. It requires an authenticated Principal, a signed Session
Registry, a healthy SecurityManager, and a deployment-injected
`AgentCapabilityAuthority`. It registers the service in RuntimeContext for
trusted execution adapters; it does not hand the authority or secret to Agents.

Tests:
- `test_agent_capability_service.py`: live session, current policy, deny-on-issue,
  deny-after-revocation, and exact-scope checks.
- `test_runtime_agent_capability_binding.py`: trusted Runtime binding and
  missing-session fail-closed behavior.

Remaining integration work: wire `verify_for_use()` into every concrete Agent
execution adapter immediately before dispatch; define revocation/nonce
consumption for one-time operations; isolate untrusted plugins out-of-process.
Until those steps are complete, this service is a Runtime capability boundary,
not proof that all Agent execution paths enforce it.


## Protected Runtime composition through BootManager

The existing Core Implementation `BootManager` is now the trusted composition
root for the protected Runtime path. It accepts deployment-owned bootstrap
inputs: a signed Runtime session Registry, lease and signature, authenticated
Principal, Kernel `SecurityManager`, capability signing authority, and a
normalized execution resource. Supplying only part of this contract is rejected.
The builder receives the injected SecurityManager rather than silently creating
a different policy manager.

Boot order is:

1. Build the RuntimeContext with the signed lease and trusted Principal.
2. Run StartupSequence, which initializes and health-checks the Kernel
   SecurityManager.
3. Bind the Runtime Agent capability service and construct the Orchestrator
   from the same RuntimeContext.
4. Start the Runtime Kernel only after the protected bindings succeed.

`BootManager.execute_agent()` is the trusted dispatch API. It derives the
Agent ID from `AgentIdentity.uid`, mints a narrowly scoped
`agent.execute` capability through the Runtime service, and passes that
token to the Orchestrator. The Orchestrator verifies it before execution and
rechecks session and policy at cooperative cancellation checkpoints.

A protected boot failure attempts to revoke the signed Runtime session before
rollback. Protected shutdown stops the Kernel, revokes the Runtime session,
and then runs the existing shutdown sequence. A revocation failure is surfaced
after cleanup rather than being silently treated as successful revocation.

### Scope and migration status

This increment establishes a protected composition path through Core
Implementation `BootManager`; it does **not** migrate the separate public
`ENGINEERING/RUNTIME/Runtime` facade or its legacy `RuntimeKernel` /
`RuntimeContext`. That public facade must not be described as capability
protected yet. The legacy `BootManager.boot()` path remains available for
non-protected compatibility, but `execute_agent()` denies execution unless
the full protected bootstrap contract was configured.

Regression coverage currently verifies partial-bootstrap rejection,
deny-by-default behavior, and RuntimeBuilder SecurityManager injection. A
full signed-lease BootManager-to-Agent integration test and end-to-end public
Runtime migration remain required before claiming complete Runtime-wide
enforcement.


## BootManager-to-Agent protected execution integration test

`test_boot_manager_security_bootstrap.py` now includes an end-to-end protected
lifecycle test using a real Ed25519-signed Runtime session lease and a file-backed
Session Registry. The test boots the Runtime with a trusted Principal and
explicit SAEL rule, executes a test Agent through `BootManager.execute_agent()`,
then shuts down and verifies that the signed session is no longer active.

A paired denial test boots with no matching execution policy and verifies that
the Agent executor is never entered. These tests exercise the actual
BootManager → RuntimeBuilder → StartupSequence → capability binding →
Runtime-bound Orchestrator → Agent execution path, rather than only testing
individual constructors.

The end-to-end test is now committed, but its CI workflow has not yet returned a
result. Passing this test would validate the protected Core BootManager path
only; the separate public `ENGINEERING/RUNTIME/Runtime` facade remains outside
this integration and still requires a compatibility migration.


## Public Runtime protected-facade migration

The public `ENGINEERING/RUNTIME/Runtime` facade now supports an explicit
protected construction path:

```python
runtime = Runtime.from_protected_bootstrap(
    session_registry=trusted_registry,
    session_lease=signed_lease,
    session_signature=lease_signature,
    authenticated_principal=trusted_principal,
    capability_authority=deployment_capability_authority,
    security_manager=kernel_security_manager,
    execution_resource="resource:brahma-agent-execution",
)
```

The protected facade delegates boot, Agent dispatch, and shutdown to the Core
`BootManager`. The Core RuntimeContext and its Runtime Kernel remain the
source of truth for this path. Public `Runtime.execute()` requires the exact
Agent instance to have been registered through the facade, then delegates to
`BootManager.execute_agent()`; it does not invoke the legacy Orchestrator
directly. Existing `Runtime()` construction remains the legacy compatibility
path and is not implicitly upgraded to protected mode.

Focused facade tests cover delegation, unbooted dispatch rejection, registered
Agent enforcement, shutdown delegation, and preservation of the default legacy
constructor. The public facade still owns a separate legacy Kernel and global
legacy context in its default mode; callers must opt into
`Runtime.from_protected_bootstrap()` to use the protected Core lifecycle.


## Public Runtime facade signed-session integration coverage

The public facade integration suite now exercises the opt-in protected path with
a real Ed25519-signed Runtime lease, file-backed Session Registry, trusted
Principal, injected Kernel SecurityManager, and scoped capability authority.
It covers successful boot → Agent registration → execution → shutdown, and
checks that shutdown revokes the active session.

Negative-path coverage verifies that a policy-denied execution never enters
the Agent executor and an unregistered Agent is rejected before protected
dispatch. These tests are in
`ENGINEERING/RUNTIME/test_protected_runtime_facade.py`.

The test code is committed; CI has not yet reported a workflow result for this
commit. Passing these tests validates the explicit public facade protected
path, not the default legacy `Runtime()` constructor.
