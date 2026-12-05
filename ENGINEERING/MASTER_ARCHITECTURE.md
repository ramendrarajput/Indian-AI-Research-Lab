# PROJECT BRAHMA — ENGINEERING MASTER ARCHITECTURE

> *"Architecture is not the arrangement of folders.
> Architecture is the arrangement of responsibilities."*

**— Project BRAHMA**

---

# PURPOSE

This document defines the Engineering Architecture of Project BRAHMA.

It is the authoritative reference for:

* engineering structure,
* module responsibilities,
* dependency direction,
* package ownership,
* software evolution.

All engineering decisions shall remain consistent with this document.

---

# ENGINEERING PHILOSOPHY

Project BRAHMA follows one fundamental principle:

> **Every component exists for one architectural responsibility.**

Folders are not created for convenience.

Folders represent engineering domains.

---

# ENGINEERING OBJECTIVES

The architecture should remain:

* Modular
* Scalable
* Maintainable
* Replaceable
* Testable
* Research Friendly
* Production Ready

The architecture should support decades of continuous evolution without requiring fundamental redesign.

---

# ENGINEERING HIERARCHY

```text id="eng1"
PROJECT BRAHMA

↓

RESEARCH

↓

ENGINEERING

↓

APPLICATIONS

↓

USERS
```

Research generates knowledge.

Engineering transforms knowledge into software.

Applications deliver engineering to users.

---

# ENGINEERING LAYERS

```text id="eng2"
Applications

↓

Agents

↓

Services

↓

Core

↓

Infrastructure

↓

External Systems
```

Every layer has clearly defined responsibilities.

Dependencies always point downward.

---

# ENGINEERING DOMAINS

Project BRAHMA Engineering is organized into independent domains.

```text id="eng3"
ENGINEERING/

AI/

CORE/

SERVICES/

TOOLS/

DATA/

INFRASTRUCTURE/

AGENTS/

APPS/

DOCS/

EXPERIMENTS/
```

Each domain owns a specific engineering responsibility.

---

# DOMAIN RESPONSIBILITIES

## AI

Owns:

* AI Gateway
* Model Abstraction
* Prompt Routing
* Provider Independence

Never contains application logic.

---

## CORE

Owns:

* business rules,
* reasoning,
* orchestration,
* shared abstractions.

CORE represents the engineering heart of Project BRAHMA.

---

## SERVICES

Owns reusable workflows.

Examples:

* RAG
* Memory
* OCR
* Speech
* Finance
* Research

Services coordinate work.

They do not own infrastructure.

---

## TOOLS

Owns utility components.

Examples:

* parsers
* converters
* helpers
* validators

Tools should remain independent from business logic.

---

## DATA

Owns:

* datasets,
* indexes,
* embeddings,
* caches,
* templates.

Data should never contain executable logic.

---

## INFRASTRUCTURE

Owns interaction with external systems.

Examples:

* databases
* storage
* networking
* authentication
* monitoring
* configuration

Infrastructure supports the system.

It should never define business behavior.

---

## AGENTS

Owns autonomous decision-making systems.

Examples:

* Research Agent
* Finance Agent
* Vision Agent
* Robotics Agent

Agents combine Services and Core.

Agents should not implement provider-specific code.

---

## APPS

Owns end-user applications.

Examples:

* Streamlit
* Desktop
* Mobile
* Web

Applications present functionality.

They should never contain business logic.

---

## DOCS

Owns engineering knowledge.

Documentation is treated as an engineering asset.

---

## EXPERIMENTS

Owns temporary research implementations.

Experimental code should never directly become production code.

Successful experiments graduate into permanent architecture.

---

# DEPENDENCY DIRECTION

Dependencies always point inward.

```text id="eng4"
Apps

↓

Agents

↓

Services

↓

Core

↓

Infrastructure

↓

Providers
```

Reverse dependencies are prohibited.

---

# PACKAGE OWNERSHIP

Every package owns exactly one responsibility.

Packages should never compete for ownership of the same functionality.

Ownership reduces ambiguity.

---

# IMPORT RULES

Imports should follow architectural boundaries.

Preferred:

```python id="eng5"
Apps

↓

Agents

↓

Services

↓

Core
```

Avoid importing implementation details across domains.

Communicate through stable public interfaces.

---

# MODULE EVOLUTION

Modules may evolve internally.

Public responsibilities should remain stable.

