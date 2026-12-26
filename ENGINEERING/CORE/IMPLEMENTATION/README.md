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

Regression coverage includes partial-bootstrap rejection, deny-by-default
behavior, RuntimeBuilder SecurityManager injection, and a signed-lease
BootManager-to-Agent integration test. Public facade integration is covered
separately; default legacy entry points remain unmigrated as documented below.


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

The end-to-end test is committed and passed CI Run #1015. It validates the
protected Core BootManager path only; the public facade's signed-session path
is covered by a separate integration suite.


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

The integration tests are committed and passed CI Run #1015. They validate
the explicit public facade protected path, not the default legacy
`Runtime()` constructor.


## Legacy Runtime entry-point inventory and migration gate

Repository call-site inspection identifies these legacy entry points:

| Call site | Current behavior | Migration constraint |
|---|---|---|
| `ENGINEERING/main.py:boot()` | Constructs `Runtime()`, boots its legacy kernel, and then reads `runtime.orchestrator`. | It has no trusted session lease, Principal, capability authority, or injected policy manager. It also uses the legacy Agent `run()` cognitive-cycle contract. |
| `ENGINEERING/main.py:initialize_runtime()` | Calls `boot()`, creates `RuntimeServices`, builds/registers a `GeminiAgent`, and starts Runtime. | Must be redesigned around the protected facade's `register_agent()` / `execute()` contract and trusted deployment bootstrap. |
| Module-level `runtime_instance = Runtime()` in `ENGINEERING/RUNTIME/runtime.py` | Creates a global legacy Runtime at import time. | Cannot become protected without an explicit deployment-owned bootstrap factory; do not silently construct credentials or trust ambient Agent data. |
| `ENGINEERING/CORE/RUNTIME/commands.py:cmd_exit()` | Calls the global `runtime_instance.shutdown()`. | CLI lifecycle must receive the actual configured Runtime instance rather than shut down a separate global legacy singleton. |

The inventory also found two `main()` definitions and two
`if __name__ == "__main__"` blocks in `ENGINEERING/main.py`. The later
definition invokes the older `boot()` path, so entry-point consolidation is
part of the migration and should be covered by tests before changing startup.

### Safe migration gate

Do not change the default `Runtime()` constructor to protected mode until a
deployment-owned bootstrap provider can supply and validate the signed session,
trusted Principal, policy manager, capability authority, and execution resource.
The next migration increment should introduce an explicit application bootstrap
configuration seam, route one supported entry point through
`Runtime.from_protected_bootstrap()`, and test startup, first Agent dispatch,
shutdown, and failure cleanup. Legacy CLI commands must operate on that same
Runtime instance. Until then, the default constructor and global singleton are
compatibility-only paths and must not be represented as protected.


## Application bootloader protected bootstrap seam

`ENGINEERING/main.py` now exposes
`initialize_protected_runtime(bootstrap_provider=...)`. The provider is an
explicit dependency-injection seam for a trusted deployment/control-plane
adapter. It must return the complete Core `BootManager` bootstrap contract:
signed Session Registry/lease/signature, authenticated Principal, capability
authority, SecurityManager, and trusted execution resource.

The bootloader validates the provider and required keys before constructing
the public `Runtime.from_protected_bootstrap()` facade. It never creates
signing keys, fabricates an authenticated Principal, or treats environment
variables/Agent claims as authentication. If protected boot fails, it attempts
Runtime cleanup and preserves the original boot exception.

Tests in `ENGINEERING/test_protected_bootloader.py` cover missing or malformed
providers, incomplete contracts, successful delegation to the protected
facade, and cleanup after boot failure.

This is an integration seam, not a production identity-provider adapter. The
existing `initialize_runtime()` and legacy `main()` remain compatibility
entry points until a deployment supplies the trusted provider and the primary
application startup is explicitly switched. No default `Runtime()` or global
singleton has been silently promoted to protected mode.


## Deployment-owned protected Runtime bootstrap composition

`deployment_bootstrap.py` provides `ProtectedRuntimeBootstrapProvider`, a
composition helper for the existing provider-neutral
`TrustedPrincipalBoundary`. A deployment injects an opaque assertion supplier,
a configured identity authenticator and trusted permission policy through that
boundary, a lease issuer, signature-verifying Session Registry, capability
signing authority, SAEL SecurityManager, and an exact execution resource.

Calling the provider obtains an opaque assertion, creates a fresh Runtime
session identifier, authenticates and maps the identity through the existing
boundary, issues a matching signed lease, validates the returned identity/
session binding, and returns the exact keyword contract consumed by
`initialize_protected_runtime()` / `Runtime.from_protected_bootstrap()`.
No identity provider protocol, signing key, permission grant, or credential is
created by this helper.

This is **deployment composition, not a production OIDC/OAuth adapter**.
The deployment must still supply an authenticator that validates issuer,
audience, signature/introspection, expiry and replay protections, and must
supply durable trusted audit, signing, policy, and revocation infrastructure.
The helper does not persist or cache assertions and never logs them.

Focused tests: `test_deployment_bootstrap.py` cover exact BootManager
contract composition, invalid session IDs, invalid authenticated session
bindings, and assertion-provider failure.


## Pinned-key OIDC JWT authenticator

`oidc_jwt_authenticator.py` adds `PinnedKeyOIDCAuthenticator`, a compact
JWT assertion verifier that accepts only RS256, ES256, or EdDSA and only
explicitly configured key IDs/public keys. It verifies the cryptographic
signature before trusting claims, then enforces exact issuer, configured
audience, expiry/not-before/issued-at bounds, required `jti`, and a
deployment-supplied nonce validator. A replay guard consumes each
(issuer, jti) pair once.

The included `OIDCReplayGuard` is intentionally process-local and
thread-safe for deterministic development/testing only. Production deployments
MUST inject a shared durable replay store with atomic consume semantics, and a
nonce validator backed by the application's trusted authorization transaction.
This adapter does not perform OIDC discovery, JWKS retrieval/rotation,
authorization-code exchange, TLS transport, or token introspection. Key
distribution and rotation remain deployment responsibilities. Do not use
untrusted remote key URLs or dynamically trust a token-provided key.

Focused tests cover valid EdDSA signatures, replay rejection, wrong audience,
expired tokens, invalid nonce, and malformed assertions. The tests do not
constitute a complete provider certification suite; RSA/EC key rotation,
clock-skew policy, durable replay infrastructure, and production OIDC flows
require deployment integration tests.


## Durable OIDC replay protection and verification-key rotation

`sqlite_oidc_replay_guard.py` provides `SQLiteOIDCReplayGuard`, a
file-backed replay guard. It uses a composite primary key on (issuer, jti),
`BEGIN IMMEDIATE`, expiry cleanup, and atomic insert to ensure only one
consumer succeeds across separate guard instances sharing the same SQLite
database. In-memory SQLite is rejected. Production deployments must use a
shared database on storage with reliable SQLite locking; a distributed
deployment spanning hosts should use a database/service with documented
cross-host transaction semantics rather than assuming a local SQLite file is
shared.

`rotating_oidc_key_set.py` provides an atomic, thread-safe configured key
snapshot with per-key not-before/not-after bounds. Planned rotation installs
old and new keys together for an overlap window, then atomically removes the
retired key after all corresponding assertions have expired. No JWKS fetch,
discovery, or trust-on-first-use behavior is implemented. Key material and
rotation schedule remain deployment-owned.

`PinnedKeyOIDCAuthenticator` now accepts either a static mapping of key IDs
to public keys or a key-set object exposing `get(key_id, now)`. The key set
must be provisioned through a trusted deployment channel. The authenticator
uses its trusted clock to resolve the key's validity window before signature
verification.

Focused tests:
- `test_sqlite_oidc_replay_guard.py`: shared guard instances, concurrent
  single-winner consumption, expiry cleanup, and memory-database rejection.
- `test_rotating_oidc_key_set.py`: overlap, validity bounds, atomic retirement,
  invalid replacement rollback, and unknown key rejection.

The SQLite replay guard is durable within its configured database but is not
a substitute for a managed distributed replay service in multi-host
production. Backups, retention, database permissions, high availability,
and cross-region consistency remain deployment responsibilities.


### Multi-process replay and RSA/EC verification coverage

The SQLite replay guard now has a multiprocessing regression test using
independent spawned processes against the same file-backed database. Exactly
one process may consume a given (issuer, jti) pair. This validates local
multi-process behavior on a filesystem with SQLite locking semantics; it does
not establish cross-host or network-filesystem guarantees.

The JWT authenticator test suite also exercises RS256 and ES256 signatures,
alongside EdDSA. Rotating key lookup uses the explicit `resolve(key_id, now)`
contract so validity checks cannot be silently bypassed by catching a
`TypeError` from an arbitrary key store. `get(key_id, now)` remains available
on `RotatingOIDCKeySet` for direct compatibility and tests.


## Trusted HTTPS JWKS provider

`jwks_provider.py` adds a deployment-pinned `TrustedJWKSProvider` that can
be supplied directly as the key resolver to `PinnedKeyOIDCAuthenticator`.
The JWT authenticator resolves `kid` through the provider's explicit
`resolve(key_id, now)` contract; it does not accept `jku` or `x5u` from
an unverified token.

Security properties implemented:

- The JWKS URI is fixed at construction and must be HTTPS, with no URL user
  information or fragment. It is never derived from token input.
- The deployment injects `fetch_json(uri)`; that transport is responsible
  for certificate verification, redirect policy, response-size limits and
  network timeouts. Do not inject a transport that disables TLS verification
  or follows arbitrary cross-origin redirects.
- Supported signing keys are RSA/RS256 (minimum 2048-bit modulus),
  P-256/ES256 and Ed25519/EdDSA. Unsupported algorithms are ignored;
  malformed or algorithm-confused supported signing keys fail closed.
- Private JWK parameters and duplicate signing `kid` values are rejected.
- Cache refresh is serialized; expiry triggers refresh and an unknown `kid`
  can trigger a rotation refresh. An unknown key remains untrusted.
