# BRAHMA — Universal Knowledge Architecture

**Status:** Initial SQLite graph and bounded traversal implementation committed; CI verification required.\n**Roadmap alignment:** This is a cross-cutting Knowledge workstream, not M5. The repository roadmap reserves M5 for Universal Agent.  
**Scope:** Typed concepts, typed relations, source provenance, temporal validity, and a replaceable SQLite-backed graph store.

## 1. Boundary with existing systems

BRAHMA already has a Universal Memory Engine. This module does not replace or duplicate it.

- **Memory** preserves records, experiences, and retrieved content.
- **Knowledge Graph** represents explicit concepts and source-backed relationships.
- **Reasoning** consumes knowledge and evaluates claims; it does not own graph persistence.
- **Runtime / SAEL** remains responsible for identity, authorization, and controlled access.

The first implementation is intentionally a storage foundation, not a reasoning engine or autonomous learner.

## 2. Core objects

KnowledgeSource identifies where a claim came from. It records source type, URI, title, SHA-256 content digest, observation time, and a trust label. A trust label is metadata, not an authorization decision.

KnowledgeConcept represents a domain-neutral entity with a stable concept ID, domain, type, label, description, and JSON attributes.

KnowledgeRelation represents a directed subject–predicate–object assertion and requires a source ID. It includes a confidence value and optional validity interval. Confidence is descriptive metadata; it is not proof of truth. The in-memory contract also supports source-linked `KnowledgeEvidence` with `SUPPORTS`, `REFUTES`, and `CONTEXT` stances. `evidence_report()` counts and lists evidence by stance, preserves source trust metadata, and flags support/refute coexistence without converting evidence into a truth score.

## 3. Persistence and integrity

SQLiteKnowledgeGraph provides source, concept, relation, and evidence tables; additive schema versioning via SQLite user_version; foreign-key enforcement; parameterized SQL; indexes for domain, relation traversal, and evidence lookup; timezone-aware timestamps; confidence and validity-window validation. verify_integrity() checks foreign-key consistency, source/evidence SHA-256 formatting, evidence subject existence, and evidence timestamps without mutating records. Evidence records are append-only by evidence ID: exact replay is idempotent and conflicting reuse is rejected. SQLite triggers also reject evidence updates/deletes and inserts whose subject is neither an existing concept nor relation. These guards protect against accidental SQL writes; they are not a substitute for filesystem/database access controls against a privileged operator.

The current implementation supports basic concept lookup, domain listing, outgoing relation queries, and deterministic breadth-first traversal with hard depth/node limits and cycle detection. Traversal is retrieval only; it does not perform inference. Entity resolution, conflict resolution, vector search, and distributed storage remain out of scope.

## 4. Trust and security boundary

Knowledge imported from documents, websites, model outputs, repositories, or tools is untrusted input. Storing a relation does not authorize an action and does not make the claim true.

Before production use, graph operations must be exposed through a Runtime-owned, SAEL-authorized facade. Direct SQLite access is an internal implementation detail and must not be handed to agents or laboratories. Source trust review, durable access audit, tenant/lab scoping, and tamper-evident provenance are follow-up gates.

## 5. Initial tests

test_knowledge_graph.py covers source-backed relations, foreign-key rejection, domain queries, confidence/time validation, bounded traversal, cycle handling, source digest validation, persistent evidence disagreement, immutable evidence IDs, additive legacy-database migration, integrity detection, unknown-subject rejection, and database-level append-only guards.

## 6. Next milestones

1. Add graph query contract and bounded traversal with cycle/depth limits.
2. Model contradictory claims explicitly across source-backed concepts and relations; never silently overwrite conflicting evidence.
3. Add SAEL-authorized graph access and durable audit before agent exposure.
4. Add import adapters that preserve document offsets and source hashes.
5. Add cross-domain reasoning adapters that return claims with evidence and uncertainty.
6. Add migration/versioning and a storage interface before introducing another backend.

A feature is not considered complete until tests, security review, and documentation agree with the implementation.


## SAEL access boundary

`AuthorizedKnowledgeGateway` is the policy-checked application boundary for agent access to the SQLite Knowledge Graph. It requires a trusted Runtime principal, a callable SAEL authorizer, and an audit sink. Authorization and audit must both succeed before backend access; exceptions and audit failures deny access. Returned values are deep-copied so callers cannot mutate backend-owned objects. The gateway deliberately exposes no raw SQLite connection. Production wiring must derive principal identity from protected Runtime context, not agent input, and use a durable audit sink.


Runtime binding: `RuntimeContext.bind_knowledge_access()` requires the exact authenticated `SecurityManager.Principal` object already installed as `RuntimeContext.authenticated_principal`, a healthy Kernel SecurityManager, and deployment-provided SQLite backend/audit path. Authorization requests are evaluated through Kernel SAEL; each decision is durably audited before backend access. Agent-provided principal IDs cannot replace the Runtime identity.


