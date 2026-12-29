# PROJECT BRAHMA — AUTHORITY OBSERVABILITY CONTRACT

**Contract ID:** BRAHMA-AUTHORITY-OBSERVABILITY  
**Version:** 1  
**Status:** Initial implementation contract  
**Applies to:** Runtime Authority Monitor and consumers of its snapshots

## 1. Purpose and security boundary

This contract defines the stable, read-only data boundary for displaying
Runtime and per-Agent authority evidence. It is intended for dashboards,
operator reports, diagnostics, and future monitoring integrations.

A snapshot is evidence, not an authorization decision. Consumers MUST NOT
interpret it as a substitute for live Security Authority Enforcement Layer
(SAEL) checks. The Monitor MUST NOT grant, extend, delegate, revoke, resume,
or execute authority.

## 2. Version 1 top-level envelope

Every snapshot MUST contain these fields:

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | Contract version; currently `1` |
| `runtime_session_id` | string or null | Runtime session observed |
| `observed_at` | ISO-8601 string | UTC observation timestamp with timezone |
| `overall_status` | enum | Aggregate operational signal |
| `read_only` | boolean | MUST be `true` |
| `components` | object | Component and per-Agent evidence |

The version 1 overall status enum is `HEALTHY`, `DEGRADED`,
`UNHEALTHY`, `UNKNOWN`, and `EMERGENCY_STOPPED`.

## 3. Component envelope

Each component entry MUST contain a `status`. Component-specific evidence
may be added compatibly. Consumers MUST tolerate unknown additional fields
and MUST treat missing required evidence as unknown, not healthy.

Known component keys currently include:

- `security_manager`
- `emergency_stop`
- `agent_capability_service`
- `agent_authority`
- `agent_budgets`
- `budget_ledger`
- `execution_gateway`

Per-Agent records correlate `agent_id`, `orchestration_id`, delegation
grant, and budget grant. Delegation status and budget status are independent
evidence fields, but a budget MUST NOT be reported as operationally ACTIVE
unless delegation status is verified ACTIVE.

## 4. Status semantics

- `HEALTHY`: required evidence was successfully verified.
- `DEGRADED`: evidence exists but a non-fatal policy or binding condition is
  incomplete.
- `UNHEALTHY`: a verified component failure or integrity failure exists.
- `UNKNOWN`: required evidence is unavailable or could not be verified.
- `EMERGENCY_STOPPED`: an active stop was positively observed. This status
  has aggregate precedence; other component findings remain visible.

An empty Agent list means no Agent bindings were observed; it MUST NOT be
interpreted as proof that the Runtime has no other Agents outside the
observed registry scope.

## 5. Secret minimization and privacy

Snapshots MUST NOT contain capability tokens, signed delegation tokens,
signing/private keys, credentials, authorization headers, or raw secret
material. Identifiers are included only to correlate already-authorized
operator views. Consumers MUST apply their own access control and retention
policy before exposing snapshots outside the trusted Runtime boundary.

## 6. Compatibility and versioning

Within version 1, adding optional fields or component evidence is compatible.
Renaming/removing fields, changing field types, changing status semantics,
or changing the top-level envelope requires a new schema version and an
explicit migration note. Consumers MUST reject unsupported major schema
versions or display them as unknown; they MUST NOT silently coerce them into
a trusted status.

Timestamps describe observation time, not grant issuance, expiry, or event
time. Expiry and event timestamps retain their own source semantics.

## 7. Consumer requirements

Dashboard and report consumers MUST:

1. display `observed_at` and `runtime_session_id`;
2. display `UNKNOWN` distinctly from `HEALTHY`;
3. preserve the emergency-stop signal even if other components are unknown;
4. avoid treating budget capacity as authority;
5. avoid making execution or resume decisions from a snapshot;
6. avoid persisting secrets because none should be present;
7. retain the schema version with stored snapshots.

## 8. Validation

The implementation test suite checks the version 1 envelope, timezone-aware
timestamp, status enum, read-only marker, and absence of prohibited secret
field names. Runtime integration and CI execution remain separate validation
requirements.


## 9. Read API adapter boundary

The framework-neutral `AuthorityDashboardReadAPI` is a read-only facade,
not an HTTP server. A transport adapter (for example, a future FastAPI route)
MUST authenticate the caller and provide a policy-backed `authorize_read`
callback on every request. Missing, false, or failing authorization MUST
deny the request. The facade validates schema version 1 and the read-only
marker, returns detached JSON-compatible data, supports a per-Agent report,
and provides strict JSON export. It MUST NOT expose mutation, resume, grant,
or revoke operations.