- Fetch, parse, or validation errors propagate; there is no stale-key fallback
  when refresh is required.

This is a JWKS document loader, **not full OIDC Discovery**. Issuer metadata
discovery, exact metadata-issuer/JWKS-URI binding, host allow-list policy,
HTTP cache-header processing, provider compromise/revocation feeds and
production transport hardening remain deployment integration work. Configure
the issuer and audience independently in `PinnedKeyOIDCAuthenticator`.
The injected fetcher must implement strict transport controls; this module
cannot enforce behavior hidden inside that callback.

Regression tests: `test_jwks_provider.py`. Tests use a fake transport and do
not make live identity-provider requests. Passing these tests is not an
OIDC provider certification.


## OIDC Discovery metadata and JWKS trust binding

`TrustedOIDCDiscovery` in `jwks_provider.py` adds a deployment-configured
Discovery metadata boundary. The discovery URL, expected issuer and allowed
host set are fixed by trusted deployment configuration. The metadata issuer
must exactly equal the configured issuer; its `jwks_uri` must use HTTPS and
its hostname must belong to the explicit allow-list. The resulting provider
is compatible with `PinnedKeyOIDCAuthenticator` through the
`resolve(key_id, now)` contract.

This prevents a metadata document from silently changing the issuer identity
or redirecting key trust to an arbitrary host at the application-policy layer.
The injected transport remains responsible for TLS certificate verification,
redirect restrictions (including cross-origin redirects), response-size
limits, timeouts and safe JSON parsing. It must not automatically follow a
redirect to an unapproved host. The module does not perform DNS/IP-range
validation or defend against a malicious deployment-supplied allow-list.

Discovery metadata is refreshed using a configured bounded TTL. This initial
implementation does not parse HTTP Cache-Control/ETag headers, validate every
optional OIDC metadata field, or implement provider revocation feeds. Keep the
configured issuer independently pinned in the JWT authenticator; do not derive
it from token claims or untrusted metadata. A provider compromise response
must be handled by deployment policy, including explicit removal/disablement
of the configured provider or keys.

Tests: `test_jwks_provider.py` covers issuer mismatch, unapproved JWKS host,
HTTP JWKS URI rejection and successful metadata-to-JWKS resolution using a
fake transport. These tests do not certify a live provider or its HTTP stack.


### JWKS refresh-abuse control

Unknown-`kid` refreshes are now rate-limited to one forced refresh per
30-second window, in addition to the normal cache-expiry refresh. This
reduces attacker-controlled refresh amplification when an untrusted token
supplies arbitrary key identifiers. Unknown identifiers still fail closed.
The window is process-local; multi-worker deployments should also enforce
provider request budgets at the shared transport or egress layer.


## OIDC HTTPS JSON transport

`oidc_http_transport.py` provides `HTTPSJSONFetcher`, a bounded standard-library
transport suitable for injection into `TrustedOIDCDiscovery` and
`TrustedJWKSProvider`.

Controls implemented:

- HTTPS-only URL validation against an exact deployment allow-list of hostnames.
- Platform TLS certificate verification through the default SSL context.
- Redirects are restricted to the same HTTPS hostname and port; cross-origin
  and downgrade redirects are rejected.
- Configurable connect/read timeout, maximum response bytes and a minimum
  request interval per fetcher instance.
- JSON media type validation (including registered `application/*+json`
  types), bounded body reads, UTF-8 and JSON parsing checks.
- Transport failures are normalized to `OIDCTransportError`; callers must
  fail closed rather than use untrusted/stale material after a required fetch.

Example composition:

```python
from ENGINEERING.CORE.IMPLEMENTATION.oidc_http_transport import HTTPSJSONFetcher
from ENGINEERING.CORE.IMPLEMENTATION.jwks_provider import TrustedOIDCDiscovery

fetch_json = HTTPSJSONFetcher(allowed_hosts={"login.example", "keys.example"})
resolver = TrustedOIDCDiscovery(
    issuer="https://login.example",
    discovery_uri="https://login.example/.well-known/openid-configuration",
    allowed_hosts={"login.example", "keys.example"},
    fetch_json=fetch_json,
    clock=trusted_clock,
)
```

The transport does not perform DNS/IP-range pinning, proxy policy, certificate
pinning, shared multi-process rate limiting, HTTP Cache-Control/ETag handling,
or provider compromise/revocation management. The deployment must control
DNS and outbound network policy, configure only trusted hosts, and use a
shared egress/request budget when multiple workers are deployed. Python's
standard URL opener does not provide a hard total wall-clock deadline across
all DNS/TLS/read phases; the configured timeout applies to its underlying
network operations. Tests use a fake opener and do not establish live
certificate, DNS, firewall or provider correctness.

Regression tests: `test_oidc_http_transport.py`.


## Integrated OIDC-to-Principal authentication composition

`oidc_runtime_auth.py` provides `create_oidc_authentication_stack()`, an
explicit deployment composition helper connecting:

1. `HTTPSJSONFetcher` (injected as `fetch_json`) or another deployment-approved
   bounded HTTPS transport;
2. `TrustedOIDCDiscovery` with pinned issuer, Discovery URL and host allow-list;
3. `TrustedJWKSProvider` through the Discovery resolver;
4. `PinnedKeyOIDCAuthenticator` for signature, issuer, audience, time, nonce
   and `jti` validation;
5. `SQLiteOIDCReplayGuard` for durable assertion replay prevention;
6. `TrustedPrincipalBoundary` for canonical Principal mapping, policy-resolved
   permissions and fail-closed audit.

The returned `OIDCAuthenticationStack.principal_boundary` is compatible with
`ProtectedRuntimeBootstrapProvider`'s Principal boundary dependency. A
deployment may pass that boundary to the bootstrap provider, then let the
existing RuntimeBuilder/BootManager validate and register the signed session
lease. This helper itself does not issue leases, register sessions, start a
Runtime, or grant permissions.

Example:

```python
from ENGINEERING.CORE.IMPLEMENTATION.oidc_http_transport import HTTPSJSONFetcher
from ENGINEERING.CORE.IMPLEMENTATION.oidc_runtime_auth import create_oidc_authentication_stack

fetch_json = HTTPSJSONFetcher(allowed_hosts={"login.example", "keys.example"})
oidc = create_oidc_authentication_stack(
    issuer="https://login.example",
    audience="brahma-runtime",
    discovery_uri="https://login.example/.well-known/openid-configuration",
    allowed_hosts={"login.example", "keys.example"},
    replay_database="/var/lib/brahma/oidc-replay.sqlite3",
    fetch_json=fetch_json,
    clock=trusted_clock,
    nonce_validator=deployment_nonce_validator,
    map_principal_id=trusted_subject_mapper,
    resolve_permissions=policy_permission_resolver,
    audit_sink=security_audit_sink,
)
# Pass oidc.principal_boundary into the existing protected bootstrap provider.
```

`SQLiteOIDCReplayGuard` uses a file-backed SQLite database and a unique
(issuer, jti) primary key inside `BEGIN IMMEDIATE`; the same assertion cannot
be accepted twice by concurrent workers sharing that database. Production
workers must use the same durable database on storage with correct SQLite
locking semantics, or replace it with a shared transactional replay store.
Do not use `:memory:` or a per-worker local file for a multi-worker deployment.

The composition test uses a fake transport and generated Ed25519 test key. It
proves Discovery-to-JWKS-to-JWT-to-Principal composition, duplicate assertion
rejection, policy-only permission assignment, nonce rejection and exact
configured outbound URLs. It does not test a live provider, real TLS/DNS,
signed lease issuance, RuntimeBuilder startup, session revocation or protected
operation dispatch. Those remain separate integration milestones.

Tests:
- `test_oidc_runtime_auth.py`
- `test_oidc_jwt_authenticator.py` (SQLite persistence and expiry)


## OIDC authentication to protected Runtime bootstrap integration

`test_protected_bootstrap_oidc_integration.py` covers the composition seam
from the configured OIDC authentication stack through
`TrustedPrincipalBoundary.authenticate_and_issue_lease()` and
`ProtectedRuntimeBootstrapProvider`. It checks that the authenticated
Principal ID is bound to the issued Runtime lease, that permissions come from
the trusted resolver, and that replayed or malformed assertions do not yield
bootstrap inputs.

This test stops at the exact bootstrap input contract. It does **not** boot
`Runtime.from_protected_bootstrap()`, register a live session, dispatch an
Agent operation, or exercise shutdown/revocation. Those require the repository's
deployment-owned signing and registry fixtures and remain a separate end-to-end
test. Do not treat a valid bootstrap dictionary as proof that a protected
Runtime has started.


## Protected Runtime facade lifecycle and dispatch tests

`test_protected_runtime_facade_integration.py` exercises the public
`Runtime.from_protected_bootstrap()` facade against a controlled BootManager
test double. It verifies boot-before-start, protected dispatch delegation,
exact registered Agent instance enforcement, and shutdown delegation.

This test validates the facade contract only. It does not prove that the real
BootManager, signed lease verifier, session registry, capability authority,
SecurityManager, and live Agent pipeline work together in a deployed system.
That full-system test remains pending and must use real test implementations
of those trust components rather than permissive mocks.


## OIDC identity to signed Runtime lease and RuntimeBuilder

`test_oidc_real_lease_runtime_builder.py` composes the OIDC Principal
boundary with real Ed25519 lease signing and verification, the file-backed
`RuntimeSessionRegistry`, and `RuntimeBuilder`. It checks Principal/lease
identity binding, registry activation, shared authority database binding, and
rejection of a tampered lease signature.

The test uses generated keys, a fake OIDC JSON transport, and a temporary
SQLite database. It does not boot `BootManager`/the Runtime Kernel, register
a live Agent, execute a protected operation, or test shutdown/revocation.
Those lifecycle and dispatch steps remain separate integration work.


