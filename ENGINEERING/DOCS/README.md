# Project BRAHMA — Engineering Documentation Index

Documentation is a first-class engineering deliverable and the primary knowledge interface for humans and AI tools exploring this repository. Code is the executable implementation; documentation explains the intended responsibilities, public interfaces, data flow, security boundaries, operational behavior, limitations, and verification evidence.

## Documentation authority

1. **Architecture and Constitution** — defines stable system boundaries and architectural invariants.
2. **Domain README / Technical Design** — explains the current implementation for a module.
3. **Decision Records** — captures why consequential architectural choices were made and their trade-offs.
4. **Roadmap / Milestone status** — distinguishes implemented, in-progress, planned, blocked, and verified work.
5. **Tests and CI** — provide executable evidence; documentation must link to them and must not claim a pass without a successful run.

If documentation conflicts, the higher-level architecture defines intent, while implementation docs must state the actual current behavior and identify deviations explicitly. Never silently document planned behavior as implemented.

## Mandatory change-to-documentation workflow

Every code change must update the applicable documentation in the same change set:

- module README and interface/flow description;
- relevant master architecture or Architecture Constitution when boundaries or invariants change;
- security documentation when identity, permissions, trust, audit, data handling, or threat boundaries change;
- roadmap/milestone status and decision record for major changes;
- test/CI documentation and exact verification state.

A change is not documentation-complete until a reviewer can understand it without reading every source file.

## Required module documentation template

Each major module should document:

- purpose and ownership;
- status (implemented / partial / planned);
- public entry points and data contracts;
- dependencies and forbidden bypasses;
- request / execution / data flow;
- authorization and failure behavior;
- persistence, migration and recovery behavior;
- tests and latest CI evidence;
- known limitations and next milestone.

## Verification language

Use these terms precisely:

- **Implemented:** code is committed.
- **Tested:** the relevant test command has actually executed.
- **CI passed:** the corresponding GitHub Actions run completed successfully.
- **Verified:** implementation, tests, documentation and required integration evidence agree.
- **Planned:** not implemented; do not imply availability.

Record workflow run URL, commit SHA and test scope when available. If CI fails, document the failure, fix it, and retain the failure as historical evidence rather than hiding it.

## AI-readable documentation

Prefer explicit component names, repository-relative paths, stable terminology, diagrams, and concrete examples. Avoid claims such as “fully secure” unless every relevant access path has been demonstrated and tested. State gaps and assumptions prominently.

## Current domain references

- [Memory Security, Classification & Deduplication](../MEMORY/README.md)
- [Agent Orchestration](../AGENTS/ORCHESTRATION/README.md)
- [Security Engineering](../SECURITY/README.md)
- [Engineering Master Architecture](../MASTER_ARCHITECTURE.md)

## Change policy

Documentation changes should be committed alongside implementation changes. For a multi-file feature, use one coherent documentation update covering module design, cross-module flow, tests, limitations, and roadmap state.