Internal refactoring should not affect unrelated domains.

---

# ARCHITECTURAL STABILITY

Project BRAHMA values architectural stability over rapid expansion.

Folders should not be renamed without documented architectural justification.

Major structural changes require updates to:

* Master Architecture
* Decision Log
* Relevant READMEs

---

# RESEARCH INTEGRATION

Research and Engineering remain separate.

```text id="eng6"
Research

↓

Validated Knowledge

↓

Engineering

↓

Applications
```

Engineering implements validated knowledge.

Research should not directly modify production architecture.

---

# ENGINEERING DOCUMENTATION

Every major engineering domain should contain:

* README
* clear responsibility
* documented interfaces
* architectural purpose

Documentation is considered part of the implementation.

---

# SCALABILITY

The architecture should support:

* additional AI providers,
* additional applications,
* additional research laboratories,
* additional agents,
* additional deployment targets,

without redesigning existing domains.

Growth should occur through extension rather than modification.

---

# LONG-TERM VISION

Project BRAHMA is intended to remain maintainable for decades.

Engineering decisions should prioritize:

* longevity,
* clarity,
* simplicity,
* adaptability.

Technology will evolve.

Architecture should endure.

---

# WHAT SHOULD NEVER HAPPEN

Engineering should never:

* mix responsibilities,
* introduce circular dependencies,
* bypass architectural layers,
* duplicate existing domains,
* couple business logic to infrastructure,
* couple applications directly to providers.

---

# ENGINEERING PRINCIPLE

Every engineer contributing to Project BRAHMA should be able to answer:

> Which domain owns this responsibility?

If the answer is unclear,

the architecture requires refinement before implementation.

---

# FINAL PRINCIPLE

Architecture is the foundation upon which every future contribution will stand.

Well-designed architecture allows software to evolve.

Poor architecture forces software to be rewritten.

Project BRAHMA shall always evolve through documented architecture rather than accidental growth.

---

*"Research discovers.

Engineering organizes.

Architecture preserves."*

**Project BRAHMA Engineering Master Architecture**


---

# MEMORY TRUST AND GOVERNANCE ARCHITECTURE

The Memory domain is a governed subsystem, not an unrestricted data container.

## Classification

Every new `MemoryRecord` has a validated `MemoryClassification`:

- `INTERNAL`
- `CONFIDENTIAL`
- `RESTRICTED`

SQLite persists classification and migrates legacy schemas using an `INTERNAL` compatibility default. Legacy content still requires review before broad access is granted.

## Authorization boundaries

- Agent execution authorization controls whether an agent may begin an execution.
- Memory read authorization controls access to each candidate record.
- Memory write authorization controls promotion of verified execution outcomes.
- These permissions are distinct; one must never be inferred from another.

The current gateways are `AuthorizedMemoryGateway` and `VerifiedMemoryGateway` under `ENGINEERING/AGENTS/ORCHESTRATION`. Trusted Runtime bootstrap must supply the principal and SAEL-backed authorizers.

## Audit and deduplication

Authorized Memory reads require a successful SQLite audit write before an allowed record is returned. Verified Memory writes receive a deterministic SHA-256 dedupe fingerprint over task identity, agent identity, source, normalized content and classification. SQLite uniqueness is the persistence-level collision boundary.

## Explicit limitation

This architecture is not yet a claim that every direct LongTermMemory or SQLite API is SAEL-protected. The next security milestone is a Runtime-owned policy-aware Memory facade that mediates every public operation and prevents untrusted Agents from receiving raw storage handles.

Implementation details and current test status are maintained in [Memory Security, Classification & Deduplication](MEMORY/README.md).


## Runtime-issued Memory capability

The Runtime may issue `MemoryAccessFacade` as a narrow capability to Agents. It is bound to one authenticated Kernel `Principal` and delegates `memory.read` and `memory.write` authorization to the Kernel SecurityManager. It provides per-record audited retrieval, verified writes, SAEL-controlled updates and deletes with durable mutation-intent/outcome records, and aggregate summaries; raw storage handles are not part of its public interface. Updates cannot change a record's classification through the facade.

The default RuntimeBuilder does not automatically bind this facade. Trusted authentication and policy bootstrap must occur first. Direct Memory APIs remain trusted-internal interfaces until all consumers have migrated. See [Runtime Memory Security](MEMORY/README.md).