## RuntimeBuilder late-failure session activation ordering

The signed Runtime session is now registered only after all RuntimeBuilder
components have been constructed. The regression test
`test_runtime_session_registry.py::test_runtime_builder_failure_before_completion_does_not_register_lease`
injects a failure at the final Kernel construction step and verifies that the
lease never becomes active. This closes the partial-build session activation
gap; BootManager still owns rollback/revocation after a completed build or
startup failure.


## Protected BootManager failure rollback

`test_boot_manager_protected_rollback.py` uses a real file-backed
`RuntimeSessionRegistry`, generated Ed25519 lease signing/verifying keys,
and a real protected `BootManager`. It injects failures at StartupSequence
and post-startup security binding, then verifies that the signed session is
revoked and the Runtime Kernel never enters its running state.

The StartupSequence and ShutdownSequence boundaries are controlled test
doubles; this is not a full production deployment test and does not certify
external identity-provider transport, production signing-key custody, or
distributed revocation. It specifically verifies BootManager's protected
rollback contract with the real local signed-session registry.


### Successful protected boot and shutdown revocation

The protected BootManager rollback suite also covers a successful protected
boot followed by shutdown. With the real signed local session registry and
lease verifier, it checks that the session is active while the Kernel is
running, then inactive after shutdown; the Kernel is stopped and the shutdown
sequence is delegated. Startup/orchestrator seams are controlled doubles, so
this is lifecycle integration coverage, not a live external-provider or
production deployment certification.


### Protected Agent dispatch lifecycle test

The protected BootManager suite now exercises an Agent dispatch while the
signed Runtime session is active, verifies the Runtime-minted capability through
the bound capability service, and then shuts down and checks that the session
is revoked and further capability issuance is denied. The test uses a controlled
Orchestrator boundary; it validates BootManager's dispatch/capability lifecycle,
not the full cognitive pipeline or a production deployment.


### Fail-closed protected Agent dispatch cases

The protected BootManager suite includes denial checks for a revoked signed
session and for a capability presented to a mismatched resource. The revoked
session case verifies dispatch fails before orchestration; the scope-mismatch
case verifies the capability service rejects the token at the protected
execution boundary. The test fixtures are local and do not establish distributed
revocation consistency or production orchestrator enforcement.


### Live policy revocation regression

The protected BootManager test suite now revokes the exact Principal/action/
resource tuple in the live SecurityManager after boot and verifies the next
Agent dispatch is denied. This confirms the capability service's live policy
recheck rather than relying only on token issuance-time authorization.


### CI #1158 protected lifecycle regression findings and corrections

Workflow #1158 exposed gaps in the protected BootManager test fixtures: successful
startup mocks initialized only the SecurityManager and skipped the remaining
StartupSequence work, including Runtime Kernel initialization; RuntimeContext
also lacked an explicit Orchestrator slot even though BootManager binds and
reads that component. The fixtures now execute the real StartupSequence for
successful boot paths, while injected failure cases remain isolated. The
startup-failure assertion reflects the actual pre-start Kernel state
(`CREATED`). RuntimeContext now declares its protected Orchestrator reference.
These corrections address the observed test failures; a fresh CI run is still
required before claiming the lifecycle suite passes.


### CI #1164 — Discovery resolver contract correction

Workflow #1164 confirmed all seven protected BootManager lifecycle regression tests pass. The OIDC-to-real-lease integration tests exposed a constructor contract mismatch: `PinnedKeyOIDCAuthenticator` accepted only static Mapping key stores even though the integrated `TrustedOIDCDiscovery` resolver exposes the explicit trusted `resolve(key_id, now)` interface. The authenticator now accepts either a non-empty static mapping or an object implementing that resolver contract; it does not accept arbitrary `.get()`-only objects as trusted dynamic resolvers. A fresh CI run is required to verify the correction.


### CI #1168 — Lease activation lifecycle assertion correction

Workflow #1168 verified the OIDC dynamic resolver constructor correction and all seven protected BootManager lifecycle tests. One real-lease integration assertion failed because the test expected a signed lease to be active immediately after issuance. The registry intentionally activates a lease only when RuntimeBuilder registers it after trusted context construction. The integration test now asserts the pre-build inactive state and post-build active state, preserving the late-activation security invariant. Fresh CI verification is required.


### Cross-instance Runtime session concurrency regressions

The Runtime session registry test suite now exercises duplicate lease registration through two independent registry instances sharing the same file-backed SQLite database. Exactly one registration may succeed and exactly one immutable SESSION_REGISTERED event is recorded. A second race test concurrently registers an epoch-zero signed lease while another registry instance advances that Principal's authority epoch. Regardless of transaction order, the old lease must not remain active after the epoch advances. These tests validate local multi-connection SQLite transaction behavior; they do not establish cross-host or network-filesystem consistency.


### Runtime Session Registry CI and multi-process verification

The Agentic AI workflow now runs `test_runtime_session_registry` explicitly. The registry suite includes a four-process race against one file-backed SQLite database; exactly one worker may register a given signed session lease, while the other workers must receive the duplicate-session rejection. The test also verifies that the single successful registration produces exactly one lifecycle audit event. This is a local-host SQLite multi-process regression test, not a distributed multi-host database certification.


### CI #1182 — Runtime Session Registry test fixture corrections

The newly wired registry suite executed in Workflow #1182 and exposed three test expectation/setup defects (the multi-process registration test itself passed). The Principal epoch rollback test now explicitly initializes the epoch ledger before injecting the audit failure; a read-only epoch lookup does not create that ledger. The RuntimeBuilder binding test now supplies a trusted authenticated Principal and intentionally mismatches only the Runtime session ID, so it reaches the intended binding assertion. The missing-registry test now matches the actual singular error wording. These are test corrections; fresh CI verification is required.


### SQLite Runtime Session Registry lock-timeout fail-closed behavior

`RuntimeSessionRegistry` now accepts a bounded `busy_timeout_seconds` setting (greater than zero and at most 60 seconds; default 10 seconds), applied consistently to its SQLite connections and `PRAGMA busy_timeout`. A deterministic regression test holds a competing `BEGIN IMMEDIATE` write transaction, attempts lease registration through a registry configured with a short timeout, and expects SQLite's lock-timeout error. It then verifies no active session and no registration audit event were committed. The database error propagates; callers must treat registry unavailability as authorization failure and must not substitute an allow decision. This local SQLite lock test does not imply distributed database semantics.

### CI #1191 follow-up — apply configured SQLite timeout to every operation

A code-path audit after Workflow #1191 found that the constructor accepted
`busy_timeout_seconds`, but several operational methods still hard-coded a
10-second SQLite timeout and `PRAGMA busy_timeout=10000`. The shared
`_connect()` factory now applies the configured bounded timeout consistently
to registration, active checks/expiry, revocation, Principal epoch operations
and audit reads. The lock-contention regression additionally asserts the 20ms
configured timeout is honored (under one second), rather than merely observing
that a lock eventually fails. Existing registration/expiry/revocation
audit-trigger tests already verify transaction rollback when their audit
insert fails. This corrects the configuration propagation gap; fresh CI
verification is required.


### Multi-process terminal session transition race

The Runtime Session Registry suite now races expiry and explicit revocation
from two independent Python processes against the same file-backed SQLite
database. The lease is already past its expiry at the injected clock time.
SQLite's immediate write transactions must serialize the competing terminal
transitions: the persisted session must end in exactly one terminal state
(`EXPIRED` or `REVOKED`) and the audit history must contain exactly one
terminal event after the original registration event. This complements the
existing thread-level race test and the four-process duplicate-registration
test. It verifies local-host SQLite multi-process behavior only, not
cross-host distributed consensus or network-filesystem locking.


### Runtime Session Registry database integrity gate

`RuntimeSessionRegistry.verify_integrity()` runs SQLite `PRAGMA quick_check`
and verifies that the four required session/authority/audit tables exist.
It raises on an integrity failure, missing schema, or underlying SQLite
database error; it never returns a permissive result. Protected deployments
should invoke this gate during startup before accepting session registrations
or protected operations. This helper is an explicit startup check and is not
automatically wired into every Runtime bootstrap path yet. It is not a backup,
restore, cryptographic audit-chain verification, or disaster-recovery system.

Regression tests verify a healthy database, missing audit-table detection,
and rejection of malformed SQLite schema metadata.


### Protected Runtime startup — Session Registry integrity enforcement

RuntimeBuilder now requires the injected signed RuntimeSessionRegistry to expose
verify_integrity(). It checks SQLite quick_check and the required session,
authority, and audit tables before constructing protected Runtime dependencies,
then checks again immediately before registering/activating the signed lease.
An integrity failure propagates and prevents session activation; there is no
permissive fallback. The regression suite covers a missing audit table at the
initial gate and an injected integrity failure at the pre-activation recheck.
This narrows the startup/activation window but is not a substitute for database
locking against external schema mutation, cryptographic audit-chain validation,
backup/restore, or disaster recovery. The integrity check currently gates the
protected RuntimeBuilder path; other code paths that construct or use a registry
directly must invoke verify_integrity() themselves.


### Registry integrity schema and audit immutability checks

RuntimeSessionRegistry.verify_integrity() now validates the required columns in
the session, session-event, authority-epoch, and authority-event tables, in
addition to SQLite quick_check. It also requires the four database triggers
that reject UPDATE and DELETE operations against the session and authority
audit-event tables. Regression tests cover a missing required event column and
a dropped audit immutability trigger. The durable Runtime session registry
security suite is included in the BRAHMA Agentic AI GitHub Actions workflow.
These checks detect missing schema protections; they do not provide a
cryptographic hash chain, protection against a privileged actor replacing the
database file/schema, or tamper-evident external anchoring. Those remain
separate hardening requirements.


### Transactional SHA-256 Runtime security audit chain