Per-Agent reports preserve the distinction between an unobserved Agent
(`UNKNOWN`) and an observed but inactive or unconfigured Agent
(`DEGRADED`). The report is diagnostic evidence, not a live execution
authorization decision. HTTP authentication, authorization policy storage,
rate limiting, transport security, and deployment are responsibilities of
the future transport adapter and remain outside this module.


## 10. Per-Agent report completeness rule

A per-Agent report may be `HEALTHY` only when exactly one authority record
and exactly one budget record exist for the requested Agent, and both are
verified ACTIVE. If both record sets are empty, the Agent is `UNKNOWN`.
If either side is missing, either side contains duplicates, or either
authority/budget status is not ACTIVE, the report is `DEGRADED`. A partial
or ambiguous observation MUST NOT be promoted to a healthy Agent report.


## 11. Read-only delegation tree projection

The Dashboard Read API exposes a delegation forest derived only from the
sanitized orchestration bindings already present in the Authority Monitor
snapshot. It does not query private registry state or create new authority.
The projection includes Agent/orchestration identity, grant identifier,
delegation status, parent relationship, depth, and expiry metadata.

Missing parent references, duplicate orchestration identifiers, and cycles
MUST be surfaced as degraded/ambiguous evidence; the API MUST NOT silently
repair, drop, or re-parent those records. Tree output is an observational
projection, not proof of execution authorization. Every request remains
subject to the read authorization callback.


## 12. Read-only revocation impact analysis

The Dashboard Read API may estimate the impact of revoking a grant using
the current sanitized Agent authority snapshot. It follows observed
parent-orchestration relationships and reports the affected orchestration
IDs, Agent IDs, budget grant IDs, target grant status, and graph evidence
status. This is an estimate over observed bindings only: missing, stale,
ambiguous, or unavailable bindings can make the result incomplete.

The operation MUST NOT call registry revocation, revoke budgets, stop or
resume orchestrations, or otherwise mutate runtime state. It MUST return
`mutation_performed: false` and `read_only: true`. A real revocation
operation remains a separate privileged control-plane workflow that must
revalidate the live grant lineage and obtain required authorization at the
time of action. An impact report is never an authorization token or a
promise that every affected runtime has been stopped.


## 13. Verified delegation audit timeline

The Runtime Authority Monitor may expose a sanitized delegation audit
snapshot only through the trusted Agent Capability Service. The service
obtains events from the durable delegation registry, whose `audit_events()`
verifies the append-only hash chain before returning rows. The snapshot
includes event ID/type, grant and parent grant identifiers, event timestamp,
previous digest, event digest, verified chain head, and event count. It MUST
NOT expose signed grant payloads, credentials, or secret key material.

The Dashboard `get_audit_timeline` operation requires read authorization,
returns events newest-first, supports optional grant filtering and a bounded
limit, and reports `UNKNOWN` with no events when integrity cannot be
verified. A displayed timeline is evidence only; it does not perform
revocation or establish live execution authorization. Hash-chain verification
does not by itself provide external tamper-proof anchoring against an
attacker able to rewrite the entire database and recompute the chain.


## 14. External delegation audit checkpoint

The delegation audit anchor may publish the verified local registry head to
an independently administered PostgreSQL trust domain through
`PostgreSQLAuditCheckpointStore`. The store implements the
`AuditCheckpointStore` compare-and-set contract using the exact prior
`head_digest`; it MUST NOT be treated as interchangeable with the recovery
witness store, whose checkpoint envelope uses `head_hash` and a different
monotonic publication contract.

The PostgreSQL table is provisioned out-of-band using
`ENGINEERING/CORE/IMPLEMENTATION/migrations/001_create_delegation_audit_checkpoints.sql`.
Runtime code MUST NOT create or migrate this table. The connection factory
MUST use an independently administered database and an appropriately
authenticated, encrypted connection. Database credentials MUST remain in
deployment secret management and MUST NOT be included in snapshots or logs.

Initial publication inserts only when no singleton checkpoint exists.
Subsequent publication updates only when the stored digest equals the
caller's expected digest and the candidate event count is greater than the
stored count. A failed compare-and-set is a conflict, not a retry signal to
overwrite the retained checkpoint. Same-count digest disagreement is
equivocation and MUST remain a rollback/integrity failure at the anchor
layer. This adapter provides transactional CAS, not WORM guarantees; the
external database's administration, backup, access control, and retention
controls remain part of the trust boundary.