## SAEL-authorized bounded graph retrieval

`AuthorizedKnowledgeGateway.bounded_traversal()` exposes deterministic graph-neighborhood retrieval without exposing the SQLite backend. Each call is authorized with the distinct `knowledge.graph.traverse` action and audited before backend execution. The gateway forwards caller-supplied `max_depth` and `max_nodes` to the graph implementation, which enforces its own hard bounds and cycle detection. Denied authorization or audit failure prevents traversal. This is retrieval only; it does not infer new facts or establish truth. Deployment policy should grant traversal separately from concept/evidence reads and all write actions.


## Evidence-aware bounded context

`SQLiteKnowledgeGraph.evidence_context()` composes the existing deterministic bounded traversal with each concept's source-linked evidence report. It preserves SUPPORTS, REFUTES, and CONTEXT records separately, reports whether any retrieved concept has support/refute disagreement, and explicitly marks that no inference was performed. The SAEL gateway exposes this operation under the separate `knowledge.evidence_context.read` action and audits authorization before backend access. This is retrieval context only: it does not rank truth, resolve contradictions, or generate conclusions. The graph traversal is bounded by the existing hard limits (`max_depth` 0–8 and `max_nodes` 1–500).


## Explainable evidence assessment

`assess_evidence_report()` classifies retrieved evidence as `disputed`, `supporting_evidence_only`, `refuting_evidence_only`, `context_only`, or `insufficient_evidence`. It reports stance counts, distinct source count, observed source trust labels, and explicit limitations such as low source diversity or unestablished trust. It does not calculate a truth score, treat confidence as probability of truth, resolve disagreements, or perform inference. The graph exposes the same assessment through `SQLiteKnowledgeGraph.evidence_assessment(subject_id)`. This is an explainable evidence-coverage contract, not a claim-verification engine.


## Evidence-referenced reasoning result contract

`validate_reasoning_result()` defines a structural contract for explainable reasoning outputs. Each premise carries a domain and stable ID; each evidence reference carries both an evidence ID and source ID; each conclusion must cite known premise and evidence IDs. Assumptions, limitations, and a bounded uncertainty label (`low`, `moderate`, `high`, or `unknown`) are explicit. The validator rejects missing or dangling references and duplicate premise/evidence IDs. It reports whether the premises span multiple domains, but does not perform cross-domain inference, determine truth, or treat uncertainty as a calibrated probability. This is a validation contract for future reasoners, not a reasoning engine.


## Explicit cross-domain bridge adapter

`build_cross_domain_candidate()` assembles only caller-supplied bridge statements between premises from at least two distinct domains. Every bridge must cite known premise IDs and source-linked evidence IDs; the shared reasoning contract validates those references, assumptions, limitations, and uncertainty. The result is labelled as an explicit candidate and records that bridge discovery and inference were not performed. This is a controlled integration seam for future domain reasoners, not an autonomous discovery or scientific validation engine.


## Evidence conflict analysis

`analyze_evidence_conflicts()` classifies evidence reports as cross-source disagreement, within-source disagreement, support-only, refute-only, context-only, or insufficient evidence. It reports stance counts, sources with internal disagreement, observed trust labels, and metadata limitations such as low source diversity or mixed trust labels. It does not rank sources, adjudicate claims, resolve conflicts, or infer truth. Agent access is exposed through `AuthorizedKnowledgeGateway.analyze_evidence_conflicts()` under the distinct SAEL action `knowledge.evidence.conflict_analyze`; authorization and audit must succeed before evidence retrieval.


## Knowledge Reasoning Orchestrator (prepared candidate only)

`KnowledgeReasoningOrchestrator` coordinates the existing SAEL-authorized Knowledge Gateway. It retrieves a source-linked evidence report, validates subject identity and provenance, obtains the separately authorized conflict analysis, and assembles a caller-supplied cross-domain bridge through the shared reasoning contract. It owns no Knowledge storage and does not bypass the gateway. A successful result is labelled `prepared_not_executed`; no autonomous bridge discovery, inference, truth adjudication, or action execution occurs. Gateway denial, mismatched subject reports, malformed provenance, and missing evidence references stop the pipeline. The orchestrator therefore defines a secure composition boundary for a future reasoner, not a completed autonomous reasoning engine.


## Deterministic dimensional analysis foundation

`DOMAIN_REASONING/dimensional_analysis.py` provides exact-rational quantity construction, a bounded explicit SI unit registry, multiplication/division of quantities, compound-dimension parsing, and dimensional homogeneity checks. The initial registry covers SI base units and selected derived units (Hz, N, J, W, C, V, Pa). Unsupported units fail closed. A dimensionally consistent equation is not thereby proven numerically, empirically, or physically correct; the result explicitly keeps physical truth undetermined. Unit conversion, uncertainty propagation, symbolic algebra, and empirical model validation remain future work.