The Runtime Session Registry now maintains a local append-only runtime_audit_chain
for newly recorded session lifecycle and Principal authority events. Each chain
row stores canonical JSON, its source audit event ID, the previous SHA-256 hash,
and the current SHA-256 hash. The first row uses a 64-character zero genesis
value. Chain append occurs in the same SQLite transaction as the source session
or authority audit event, so a failed append rolls back the associated state
transition. UPDATE/DELETE triggers protect chain rows, and verify_audit_chain()
recomputes the chain during verify_integrity(). Regression tests cover valid
registration/revocation chaining and payload tampering after a simulated
trigger bypass.

Important limitations: this chain covers events written after the chain table
was introduced; legacy audit rows are not silently backfilled or certified.
A privileged actor able to replace the database or truncate the entire chain
can defeat a purely local unanchored chain. Production hardening still needs
signed, externally retained checkpoints, a defined legacy migration procedure,
and operational backup/restore controls. This is tamper evidence against
in-place event alteration, not proof of non-repudiation or distributed audit
consensus.


### Signed external Runtime audit checkpoints

RuntimeSessionRegistry can now create a portable RuntimeAuditCheckpoint after
verifying its local SHA-256 audit chain. The checkpoint commits to the latest
chain row ID, chain hash, event count and creation timestamp, and is signed
through an injected deployment-owned signer. A corresponding verification
method validates the signature and confirms that the local chain contains the
anchored prefix. Regression tests cover a valid Ed25519 checkpoint and detection
of local chain truncation after checkpoint creation.

The checkpoint is returned to the caller; this module does not upload or retain
it in independent storage. Production must export checkpoints to separately
controlled append-only or WORM storage, protect signing keys in deployment
custody, and verify the latest trusted checkpoint during protected startup.
Without independent retention, a privileged actor may replace both the local
database and its unanchored chain. A checkpoint verifies an anchored prefix;
it does not by itself prevent deletion of newer, uncheckpointed events.


### Independent audit checkpoint storage and protected startup enforcement

RuntimeSessionRegistry defines the deployment-owned RuntimeAuditCheckpointStore
contract with load_latest() and monotonic store_latest() operations. The registry
can create and store a signed checkpoint, and can load and verify the trusted
external checkpoint against the local SHA-256 chain. Missing checkpoints fail
closed. RuntimeBuilder accepts an optional checkpoint store and matching
signature verifier; when configured, it verifies the external checkpoint both
before protected Runtime dependency construction and immediately before signed
session activation. Supplying only one of store/verifier, or configuring them
without a protected Session Registry, is rejected. Regression tests cover a
store round trip, successful signature/prefix verification, and missing-store
fail-closed behavior.

The storage interface is a contract, not a production storage backend. The
deployment must provide genuinely independent, access-controlled, durable,
monotonic storage and retain signing keys outside the Runtime host. The current
builder integration is opt-in for backward compatibility; deployments that
require external anchoring must always configure both dependencies. The latest
trusted checkpoint detects truncation before its anchored prefix, but does not
prove completeness of events written after that checkpoint. A production
design must also define checkpoint freshness, rotation, disaster recovery,
and anti-rollback guarantees for the external store.


### Monotonic checkpoint sequencing and predecessor binding

RuntimeAuditCheckpoint v2 now includes a monotonic sequence_number and a
previous_checkpoint_hash. The checkpoint identity is SHA-256 over its canonical
signed payload and signature. Checkpoint creation reads the latest trusted
checkpoint from the deployment store and binds the new checkpoint to that
predecessor. The store contract must atomically enforce sequence increment,
predecessor identity, and non-decreasing audit chain position; a stale write,
sequence gap, or predecessor mismatch must be rejected. Regression coverage
checks first/second checkpoint linkage and rejects replay of the first one.

This repository defines and tests the store contract with an in-memory test
double only. It does not yet ship a production external store, key rotation
protocol, checkpoint freshness policy, or multi-writer compare-and-swap backend.
The deployment store must enforce those guarantees atomically across writers;
a process-local check is not sufficient for distributed deployments.


### Root-authorized Audit Signing Key Lifecycle Registry

The new `runtime_audit_key_registry.py` module defines an append-only lifecycle
ledger for Ed25519 audit-signing public keys. A deployment-configured offline
trust-root public key authorizes canonical REGISTER and REVOKE records. Private
keys are never stored by the registry. Key versions increase monotonically;
a key must be revoked before a replacement version can be registered. Resolution
returns only the latest non-revoked key inside its validity window, after root
signature verification. UPDATE/DELETE triggers and verify_integrity() protect
and validate the local lifecycle history. Regression tests cover registration,
resolution, revocation, rotation, invalid root signatures, expiry, and immutable
history.

This registry is currently a separate component and is not yet wired into
RuntimeAuditCheckpoint signature verification or RuntimeBuilder startup. The
checkpoint still receives a generic injected verifier. Production integration
must bind each checkpoint to a key_id and key version, resolve the key through
this registry, and verify the complete key lifecycle against a trust root
anchored outside the host. The local SQLite ledger itself is not a remote trust
anchor; deployments must externally retain or attest its signed lifecycle
history and protect the root key offline.


### Audit checkpoint signing-key lifecycle integration

RuntimeAuditCheckpoint v2 now carries signing_key_id and signing_key_version in
its canonical signed payload. RuntimeSessionRegistry can verify a checkpoint
through the root-authorized AuditSigningKeyRegistry rather than a generic
injected verifier. The key registry validates root-signed lifecycle records,
reconstructs canonical records from stored columns, and verifies the Ed25519
checkpoint signature against the referenced key version and signed_at timestamp.
Historical checkpoints remain verifiable when signed within the key's validity
window before a later revocation; signatures timestamped at or after revocation
are rejected. RuntimeBuilder accepts audit_key_registry, verifies its integrity
before protected component construction, and passes it into external checkpoint
verification at startup and immediately before lease activation.

This remains an injected deployment integration: checkpoint creation callers
must supply signing_key_id/version matching the signer and the deployment must
supply a root-authenticated key registry. Root private-key custody, external
checkpoint storage, lifecycle-history anchoring, and production HSM/KMS signer
adapters remain deployment responsibilities. Historical verification trusts
the recorded signed_at value; robust time attestation and anti-backdating need
an independently trusted timestamp/append-only checkpoint service.


### Trusted timestamp attestation and checkpoint freshness

The new `runtime_checkpoint_freshness.py` module defines a signed
CheckpointTimestampAttestation bound to SHA-256(checkpoint canonical payload ||
checkpoint signature). RuntimeCheckpointFreshnessVerifier checks a deployment-
pinned Ed25519 timestamp-authority key, authority identity, checkpoint digest,
maximum age, and bounded future skew. RuntimeClockHighWaterMark persists a local
non-decreasing observed-time watermark and rejects rollback beyond configured
tolerance. Regression tests cover valid attestation, stale and future timestamps,
wrong checkpoint binding, invalid TSA signature, untrusted authority ID, and
clock rollback.

This is a reusable policy component; it is not yet wired into RuntimeBuilder or
external checkpoint retrieval. The timestamp authority must be independently
operated and its public key pinned out of band. The local SQLite high-water mark
is not tamper-resistant against privileged database replacement and is not a
trusted time source. Production enforcement requires a remote monotonic anchor,
TSA availability/fail-closed policy, nonce replay handling, and integration at
both protected startup verification gates. No CI result is claimed until the
workflow executes the new test module.


### Registry startup must not erase immutability-trigger tamper evidence

The audit signing-key registry and TSA compromise registry now distinguish a
brand-new database from an existing ledger when creating immutability triggers.
For a new database, the required UPDATE/DELETE triggers are created as part of
initial schema setup. For an existing database, constructors no longer use
`CREATE TRIGGER IF NOT EXISTS` to silently recreate a missing trigger.
Instead, the absence remains visible to the registry's existing
`verify_integrity()` gate, which fails closed.

This matters because automatically recreating a dropped trigger can conceal
evidence that an existing ledger's immutability control was bypassed. Recovery
must therefore be an explicit, separately authorized operational procedure;
ordinary object construction is not a repair mechanism. Tests reopen both
registries after dropping one trigger and assert that verification fails and
the trigger remains absent.

Implementation:
- `runtime_audit_key_registry.py`
- `runtime_tsa_security.py`

Regression tests:
- `test_runtime_audit_key_registry.py`
- `test_runtime_tsa_security.py`

This change detects missing immutability controls; it does not make a local
SQLite database resistant to privileged file replacement, schema rewrite, or
restoration from an untrusted backup. It also does not implement a trust-root
rotation protocol. Trust-root rotation remains a separate future milestone
requiring a cross-signed root-transition record and explicit out-of-band trust
bootstrap.


### Cross-signed Runtime trust-root continuity

`runtime_trust_root_chain.py` introduces a small trust-root transition primitive
anchored to a deployment-pinned bootstrap Ed25519 public key. A transition
requires both (1) a signature by the currently trusted old root authorizing the
canonical transition payload and (2) a signature by the proposed new root,
proving possession of its private key. Each transition binds the SHA-256 digest
of its predecessor root, a contiguous sequence number, and monotonic effective
and recorded timestamps. The chain verifies every historical transition from
the bootstrap root before returning the current root.

The local SQLite transition ledger uses UPDATE/DELETE triggers and verifies
canonical row-to-payload equality, both signatures, predecessor linkage,
sequence continuity, transition digests, and SQLite quick_check. Existing
databases with missing immutability triggers are not silently repaired; the
integrity gate fails closed. Tests cover successful single and multiple
rotations, wrong old-root signature, missing new-root proof-of-possession,
stale predecessor, sequence gap, non-monotonic timestamps, trigger removal,
and row tampering after simulated trigger bypass.

This component is a trust-chain primitive, not yet a migration of the existing
AuditSigningKeyRegistry or TimestampAuthorityKeyRegistry to transition-based
root resolution. Those registries still accept their configured root public
key directly. Production rollout must pin the bootstrap root out of band,
distribute transition records through independently controlled storage, and
explicitly integrate verified current-root resolution into each registry.
The local SQLite copy is not itself an independent trust anchor or backup.


