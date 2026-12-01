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

The current implementation provides:

- immutable `Principal`, `AuthorizationRequest`, `PolicyRule`, `AuthorizationDecision`, and `AuditRecord` data structures;
- explicit permission **and** policy matching;
- deny-by-default authorization;
- cryptographic verification of signed access-token credentials; a boolean authenticated flag alone is insufficient;
- mandatory approval-provider verification for the configured high-impact action set;
- emergency stop that blocks subsequent authorization requests;
- in-memory and SQLite-persisted audit records for allow and deny decisions;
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

These require an injected ApprovalProvider to verify a signed, short-lived, single-use reference bound to the exact principal, action and resource. The approval primitive must only be exposed to an authenticated operator workflow; no human approval UI is included. If the approval signing key is not configured, these operations are denied.

## 5. Trust and identity boundary

Principal.authenticated is not proof of identity. SecurityManager now requires a credential and a configured verifier, which validates the signed token and checks its subject and permission claims. Never construct a trusted Principal from an untrusted model response, user prompt, web page or tool output.

`identity_auth.py` implements local username/password authentication (PBKDF2-HMAC-SHA256), HS256 short-lived access tokens with issuer/audience/time validation, hashed rotating refresh tokens, immediate access-token revocation, account disablement, password change, permission-change invalidation and per-username login throttling. `security_integrations.py` separates the runtime approval verifier from an operator-side issuer and provides SQLite audit persistence. `security_boundary.py` supplies fail-closed adapters for tools, memory and event publishing. These adapters must wrap the actual objects before those objects are exposed to agents; unwrapped code paths are not protected.

## 6. Runtime lifecycle

1. RuntimeBuilder constructs SecurityManager with no grants by default, wires SQLite audit, and loads the identity verifier only when BRAHMA_AUTH_SIGNING_KEY is configured. An optional trusted JSON policy file is loaded through BRAHMA_AUTH_POLICY_FILE.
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

RuntimeBuilder configures a SQLite audit sink by default. SQLite provides durable local records, but it is not tamper-evident or a substitute for a remote append-only audit service. Audit records must not contain secrets or raw sensitive payloads.

If a configured audit sink fails, an allow decision is converted to denial. Denial records are retained locally; production deployments must alert if durable audit delivery fails.

## 9. Testing

Run the focused tests from the implementation directory/package context:

```bash
python -m unittest discover -s ENGINEERING/CORE/IMPLEMENTATION -p test_*.py -v
```

The test suite covers authentication/token lifecycle, stale permissions, login throttling, approval verification, audit persistence, and fail-closed tool/memory/event adapters.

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

**Implemented in this branch:** local password authentication, signed access JWTs, rotating refresh tokens, access/refresh revocation, account disablement, verified-principal enforcement, optional trusted policy loading, SQLite audit, signed one-time approvals, emergency stop, RuntimeBuilder wiring, tests and CI.

**Still not production-complete:** OAuth/OIDC, MFA, managed secret vault/key rotation, remote tamper-evident audit, authenticated approval UI, universal enforcement at all runtime execution boundaries, sandboxing and independent security assessment.

Do not describe the Runtime as fully secured until these gaps are closed and verified.
