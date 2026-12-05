# ADR-0001: Runtime-issued Memory Access Facade

- **Status:** Accepted; read/write/update/delete facade implementation in progress verification
- **Date:** 2026-12-05
- **Scope:** Memory capability distribution and mutation audit

## Context

BRAHMA's Memory Engine, LongTermMemory and SQLite storage expose direct methods. An Agent execution authorization decision does not automatically grant access to every Memory resource. Memory reads and writes require separate resource-level decisions and an auditable boundary.

## Decision

Introduce `MemoryAccessFacade` as the narrow capability distributed to Agents. The facade exposes:
- `retrieve(query)` — per-record SAEL `memory.read` authorization and successful SQLite audit write;
- `store_verified(record)` — verified/provenance-bearing `memory.write` authorization;
- `update(record)` — per-record SAEL `memory.update`, classification preservation, and mutation audit;
- `delete(uid)` — per-record SAEL `memory.delete` and mutation audit;
- `summary()` — aggregate counts only.

`RuntimeContext.bind_memory_access()` binds the facade to an authenticated Kernel `Principal` and delegates exact action/resource requests to `SecurityManager`. The Runtime stores the facade in `memory_manager` and the shared-object registry.

## Consequences

- Agents can be given narrow Memory capabilities without receiving public raw storage properties.
- The Kernel remains deny-by-default; no permission is inferred from successful agent execution.
- Read results are withheld if their durable audit write fails.
- Update/delete mutations require a durable `pending` audit event before touching storage, followed by an outcome event.
- Classification cannot be changed through the facade's update operation.
- Verified writes retain task identity, agent identity, classification and provenance.
- The default RuntimeBuilder remains unconfigured and does not automatically issue the facade. Authentication and trusted policy bootstrap are prerequisites.

## Limitations and follow-up

This is not a sandbox against malicious Python code in the same process. Direct MemoryEngine, LongTermMemory and SQLite APIs remain available to trusted internal code. Every agent integration must be migrated to receive only the facade. Extend audit coverage to verified writes and all direct internal Memory operations; reconcile pending mutation events after crashes; add policy versioning, cross-process concurrency tests and provenance integrity verification before claiming system-wide Memory isolation.

## Verification

- `ENGINEERING.MEMORY.test_memory_access_facade`
- `ENGINEERING.CORE.IMPLEMENTATION.test_runtime_memory_access`
- GitHub Actions run #286 passed the prior read/write facade integration: https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47525980583

The update/delete implementation and tests passed workflow #287 (21 steps): https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47532554321. PR-triggered workflow #288 also passed: https://github.com/ramendrarajput/Indian-AI-Research-Lab/actions/runs/47532558763.