## RuntimeBuilder and StartupSequence trust-root enforcement

RuntimeBuilder now accepts an optional shared `TrustRootTransitionChain`
alongside the existing Audit and TSA registries. Supplying any trust-chain
dependency requires the complete trio; both registries must expose and be
bound to the exact same chain object. The builder verifies the transition
chain, Audit registry, TSA registry, and current root before constructing
Runtime dependencies. `require_trust_root_chain=True` makes this trio
mandatory and rejects startup before context construction when absent.

The verified chain and registry references are retained in RuntimeContext.
StartupSequence repeats the integrity checks at environment validation before
SecurityManager initialization, closing the gap between object construction
and actual Runtime startup. This is an opt-in enforcement mode; existing
legacy pinned-root deployments remain compatible until explicitly migrated.

The timestamp resolver remains deployment-owned and must independently
validate timestamp evidence bound to each root-signed payload/signature. A
resolver that simply trusts the record's self-reported timestamp is not
production-safe. The current RuntimeBuilder gate validates shared-chain
identity and registry integrity; it does not provision trust roots, timestamp
services, remote immutable backups, or deployment secrets.

Regression coverage is added to
`test_runtime_builder_checkpoint_freshness.py` for complete dependency
binding, missing/partial configuration, mismatched registry chain, integrity
failure, required-mode rejection, and StartupSequence revalidation.


## RuntimeBuilder trust-root integrity gate

`RuntimeBuilder.build()` accepts an optional shared `trust_root_chain`,
`audit_key_registry`, and `tsa_key_registry`. When
`require_trust_root_chain=True`, all three are mandatory. Before building the
Runtime, the builder verifies the transition chain, confirms both registries
are bound to that exact chain object, verifies each registry's integrity, and
resolves the current root. Partial or mismatched configuration fails closed.
The verified references and required-mode flag are retained in RuntimeContext.

`StartupSequence._validate_environment()` repeats the trust-chain and registry
integrity checks before continuing startup. This catches tampering or loss of
integrity between initial construction and Runtime startup. The legacy mode
remains unchanged when the new option is not enabled and no chain is supplied.

The registries must be instantiated with the same `TrustRootTransitionChain`
and a production-safe, independently trusted timestamp evidence resolver.
The builder checks object binding and registry integrity; it does not itself
validate the resolver's external TSA service configuration or prove that its
timestamps are independently anchored. Production boot must keep the bootstrap
public key pinned out of band and protect transition storage/nonce persistence
independently. This gate is an integrity gate, not a replacement for trusted
identity authentication, TSA freshness enforcement, or external backup.

Regression coverage in `test_runtime_builder_checkpoint_freshness.py` includes
required dependency absence, partial configuration, mismatched registry chain,
integrity failure, and startup revalidation.


## Independent Trust Root Recovery Bundles

`TrustRootTransitionChain.export_recovery_bundle()` exports the pinned
bootstrap public key, every canonical cross-signed transition, the current
sequence and root digest, a digest over the transition history, and a
checkpoint signed by the current root. The export verifies the local chain
first and requires the current root's private key to sign the checkpoint.

`verify_recovery_bundle()` independently reconstructs the complete
transition history from a deployment-pinned bootstrap public key. It checks
canonical payloads, contiguous sequence numbers, predecessor digests,
monotonic effective/recorded times, both transition signatures, transition
digests, current-root checkpoint signature, and an optional minimum sequence.

The `expected_min_sequence` is only meaningful when obtained from storage
outside the database and outside the recovery bundle—for example, an
independently controlled append-only witness or offline recovery record.
Passing zero provides cryptographic consistency but cannot detect restoration
of an older, internally valid snapshot. This code exports and verifies bundles;
it does not itself publish them to independent storage, manage offline key
custody, or implement automatic database restore. Operators must retain
multiple bundle generations, protect the pinned bootstrap key out of band,
and test recovery procedures before relying on them operationally.

### PostgreSQL-backed Independent Witness checkpoint storage

`independent_witness_service.py` now provides
`PostgreSQLExternalCheckpointStore` alongside the existing
`SQLiteExternalCheckpointStore`. The PostgreSQL adapter accepts an injected
DB-API connection factory, so the implementation does not own credentials or
import a specific driver. Deployments should configure TLS certificate
verification and keep schema migration credentials separate from runtime
credentials.

Provision the singleton table through a controlled migration:

```sql
CREATE TABLE brahma_external_audit_checkpoints (
    singleton SMALLINT PRIMARY KEY CHECK (singleton = 1),
    event_count BIGINT NOT NULL CHECK (event_count >= 0),
    head_hash CHAR(64) NOT NULL,
    checkpoint_json TEXT NOT NULL
);
```

Writers use one conditional `INSERT ... ON CONFLICT DO UPDATE ... WHERE`
statement as the atomic monotonic compare-and-set. The update is accepted only
when the incoming event count is greater and the audit head differs. A
follow-up read classifies a stale write, exact idempotent replay, same-sequence
equivocation, or an invalid sequence advance that reuses the same head hash.
Database errors roll back and propagate; connections are always closed.
`get_latest()` reads the retained JSON checkpoint. The adapter can be passed
directly to `publish_recovery_audit_checkpoint()` and
`verify_latest_external_audit_checkpoint()`.

Tests exercise the SQL compare-and-set contract with a DB-API test double.
These tests do not replace a live PostgreSQL integration test. Production
qualification must still verify behavior against the supported PostgreSQL
version and driver, including concurrent writers, TLS configuration,
least-privilege grants, backups, independent administration, and restore/anti-
rollback controls. A PostgreSQL database is not automatically WORM storage;
administrators able to rewrite or restore its data remain inside the trust
boundary. Keep the witness signing key outside this database and independently
protect the database's backup and administrative plane.

### Runtime Recovery Enforcement integration boundary (audit finding)

The current RuntimeBuilder enforces external audit-checkpoint verification and,
when configured, TSA freshness during Runtime construction/activation. It does
not itself execute recovery operations. The Independent Witness Service
currently exposes bundle attestation, Dual-Control authorization consumption,
and tamper-evident recovery-authorization audit APIs, but inspection of the
RuntimeBuilder and protected Runtime facade contracts found no existing
recovery-specific execution hook that composes those checks.

Do not attach recovery authorization to the ordinary agent `execute()`
dispatch: that would conflate agent task execution with privileged state
restoration. The next integration must introduce or reuse a narrowly scoped
recovery operation boundary, and its caller must not be able to bypass the
gate by invoking the underlying restore implementation directly.

Required recovery gate order:

1. Validate the recovery bundle schema and compute its canonical SHA-256.
2. Verify the exact bundle's two distinct Dual-Control approvals and consume
   the authorization exactly once.
3. Verify the Independent Witness attestation signature, nonce/challenge,
   key identity/version, bundle digest, and checkpoint sequence.
4. Verify the signed external audit checkpoint against the local append-only
   recovery authorization audit; reject rollback, divergence, or equivocation.
5. Verify checkpoint-bound TSA freshness against the configured trust-root
   chain and remote nonce replay store.
6. Only then invoke the recovery executor with the exact verified bundle.
   Any missing dependency, verification error, stale evidence, or failed
   audit append must prevent the executor from being called.

The authorization consumption/audit transaction and the restore side effect
cannot be treated as one atomic database transaction. The integration must
therefore define a durable recovery state machine (for example,
`AUTHORIZED -> EXECUTION_STARTED -> EXECUTED`, with an explicit
`FAILED/REQUIRES_RECONCILIATION` outcome), idempotency key, and crash-recovery
semantics before enabling production restores. A process crash after
authorization consumption but before restore completion must never silently
re-enable the same authorization or leave the caller believing the restore
completed.

This is an architecture boundary and implementation gap, not a claim that
Runtime Recovery Enforcement is already active. The next code milestone is to
implement the recovery-only executor facade and its fail-closed state machine,
then test bypass attempts, replay, crash windows, and end-to-end restore gating.

### Durable recovery execution state machine

The Independent Witness Service now persists recovery execution state separately
from the authorization-consumption audit. The new
`begin_recovery_execution()` transition accepts only an already-consumed
authorization whose recorded bundle digest exactly matches the supplied
canonical recovery bundle. It binds a caller-supplied idempotency key and
moves the authorization to `EXECUTION_STARTED` in one SQLite transaction.
Unique constraints prevent a second start for the same authorization or
idempotency key.

After the external recovery executor has completed and independently
confirmed its result, the caller may invoke
`complete_recovery_execution()` with the exact bundle and a SHA-256 result
digest to transition to `EXECUTED`. A started operation whose outcome is
uncertain can instead be moved to `REQUIRES_RECONCILIATION`; the reason is
persisted and that authorization cannot be completed or restarted in place.
`get_recovery_execution_state()` exposes the durable state for restart-time
reconciliation.

Important boundary: these APIs implement the durable state ledger, not the
recovery executor itself and not the full end-to-end gate. The caller must
verify the witness attestation, external audit checkpoint and TSA freshness
before beginning execution. The restore implementation must be reachable only
through a protected facade; direct access to the underlying restore primitive
would bypass this ledger. A crash after `EXECUTION_STARTED` must be treated
as an uncertain side effect and quarantined for reconciliation, not retried
blindly. Production use still requires an independently authenticated executor
result, protected database custody, and crash-window integration tests.


### Dual-control policy administration gateway

`DualControlPolicyAdministrationGateway` is the administrative entry point for
recovery policy mutations. It requires exactly two distinct trusted Ed25519
administrator signatures for policy activation, policy disablement, and
emergency-stop activation. Signatures bind the action and canonical payload
digest, have a bounded validity interval, and carry durable one-time approval
IDs. Replay IDs are consumed before the registry mutation; if the mutation
fails, fresh approvals are required. No emergency-stop deactivation operation
is exposed. The registry's direct mutation methods remain privileged internal
APIs: production callers must expose the gateway, not the raw registry.
Trusted-key provisioning, key rotation/revocation, authenticated administrator
identity binding, and independent protection/backup of the replay database
remain deployment responsibilities.


