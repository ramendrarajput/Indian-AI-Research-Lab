# PROJECT BRAHMA — SECURITY & AUTHORITY ENFORCEMENT LAYER

**Status:** Authentication and authorization foundation implemented on `security/authentication-foundation` (not production security certification)  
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

The new `identity_auth.py` implements local username/password authentication (PBKDF2-HMAC-SHA256), HS256 signed short-lived access tokens, opaque refresh tokens stored as hashes, refresh rotation, token revocation and account disablement. `SecurityManager` now requires a configured principal verifier and checks the signed credential instead of trusting `authenticated=True`. `security_integrations.py` adds SQLite audit persistence and HMAC-signed, short-lived, single-use approvals. OAuth/OIDC federation, managed secret vault integration, tamper-evident external audit, approval user interface, distributed revocation and sandboxing remain future integrations.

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
