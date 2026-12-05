# Project BRAHMA — Security Engineering

Security is a first-class engineering mission of Project BRAHMA.

## Domains

- [AI Defensive Cybersecurity](AI_DEFENSE/README.md): defensive telemetry analysis, threat assessment and governed response research.
- [Kernel Security & Authority Enforcement](../CORE/KERNEL/18_SECURITY_AUTHORITY_ENFORCEMENT.md): authorization and authority boundary for protected Runtime operations.

## Engineering rule

Detection, authorization and response are separate responsibilities. A threat monitor may produce evidence-based assessments and recommendations; it must not grant itself authority or execute disruptive actions. Protected response operations must pass through the Kernel Security & Authority Enforcement Layer and the applicable human/operator approval policy.

All testing must be limited to BRAHMA-owned systems or environments with explicit authorization.


## Memory security implementation

Memory-specific security controls are documented in [Memory Security, Classification & Deduplication](../MEMORY/README.md).

Current implemented controls on the agentic execution branch include:

- shared `MemoryClassification` values (`INTERNAL`, `CONFIDENTIAL`, `RESTRICTED`);
- a validated classification field persisted by SQLite with a legacy-schema migration;
- `VerifiedMemoryGateway` write authorization for verified outcomes;
- `MemoryAccessFacade` per-record `memory.update` and `memory.delete` authorization with a separate durable SQLite mutation journal;
- `AuthorizedMemoryGateway` per-record `memory.read` authorization;
- SQLite-backed read-decision audit, with fail-closed behavior if an allowed read cannot be audited;
- deterministic SHA-256 fingerprints and a SQLite unique index for records carrying a dedupe key.

These controls apply when the corresponding gateway is used. Direct LongTermMemory and SQLite APIs are not yet universally SAEL-enforced. This is an explicit open security gap, not a completed system-wide isolation guarantee.

## Next security milestone

Introduce a Runtime-owned policy-aware Memory facade, route public read/write/update/delete operations through it, add durable write/update/delete audit events, and test that untrusted Agents cannot access raw storage handles.


## Runtime-bound Memory facade

`RuntimeContext.bind_memory_access()` now offers an explicit integration path from a trusted authenticated `Principal` and the Kernel `SecurityManager` to `MemoryAccessFacade`. The facade mediates authorized reads, verified writes, updates, deletes, and aggregate summaries. Reads require durable SQLite read-audit success. Updates and deletes require separate SAEL actions and a durable mutation-intent audit before the storage operation; a later outcome event records success or failure.

This is opt-in bootstrap wiring; it is not automatically activated by the default `RuntimeBuilder`. Default SecurityManager policy remains deny-by-default. Production authentication and policy configuration are still required. The facade is not a sandbox for hostile Python code in the same process, and direct Memory APIs remain available to trusted internal code.

See [Memory Security, Classification & Deduplication](../MEMORY/README.md) and [Runtime Memory Access](../CORE/IMPLEMENTATION/README.md).