### Administrator key lifecycle integration for policy approvals

The policy administration gateway can now use the existing
`SQLiteOperatorKeyLifecycleRegistry` instead of a static public-key map.
Lifecycle-mode approvals include the administrator's active `key_version`;
the gateway resolves the currently active key at verification time and rejects
unknown, expired, revoked, or superseded versions. Key registration, rotation,
and revocation continue to use the existing hash-chained lifecycle audit.
Tests cover active-key approval and rejection after key rotation/revocation.
This binds the cryptographic operator identifier to the key registry; it does
not by itself prove that the identifier belongs to a human identity provider.
An authenticated OIDC/IdP subject-to-operator binding and protected
administrative provisioning remain separate deployment requirements.


### OIDC-bound policy administrator approvals

The dual-control policy gateway now supports an OIDC identity-verification mode.
Each administrator approval envelope must carry a signed RS256 identity token
from the configured issuer, with the configured audience, current validity
window, unique token ID, and an `approval_sha256` claim bound to the exact
Ed25519-signed policy approval. The immutable OIDC issuer/subject binding maps
the authenticated subject to a BRAHMA operator ID; the active operator key and
key version are then resolved from the existing lifecycle registry. Both
administrators must pass this chain independently. OIDC token IDs are consumed
in the verifier's durable replay database, while approval IDs are consumed by
the policy gateway. Deployment must protect both databases and provision
issuer discovery/JWKS through a validated TLS configuration provider. This
does not replace human administrator onboarding, recovery procedures, or
independent protection of the identity-provider account.


### OIDC subject revocation and fail-closed audit integrity

OIDC subject bindings now have a hash-chained audit log recording binding and
revocation events. Subject resolution refuses to proceed if the audit chain is
invalid, so a revoked subject is denied on subsequent token verification by
all gateway instances sharing the same SQLite registry. Revocation and its
audit event are committed in one immediate SQLite transaction. The recovery
policy registry also checks its hash chain before policy activation,
disablement, emergency-stop mutation, and policy evaluation; integrity failure
fails closed. The guarantee is shared-database visibility, not instantaneous
push invalidation to gateways using independent database replicas. Production
deployments must use a single strongly consistent registry or a separately
designed revocation distribution mechanism, and must protect SQLite files and
backups against rollback or replacement.


### Atomic policy approval consumption and mutation

The policy-administration gateway now stores consumed approval IDs in the
policy registry's SQLite database and performs approval-ID insertion, policy
row mutation, and hash-chained policy audit append in one
`BEGIN IMMEDIATE` transaction. SQLite serializes competing writers, so two
concurrent requests reusing the same approvals cannot both mutate policy.
A failed policy insert rolls back approval consumption as well. Regression
coverage exercises concurrent duplicate submissions and an injected database
trigger failure followed by a successful retry. This atomicity applies to
policy approval IDs and the policy mutation in this database. OIDC identity
tokens are still consumed by the separate OIDC verifier replay database;
therefore the complete OIDC-token plus policy-mutation workflow is not yet a
single cross-database atomic transaction. Deployments requiring that stronger
guarantee need a shared transactional store or a durable authorization
workflow/outbox protocol.


### Unified OIDC replay and policy mutation transaction

For policy-administration flows using the OIDC verifier, the gateway now
consolidates previously consumed OIDC token IDs into the policy registry's
SQLite database and directs subsequent policy-admin token verification to
that database. The verifier can validate an identity token and return its
issuer, token ID, and subject without consuming the token. The gateway then
checks and inserts both OIDC token IDs and Ed25519 approval IDs in the same
`BEGIN IMMEDIATE` transaction as the policy mutation and audit append.
Consequently, a failed mutation rolls back both forms of replay consumption,
and a concurrent reuse cannot commit a second mutation. This guarantee covers
the policy-administration OIDC method; the separate recovery reconciliation
OIDC verification path continues to use its configured replay database and
is not yet part of this atomic policy transaction. Existing replay records
are copied during gateway initialization; operators must back up both
databases before upgrade and ensure no older gateway process continues to
write to the former replay database during migration.


### Operator key lifecycle audit fail-closed resolution

The durable operator key lifecycle registry now verifies its hash-chained
lifecycle audit in the same read connection before resolving either an
operator's active public key or its active key record. If any lifecycle event
has been altered, removed, or reordered in a way that breaks the chain,
resolution raises a permission error instead of trusting the current
`ACTIVE` database row. This protects both recovery dual-control verification
and OIDC-bound policy administrator key resolution, which reuse these lookup
methods. Regression coverage tampers with a registered-key event and confirms
that both lookup APIs fail closed. This detects audit-chain inconsistency; it
does not independently prevent a privileged database administrator from
rewriting the entire database and recomputing the chain. External checkpoints,
restricted database custody, and anti-rollback backups remain required.


### Independent external anchoring for operator key lifecycle

`SQLiteOperatorKeyLifecycleRegistry` can now be configured with an
independently administered checkpoint store implementing
`put_if_newer` and `get_latest`. The registry publishes a checkpoint containing
the verified lifecycle event count and audit head hash. When this integration
is configured, both public-key resolution APIs require the local hash chain
to match the externally retained checkpoint exactly; an unanchored extension,
truncation/rollback, or altered local history fails closed. The included
`SQLiteExternalCheckpointStore` is a reference compare-and-set adapter for
development or single-host use only. Production deployments should use the
existing PostgreSQL external checkpoint adapter or a separately administered
WORM/remote service with protected signing keys, access controls, and backup
retention. A hash checkpoint detects divergence but is not, by itself, a
cryptographic signature or protection against compromise of both stores.


### Ed25519-authenticated external lifecycle checkpoints

The optional `SignedExternalCheckpointStore` wrapper authenticates the
external monotonic checkpoint envelope with Ed25519. It pins a trusted public
key, key ID, and key version; signs the canonical checkpoint payload before
publication; and verifies the signature and signer identity before returning
a checkpoint to the operator key registry. A modified checkpoint payload or
unknown signer identity fails closed during key resolution. The private
checkpoint signing key must be held outside the registry and checkpoint
databases (prefer HSM/KMS custody). The initial adapter uses a pinned key and
version; automated signing-key rotation and revocation remain a separate
governance operation and must not be inferred from the registry's own audit.


### Checkpoint signer rotation and revocation

`SignedExternalCheckpointStore` now accepts an out-of-band trusted signer
set keyed by `(key_id, key_version)`, plus an explicit revoked-signer set.
A newly configured writer can sign with a higher key version while retaining
the old public key for verification of an already-published checkpoint.
Revoked signers are rejected even when their public keys remain in the trust
set. Rotation requires the new public key to be provisioned through an
independent trust channel; this API does not itself establish that trust.
Regression tests cover old-checkpoint verification after rotation, signing
with the new version, and rejection of a checkpoint signed by a revoked key.


### PostgreSQL persistence for signed external checkpoints

The existing `PostgreSQLExternalCheckpointStore` persists the complete canonical
checkpoint envelope, including `key_id`, `key_version`, and Ed25519
`signature`, rather than stripping signer metadata. It uses a monotonic
atomic UPSERT and rejects rollback, same-sequence equivocation, and sequence
advancement without a changed audit head. The signed wrapper verifies the
retrieved envelope before the operator key registry accepts its checkpoint.
Tests cover signed envelope round-trip and signature-tampering rejection
through the PostgreSQL adapter using a deterministic DB-API test double;
live concurrent PostgreSQL integration remains conditional on
`BRAHMA_TEST_POSTGRES_DSN` and a disposable test database.


### Unified audit trust verification before privileged recovery

`UnifiedAuditTrustVerifier` provides a fail-closed verification boundary
across named security audit registries. It accepts the operator key lifecycle
registry (including its independent signed checkpoint), recovery policy audit,
and OIDC subject-binding audit through their existing verification interfaces.
A missing, malformed, false, or exceptional verification result rejects the
whole trust check and identifies the failing source without returning partial
success. `ZeroTrustRecoveryApprovalGateway` can receive this verifier and
runs it before processing a privileged reconciliation approval. This is an
opt-in integration: deployments must explicitly supply every required audit
source. It verifies source integrity independently; it does not yet create a
single atomic cross-database snapshot or replace each source's own external
checkpoint and custody requirements.


### Signed cross-database trust snapshots

`CrossDatabaseTrustSnapshot` issues a short-lived Ed25519-signed envelope
containing the evidence returned by every configured `UnifiedAuditTrustVerifier`
source. Verification checks signer identity/version, signature, issue/expiry
window, current source evidence equality, and a durable one-time snapshot ID
before consuming it. `ZeroTrustRecoveryApprovalGateway` can require this
snapshot on privileged reconciliation instead of performing only an
unversioned audit check. A changed source between issuance and use invalidates
the snapshot; a consumed snapshot cannot be replayed. The snapshot signing key
must be independently provisioned and protected. This is a freshness and
consistency check over sequential source reads, not a distributed transaction
or globally atomic database snapshot; high-assurance deployments still need
source-level monotonic checkpoints and coordinated database isolation.


### Request-bound trust snapshots for privileged recovery

Trust snapshots now carry a signed request context in addition to audit
evidence. The recovery reconciliation gateway derives the expected context
from the authenticated requester, authorization ID, canonical receipt digest,
canonical approval-envelope digest, operation name, and selected policy
version. Snapshot verification requires an exact context match before it is
consumed, so a valid snapshot cannot be transferred to another authorization,
requester, receipt, approval, or policy version. Snapshot issuers must create
the context using the same canonical fields; unbound legacy snapshots are
not accepted by a gateway configured to require snapshots.


### Single-use signed privileged execution grants

`SingleUsePrivilegedExecutionAuthorization` issues Ed25519-signed grants bound
to the exact operation, canonical payload digest, authenticated requester,
two distinct non-requester approver IDs, policy version, verified trust
snapshot ID, and short validity window. The execution gate validates all
bindings and the signature, then durably consumes the grant ID before calling
the executor. A replay or substitution is rejected. Both successful and
failed executor outcomes produce a signed completion receipt containing the
grant and request bindings plus a result digest. Executor failures remain
consumed and must be reconciled; they are never automatically retried.

The grant authority is a lower-level primitive: deployments must issue grants
only after independently validating the dual-control signatures and trust
snapshot, and must keep its signing key and execution entry point inside the
trusted recovery service boundary. The receipt records the gate's outcome; it
does not by itself prove an external restore target reached the intended state.


### Execution-grant enforcement at the recovery IPC boundary

`ExecutionAuthorizedRecoveryIPCHandler` is the grant-enforcing IPC adapter for
privileged recovery. It requires an authenticated IPC principal and an exact
payload schema containing a signed execution grant. The grant authority checks
the grant against the canonical recovery request payload, operation identifier,
authenticated principal, expiry, policy/snapshot bindings and its durable
single-use ledger before invoking the protected facade. Missing grants,
schema substitutions and request-clock mismatches are rejected before facade
execution. The handler returns the signed completion receipt produced by the
execution authority.

The handler is an application boundary, not a replacement for transport
security: the Unix socket adapter must continue to enforce peer UID policy,
and the IPC authenticator keys must remain isolated to trusted service
identities. The authority's grant issuer must independently validate dual
control and trust evidence before issuing grants. This integration does not
claim that a receipt independently proves the external restore target's
resulting state.


### Verified privileged execution grant issuance

`VerifiedPrivilegedExecutionGrantGateway` is the higher-level issuance path
for privileged recovery grants. It requires an independently verified recovery
receipt, exactly two distinct signed approvals bound to the same recovery
authorization and receipt digest, a trusted risk classification accepted by
the active policy registry, and a signed cross-database trust snapshot whose
context binds the operation, requester, exact payload digest, receipt digest,
approval-envelope digest, approver identities, and policy version. Only after
all checks succeed does it call the lower-level Ed25519 grant signer.

The approval verifier must be configured with trusted operator keys or the
durable operator key lifecycle registry. The receipt verifier and risk
classifier are deployment trust dependencies and must be independently
implemented; this gateway does not infer their trustworthiness. Trust snapshot
consumption is intentionally one-time, so a failed later issuance step requires
a fresh snapshot. The lower-level `issue()` method remains a signing primitive
and must not be exposed directly to untrusted callers.


### Crash-safe privileged execution grant journal

The single-use execution authority now persists an explicit journal alongside
its consumed-grant ledger and signed completion receipts. A grant is recorded
as `EXECUTION_STARTED` in the same SQLite transaction that consumes it,
before the privileged executor is invoked. After the executor returns, the
signed receipt and `RECEIPT_CREATED` state transition are committed together
in one transaction.

At startup, `reconcile_incomplete(now=...)` moves any remaining
`EXECUTION_STARTED` records to `QUARANTINED` with the reason
`PROCESS_CRASH_OR_INCOMPLETE_RECEIPT`. It never retries the executor.
`get_execution_state(grant_id)` exposes the durable state for controlled
operator review. A quarantined grant remains consumed, so replay is rejected.

This journal makes the uncertainty window visible and fail-closed; it cannot
prove whether an external side effect occurred before a process crash. Operator
reconciliation must inspect the restore target and supporting evidence before
any separately authorized corrective action. Receipt persistence is atomic
with the journal transition, but external executor side effects are not part
of the SQLite transaction.


### Fail-closed startup reconciliation across recovery ledgers

The grant-enforcing IPC handler now performs a coordinated startup gate before
the daemon can accept privileged recovery requests. It first quarantines
incomplete execution-grant journal entries, then runs the existing witness
recovery quarantine, verifies the IPC key lifecycle audit hash chain, and
checks execution-journal consistency. Completed journal entries are checked
against their persisted receipt content and Ed25519 signature. Any invalid
audit chain, missing or mismatched receipt, unknown journal state, or
unreconciled started execution raises a startup error and leaves the service
closed.

The journal consistency check intentionally treats legacy consumed-grant rows
without a journal row as pre-journal history; it does not silently infer a
completion state for them. The gate verifies only the IPC key lifecycle chain
available in this handler and the grant execution journal; other audit stores
must be independently reconciled by their owning services. This gate does not
prove external restore side effects and does not retry quarantined work.


### Signed correlation-bound recovery security audit reports

`SignedRecoverySecurityAuditReport` produces a compact Ed25519-signed report
from the configured `UnifiedAuditTrustVerifier` sources. Each report carries a
unique report ID, generation time, caller-supplied correlation ID, verified
source names, source evidence, and signing key ID/version. The verifier checks
the canonical report digest and Ed25519 signature, so modifications to report
metadata or evidence are detected.

The report is a point-in-time attestation of the configured verifiers'
returned evidence. It does not automatically query every audit database,
merge raw event streams, or prove external restore effects. Deployments must
configure each required source explicitly; omitting a source means its
integrity is outside this report's scope. Correlation IDs must be propagated
consistently by the trusted caller across the originating IPC and recovery
operations.


### Correlation-bound security event ledger

`SecurityEventCorrelationLedger` stores append-only event records grouped by a
caller-supplied correlation ID. Each record includes a per-correlation sequence,
unique event ID, event type, trusted source label, timestamp, canonical payload
digest, previous-event hash, and current event hash. Payload contents are not
copied into this ledger; only their SHA-256 digest is retained.

The append operation uses a SQLite immediate transaction to serialize sequence
allocation. Repeating an identical event ID and content is idempotent; reusing
an event ID with different content is rejected. Timestamp regression within a
correlation is rejected. The verifier recomputes each per-correlation hash
chain and reports integrity failures; `events()` returns the ordered event
metadata for investigation.

The ledger is an audit primitive, not automatic instrumentation. Trusted
components must explicitly append their lifecycle events and propagate the
same correlation ID. A local SQLite hash chain is tamper-evident, not
tamper-proof against an attacker who can rewrite the entire database; external
checkpoints, access controls, backups, and independent verification remain
necessary. Event timestamps rely on the trusted caller's clock.


### Mandatory correlated event instrumentation at recovery IPC

`ExecutionAuthorizedRecoveryIPCHandler` now requires an injected
`SecurityEventCorrelationLedger`. The authenticated IPC payload schema
includes a caller-provided correlation ID, and the exact request payload
(including that ID) is passed to the single-use execution authority for grant
digest verification. The handler appends lifecycle events for IPC
authentication, grant consumption, restore start, and restore completion or
failure. All events use the same correlation ID. If an append fails, the
executor is not invoked or the execution authority records a failed attempt;
the handler does not silently bypass the ledger.

Startup reconciliation now verifies the entire configured event ledger in
addition to the IPC key audit chain and execution-grant journal. Any ledger
integrity failure keeps the service closed. The event ledger is therefore a
mandatory runtime dependency for this handler, not an optional observer.

Important limitation: the event ledger and restore target are separate
resources. If the external restore succeeds but the subsequent completion
event append fails, the grant authority may persist a failed outcome even
though an external side effect occurred. This uncertainty must be reconciled
against the restore target; do not automatically retry the consumed grant.
A transactional outbox or an independently queryable idempotent restore
receipt is a required follow-up for stronger cross-resource consistency.


### Durable recovery execution outbox

The single-use execution authority now persists a recovery execution intent in
`recovery_execution_outbox` in the same SQLite transaction that consumes the
grant and creates the `EXECUTION_STARTED` journal row. The intent binds the
grant ID, operation, authenticated requester, exact payload digest, and
correlation ID. Its initial state is `PENDING`.

When the executor returns or raises, the authority persists the signed
completion receipt, updates the execution journal, and transitions the outbox
to `COMPLETED` or `FAILED` in one SQLite transaction. The outbox retains the
result digest, not the potentially sensitive result body. Startup reconciliation
moves a pending outbox record to `QUARANTINED` alongside an incomplete journal
entry; it never automatically retries a consumed grant. The journal consistency
verifier now requires a matching outbox row and checks its state, outcome, and
result digest against the signed receipt.

`get_outbox_state(grant_id)` exposes the durable intent and state for
investigation. This is a local transactional outbox for the grant authority's
database; it is not a distributed transaction with the external restore target
or the separate event-correlation database. A crash after an external side
effect but before the authority commits its completion transaction remains
ambiguous and requires querying the restore target using its idempotency key.
A future reconciler must only observe and reconcile external state; it must not
replay a consumed grant or repeat a restore automatically.


### External recovery reconciliation for quarantined execution outbox

`SingleUsePrivilegedExecutionAuthorization.reconcile_quarantined_execution()`
adds an evidence-based resolution path for an outbox item quarantined after an
incomplete execution. It requires an independently verified external receipt
and a separate dual-control verifier. The dual-control verifier receives the
grant ID, exact external-receipt digest, and reconciliation time, allowing the
deployment's trusted approval service to verify approval bound to that receipt.

The external receipt must bind the quarantined grant, operation, requester,
payload digest, and observation time. An `EXECUTED` receipt records
`RECONCILED_EXECUTED` and its external result digest. A `NOT_EXECUTED` receipt
records `REAUTHORIZATION_REQUIRED`; the execution journal remains quarantined
and the original grant remains consumed. Neither outcome retries the restore.
The reconciliation evidence is stored in a separate append-only hash chain and
included in journal consistency verification.

This method deliberately accepts verifier callables rather than implementing
an external restore-target protocol. Production deployments must supply
verifiers backed by independently authenticated target evidence and a
cryptographically verified dual-control approval service; test callbacks or
self-asserted receipt fields are not production trust anchors. The local
reconciliation hash chain is tamper-evident but not tamper-proof against full
database rewrite, and should be externally checkpointed. A reconciled
external receipt is not the same artifact as the execution authority's own
signed completion receipt.


### Read-only external recovery evidence adapter

`ExternalRecoveryEvidenceAdapter` provides a deployment-injected, read-only boundary for querying an external restore target after a local execution is quarantined. The deployment must supply an authenticated status-query function, a cryptographic receipt verifier, and an explicit trusted target-ID allowlist. The adapter verifies that the signed receipt binds the exact target, idempotency key, grant, operation, requester, and payload digest; it also rejects future observation timestamps and ambiguous outcomes.

The adapter does not execute restore operations, does not retry consumed grants, and does not itself approve reconciliation. Its output is verified evidence for the existing reconciliation flow; the independent dual-control verifier remains mandatory there. The adapter is intentionally transport-agnostic because this repository does not define a concrete production restore-target API or key-distribution contract. A deployment must implement and test those trust anchors before production use.

The adapter contract tests cover successful observation, target allowlisting, exact-intent binding, invalid receipt verification, and future timestamps. These are source-level tests added to the existing test module; execution results must be obtained from the repository's CI or a local test environment.


The adapter now also exposes reconcile(...), which reads the existing durable outbox state, refuses any item that is not QUARANTINED, obtains target evidence through the read-only status query, and forwards that exact receipt into reconcile_quarantined_execution(). The authority's existing independent receipt and dual-control checks remain in force. The idempotency key must be the value durably bound in the intent (or the grant ID default); the adapter does not invent or rotate it. This is an integration seam, not a production target client: deployments must provide the authenticated query, trusted target allowlist, receipt-signature verifier, and independent dual-control verifier.


### Recovery reconciliation hardening: stable idempotency and replay rejection

The privileged execution outbox now persists an explicit idempotency_key equal to the single-use grant ID in the same durable intent record. This gives the external status adapter a stable key to query after a crash; deployments must use this same key when dispatching the restore operation. The adapter requires the queried key to equal the key in the intent. The reconciliation authority already serializes the state transition in a SQLite IMMEDIATE transaction and only accepts QUARANTINED rows; a new regression test confirms a second reconciliation attempt is rejected after the first transition. The new test is source-added but has not yet been executed in a local or CI test run.


### Cross-process recovery reconciliation regression coverage

A process-concurrency regression test now starts two independent worker processes,
each constructing its own execution-authority instance against the same SQLite
database. A process barrier aligns both reconciliation attempts against one
quarantined grant. The test requires exactly one `RECONCILED_EXECUTED` result,
one rejected competing attempt, a single persisted outbox transition, and one
valid reconciliation-chain event.

This extends the earlier thread-level test: it exercises SQLite's inter-process
locking and transaction arbitration rather than sharing one authority instance
across threads. The test still uses verifier doubles, so it does not validate
production receipt signatures, dual-control approval infrastructure, external
restore-target behavior, or multi-host database deployment. CI execution is
required before treating the regression as validated.


### Concurrent recovery reconciliation regression coverage

A concurrency regression test now drives two threads through the same quarantined
execution reconciliation using a barrier so both attempts begin together. It
asserts that exactly one transaction can move the outbox to
`RECONCILED_EXECUTED`, the competing attempt is rejected, and the append-only
reconciliation chain contains exactly one valid event. This validates the
SQLite `BEGIN IMMEDIATE` serialization and conditional outbox state transition
at the service boundary. The test uses verifier doubles and therefore validates
local concurrency/state invariants, not production receipt cryptography or
external restore-target behavior; CI must execute it before the change is
considered validated.


### Post-reconciliation journal consistency assertion

The cross-process reconciliation regression now also checks the durable journal/outbox relationship after both workers finish. In addition to requiring one successful transition and one rejected competitor, it verifies that the consumed grant remains recorded, the outbox reflects the reconciled outcome, and the journal consistency verifier accepts the resulting durable state. This guards against a concurrency test passing while leaving a mismatched or unverifiable durable record. The assertion is covered by CI run #2135.


### Conflicting recovery receipt replay regression

The reconciliation suite now covers a conflicting second receipt after a valid first reconciliation. The test first records a `NOT_EXECUTED` outcome, then attempts to replay the same grant with an `EXECUTED` outcome and a result digest. The second attempt must be rejected because the grant is no longer quarantined; the outbox state must remain `REAUTHORIZATION_REQUIRED`, the reconciliation chain must still contain exactly one valid event, and journal consistency must remain valid. This verifies state-machine replay rejection for conflicting evidence at the authority boundary. Receipt and approval verifier functions in this regression are test doubles, not production cryptographic integrations.


### External recovery receipt Ed25519 verification regression

The external recovery evidence adapter suite now includes a cryptographic integration test that generates an Ed25519 key pair, signs the canonical receipt body, and verifies the signature using the public key. The test then alters a signed receipt field without resigning and requires verification to fail before evidence can be accepted. This exercises the adapter against the real Ed25519 primitive rather than a verifier stub. It remains a test-key integration check; production key custody, rotation, trusted-target provisioning, and the external status API contract remain deployment responsibilities.


### Ed25519 receipt test CI correction

The first CI execution of the real Ed25519 receipt test exposed a test-only error: the tamper-verification callback caught InvalidSignature without importing that exception in the test module. The test now imports cryptography.exceptions.InvalidSignature explicitly. The production receipt-verification implementation was not changed. The corrected test must pass a fresh CI run before this regression is considered validated.


### Receipt-bound Ed25519 dual-control composition regression

The dual-control verifier tests now compose a real Ed25519-signed external receipt with a separately signed operator approval. The approval is bound to the SHA-256 digest of the complete signed receipt and a specific authorization ID. The regression checks successful verification, rejection when the receipt digest is substituted, and rejection after approval expiry. The receipt signature is verified using its public key and the operator approval is verified using the trusted approver public key. This is a cryptographic composition test; it does not claim a live external target, production key custody, or a complete production reconciliation deployment.


### End-to-end signed recovery reconciliation regression

The privileged execution authorization suite now includes an end-to-end adapter reconciliation scenario using a real Ed25519-signed external receipt and a separately signed dual-control approval. The test seeds a durable quarantined grant and matching outbox intent, exercises the adapter's read-only status query, validates the trusted target and receipt signature, verifies the operator approval against the exact receipt digest and grant authorization ID, then reconciles the outcome. It asserts the expected reauthorization-required state for NOT_EXECUTED, one valid reconciliation event, and valid journal consistency. Keys and status transport are test-local; this does not represent production key custody or a live recovery target.


### Signed EXECUTED recovery reconciliation regression

A complementary end-to-end test now covers an externally confirmed EXECUTED outcome. It seeds a quarantined durable execution, obtains a receipt signed by a test Ed25519 key with a result digest, and binds a separate operator's Ed25519 approval to the exact receipt digest and grant ID. The adapter reconciles the outbox to RECONCILED_EXECUTED, persists the result digest, and verifies the audit chain and journal consistency. The test also attempts a second reconciliation and requires rejection, confirming that the reconciled grant cannot be replayed through the recovery authority. Test-local keys and a stubbed read-only status transport are used; no live external system or production key custody is implied.


### Wrong-key adversarial recovery verification regressions

The external receipt adapter now has an adversarial test that signs a valid receipt with one Ed25519 private key but configures a different trusted public key; the adapter must reject the evidence. The dual-control verifier also has a test that supplies a valid approval signed by the expected operator identity but configures a different trusted public key; verification must fail. These tests distinguish cryptographic key mismatch from malformed signatures and confirm fail-closed behavior at both trust boundaries. Keys are generated locally for tests; production trust-store provisioning remains a deployment concern.


### Recovery identity and idempotency substitution regressions

The external recovery adapter tests now reject receipt substitution across target ID, grant ID, operation, requester ID, and idempotency key while holding the expected durable intent constant. A separate regression passes a caller-supplied idempotency key that differs from the durable intent and asserts that the adapter rejects it before making the external status query. Together these checks exercise the adapter's exact-intent binding and prevent querying a target under a substituted idempotency identity. The verifier is a test double in these field-binding cases; cryptographic signature verification is separately covered by the Ed25519 tests.


### Future-dated signed operator approval regression

The dual-control verifier suite now includes a future-dated approval that is correctly signed by the trusted operator key but has an `issued_at` timestamp later than the verifier's current time. Verification must reject it for invalid timestamps. This isolates temporal validity from signature validity and confirms that a cryptographically authentic approval is not accepted before its declared validity window begins.


## Agent ethics and non-overridable safety controls

The Kernel SecurityManager now separates high-impact actions from
non-overridable safety denials. Canonical actions such as `agent.delegate`,
`agent.create`, `security.policy_mutate`, `system.shell.execute`,
`network.write`, and sensitive external writes require an injected trusted
human-approval provider even when a principal permission and PolicyRule match.

Actions explicitly representing unbounded delegation, self-escalation,
safety-disablement, audit rewriting/deletion, data exfiltration, or covert
surveillance are denied before ordinary policy matching. Wildcard policy rules
and approval references cannot override these denials. Safer bounded operations
must use distinct canonical action identifiers and still pass live SAEL checks.

This is a deterministic enforcement layer, not a complete ethical reasoning
system. It depends on every tool adapter mapping real operations to the exact
canonical action identifiers above; unmapped or misclassified tools can bypass
semantic intent checks. Production rollout therefore requires a reviewed action
catalog, adapter conformance tests, durable audit, independent approval
verification, and red-team testing. Ethical judgement in ambiguous cases must
remain reviewable; agents must not be allowed to rewrite these guardrails.


## BootManager Emergency Stop recovery integration tests

Protected BootManager integration tests now exercise the durable Emergency Stop preflight with real SQLite stop storage and the protected Runtime session composition. A persisted global STOP must prevent Runtime construction. A pending budget revocation that cannot be reconciled must remain pending and also prevent Runtime construction. These tests assert that manager.context remains unset on both denial paths.
