# BRAHMA Domain Reasoning

Domain adapters provide bounded, deterministic operations for specific knowledge domains. They are not autonomous agents and do not establish empirical truth.

## Mathematical expression evaluation

`mathematical_expression.py` evaluates a restricted Python AST grammar over exact-rational `PhysicalQuantity` values. Supported syntax is numeric constants, declared quantity variables, unary plus/minus, parentheses, addition, subtraction, multiplication, division, and bounded integer powers. Addition/subtraction require identical dimensions. Unknown variables, unsupported AST nodes, invalid units, excessive expression length/AST size/exponents, and division by zero fail closed.

The evaluator never invokes `eval` or `exec`, and does not support function calls, imports, attributes, indexing, comprehensions, symbolic equation solving, unit conversion, or empirical validation. It returns a structured result including exact numerator/denominator, unit, canonical SI base-dimension string (for example `kg*m*s^-2`), evaluation mode, and limitations. The `unit` field may retain a recognized derived-unit alias such as `N`; the `dimension` field always uses the seven SI base dimensions so equivalent derived and base-unit expressions serialize consistently. Mathematical evaluation and dimensional consistency do not prove a physical model correct.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_dimensional_analysis
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_mathematical_expression
```

## Deterministic equation validation

`equation_validation.py` evaluates the left and right expressions using the restricted exact-rational expression evaluator and explicitly supplied `PhysicalQuantity` variables. It reports dimensional compatibility separately from numeric equality for those supplied values. It does not solve equations symbolically, infer missing variables, convert units, or establish empirical/physical truth.

Statuses are `dimension_mismatch`, `satisfied_for_supplied_values`, and `not_satisfied_for_supplied_values`. A satisfied result applies only to the supplied values; it is not proof that a physical law is universally true.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_equation_validation
```

## Scientific model validation

`scientific_model_validation.py` validates a bounded model contract containing a model identifier, declared `PhysicalQuantity` variables, equations, and optional equality constraints. It checks variable declarations, duplicate record identifiers, expression references, and each record by reusing the restricted equation validator. The result includes per-record status and an expression dependency map.

The initial contract deliberately supports equality constraints only. Its dependency graph represents referenced variables, not causality. Results apply only to supplied values; symbolic solving, inequality constraints, unit conversion, and empirical validation are not supported.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_validation
```

## Scientific model dependency and constraint analysis

The scientific model validator supports optional equation `produces` declarations. When present, the declared output must be a known variable and the equation LHS must be exactly that variable. RHS references become input dependencies. Duplicate producers are rejected.

The validator derives an equation dependency graph, a deterministic topological order for acyclic graphs, detected dependency cycles, and a variable-to-consumer impact map. A cycle changes the overall model status to `dependency_cycle`; it is not silently treated as an ordinary numerical mismatch. Models without explicit producer declarations retain their expression-reference map but cannot infer producer-to-consumer edges.

Constraints remain equality checks over supplied values. The graph describes declared data dependencies, not causality. Symbolic constraint solving, inequality constraints, and empirical validation remain out of scope.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_validation
```

## Scientific constraint conflict analysis

`constraint_conflict_analysis.py` evaluates declared equality constraints using the restricted equation evaluator and conservatively compares constraints that have the exact same normalized left-hand expression. It reports a conflict only when the corresponding right-hand values differ while having compatible dimensions.

This is intentionally not a symbolic theorem prover: algebraically equivalent but differently written LHS expressions are not unified, inequalities and interval constraints are not supported, and no-conflict output is not proof of global satisfiability.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_constraint_conflict_analysis
```

## Unified scientific model diagnostics

`scientific_model_diagnostics.py` composes the existing scientific-model validator into a machine-readable diagnostic report. It emits stable finding codes for dependency cycles, dimensional mismatches, equations that fail for supplied values, and conservative equality-constraint conflicts. Each finding includes severity, affected record IDs, variable references and an explanatory message. The report also includes root-cause groupings and a variable-to-consumer impact map.

Constraint conflicts are reported only when both compared equalities are dimensionally valid and their right-hand values differ. This remains a bounded check over identical LHS expression strings; it is not symbolic satisfiability analysis or causal inference. Findings apply only to supplied variable values and do not establish empirical or physical truth.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_diagnostics
```

## Scientific model validation orchestrator

`scientific_model_orchestrator.py` coordinates the scientific model contract validator, standalone equality-constraint conflict analyzer, and unified diagnostics reporter. It preserves each stage's result and status in one report. A contract validation failure stops subsequent stages; later-stage errors are recorded and prevent a clean overall status.

Overall statuses are `validation_failed`, `pipeline_failed`, `validation_findings`, and `validated_for_supplied_values`. The last status means only that configured checks found no issue for the supplied values. It does not establish physical truth or symbolic satisfiability.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_orchestrator
```

## Scientific model provenance and evidence binding

`scientific_model_provenance.py` binds each declared equation or constraint record to a stable Knowledge Graph subject and one or more evidence/source ID pairs. It verifies that the exact pair exists in the source-linked evidence report and includes the graph's deterministic evidence assessment. Missing model-record bindings, dangling or mismatched references, and disputed support/refute evidence are surfaced as findings.

This is provenance-link verification, not source authenticity verification, scientific claim validation, or truth adjudication. Trust labels and evidence confidence remain descriptive metadata; disputed evidence is never automatically resolved.

The validation orchestrator accepts an optional `knowledge_graph` argument. When supplied, provenance binding runs as an additional stage and is included in the unified report. Without it, existing orchestrator behavior remains backward-compatible and the report marks provenance as `not_configured`.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_provenance
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_orchestrator
```

## Scientific evidence freshness and source integrity

`scientific_evidence_freshness.py` assesses the age of source records referenced by a model and optionally verifies recorded source SHA-256 hashes against caller-supplied source bytes. It flags stale observations, future or malformed timestamps, unresolved evidence references, missing sources, invalid hashes, and content-hash mismatches.

The default policy window is 365 days and can be overridden with `max_age`. The Knowledge Graph stores source hashes and excerpt hashes, not source content bytes. Therefore source hashes are only cryptographically checked when `source_contents` is supplied; excerpt hashes cannot be re-computed through this interface. `observed_at` is the time the source was recorded, not a verified publication or revision date.

The scientific model orchestrator runs this as an additional stage whenever a Knowledge Graph is supplied. It accepts `evidence_max_age` and optional `source_contents`, and includes freshness status in the unified report. Freshness is a configurable policy signal, not a measure of source quality, relevance, or scientific truth.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_evidence_freshness
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_orchestrator
```

## Evidence revalidation and change impact

`evidence_change_impact.py` compares two immutable freshness report snapshots and identifies affected equation/constraint record IDs when evidence references are added, removed, or change source hash, freshness, hash-verification state, or findings. It emits an explicit `revalidation_required` status and preserves the supplied previous snapshot; it does not rewrite prior reports or claim that scientific truth changed.

Freshness reports now include the recorded source content hash so source-version changes can be detected across snapshots. This comparison is a change-impact signal only. A caller must rerun the scientific model validation pipeline and persist the new report as a separate audit event; no automatic revalidation or source fetch is performed.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_evidence_change_impact
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_evidence_freshness
```

## Append-only scientific validation history

`scientific_validation_history.py` provides a SQLite-backed store for immutable validation report snapshots. Each event records a caller-supplied event ID, model ID, UTC timestamp, validation status, canonical report JSON, report SHA-256 digest, previous event hash for that model, and an event hash. Separate models maintain independent chains. SQLite triggers reject updates and deletes; duplicate event IDs with conflicting content are rejected. `verify_chain(model_id)` checks report digests, predecessor links, and event hashes.

This store is intentionally distinct from the Knowledge Graph's source/evidence ledger and from SAEL's access-decision audit. It is currently a persistence primitive and is **not yet wired into** `orchestrate_scientific_model_validation()` or a Runtime-owned SAEL facade. Callers must explicitly append the returned report. The hash chain detects tampering within the retained database but cannot stop a privileged operator from rewriting the entire database; production deployments should anchor chain-head hashes in a separately protected system and authorize reads/writes through Runtime/SAEL.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_validation_history
```

## Orchestrator integration with validation history

`orchestrate_scientific_model_validation()` now accepts an optional `validation_history` store and optional caller-supplied `history_event_id`. When configured, it persists both completed reports and early contract-validation failures as immutable events. Successful persistence adds a `history_persistence` receipt containing the event ID and hashes. If persistence fails, the returned report is changed to `pipeline_failed` and the history stage is marked failed; callers must not treat the run as successfully audited. Without a history store, the orchestrator remains backward-compatible and does not persist automatically. The report snapshot is stored before the persistence receipt is attached, avoiding a self-referential digest.

The history store is a persistence primitive, not yet a Runtime-bound SAEL service. Production integration must provide a trusted, protected database path and mediate access through a Runtime-owned authorization facade. The hash chain is tamper-evident only relative to a trusted external chain-head anchor.

Run integration tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_orchestrator
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_validation_history
```

## Runtime/SAEL protected history access

`scientific_validation_history_gateway.py` wraps the SQLite history store without exposing its backend handle. It separates `scientific_validation.history.append`, `.read`, and `.verify` actions and emits a durable access-decision record before each operation. A denied decision is audited; if the audit sink is unavailable, the operation fails closed before reading or mutating history. This access audit is distinct from the immutable validation-event chain.

`RuntimeContext.bind_scientific_validation_history_access()` binds the facade only to the exact authenticated Runtime `Principal` and a healthy Kernel `SecurityManager`. It registers the facade as `scientific_validation_history_gateway` and the durable access audit as `scientific_validation_history_access_audit_store`. Agents should receive only this facade, never the raw SQLite store. To persist orchestrator reports under SAEL, pass the Runtime-bound facade as `validation_history` to `orchestrate_scientific_model_validation()`.

The binding is explicit, not automatic in `RuntimeBuilder`. Deployment bootstrap must supply the trusted principal, narrow SAEL policies, and protected database paths. Current `PolicyRule` matching is exact-resource or global wildcard; use exact resource grants where practical and do not treat wildcard grants as least-privilege policy. Runtime SAEL access tests cover allow, deny, spoofed identity, unhealthy manager, and audit durability.

## Explicit evidence-change revalidation

`scientific_evidence_revalidation.py` compares the previous and current freshness snapshots using the existing `assess_evidence_change_impact()` implementation. It checks both snapshots belong to the supplied model. If no evidence change is detected, it returns `no_revalidation_required` and creates no validation event. If a change is detected, it invokes the existing scientific validation orchestrator, adds previous/new event lineage and persists the resulting report through the supplied history facade. A persistence failure is returned as `revalidation_persistence_failed`, never as an audited success.

This is an explicitly invoked workflow, not a background watcher: changing Knowledge Graph evidence does not itself launch execution. The caller must authorize the revalidation operation before invoking it and must supply a Runtime/SAEL-bound history facade. The workflow does not yet resolve model dependencies from the Knowledge Graph or schedule downstream Agents. It also cannot prove scientific truth; it validates only the supplied model and evidence snapshots.

Test with:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_evidence_revalidation
```

## Scientific model dependency impact propagation

`scientific_model_dependency_impact.py` resolves direct and transitive model impact from a caller-supplied model registry. Direct dependencies are exact `(evidence_id, source_id)` pairs in each model's provenance entries; downstream dependencies are declared with `depends_on_models`. The resolver constructs reverse edges and performs bounded breadth-first propagation. Directly affected models receive priority 0; each dependency hop increases priority. Multiple independent evidence roots are preserved in each downstream model's `impacted_by_model_ids`.

The resolver validates registry identity, rejects unknown model dependencies and malformed evidence references, bounds the number of affected models, and reports cycles. It returns a plan only: `execution_started` is false and every entry has `execution_authorized` false. Callers must retrieve the model registry from trusted storage, compare snapshots with `assess_evidence_change_impact()`, and obtain separate SAEL execution authorization before invoking revalidation. Priority is graph distance, not severity or scientific confidence.

Test with:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_dependency_impact
```

## Durable SAEL-gated scientific revalidation queue

`scientific_revalidation_queue.py` persists planned revalidation jobs in SQLite and appends an enqueue transition to a separate job-event journal. Enqueue and queue reads are authorized through an injected authorizer; the Runtime binding `RuntimeContext.bind_scientific_revalidation_queue()` supplies the exact authenticated Runtime Principal and Kernel SecurityManager. Enqueue validates that the impact plan explicitly states `execution_started=false` and that each job has `execution_authorized=false`.

Jobs are ordered by dependency priority and model ID. Idempotency is scoped per `(idempotency_key, model_id)`; reusing a key with a different plan hash is rejected. Queue entries are plans only. This module does not claim an execution lease, transition jobs to running, schedule background work, or execute scientific models. A separate SAEL-authorized executor, concurrency/lease protocol, retry policy, and validation-history completion handler remain future work. The current event journal records enqueue transitions only; it is not yet a tamper-evident hash chain.

Tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_queue
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_scientific_revalidation_queue
```

## SAEL-approved revalidation executor and leases

`scientific_revalidation_executor.py` claims one queued job under SQLite `BEGIN IMMEDIATE`, checks the high-impact action `scientific_validation.revalidation.execute`, and requires a human approval reference verified by the configured SecurityManager approval provider. It issues a bounded execution lease, records the claim transition, invokes only a trusted Runtime runner, and records completion or failure. All lifecycle events (enqueue, claim, lease expiry, completion, retry, and dead-letter) are appended through a per-job SHA-256 hash chain; `verify_event_chain(job_id=...)` validates event contents and links to detect tampering. Existing event rows are backfilled when the queue initializes. Journal verification is also enforced before appending a transition, so a corrupted chain cannot be extended with apparently valid later events. Execution claims verify the existing job journal before any lease recovery or claim mutation; corruption fails closed and leaves the job state unchanged. Regression tests cover tampered journals, blocked appends/claims, and the complete retry-to-dead-letter event sequence. Completion requires the separate `scientific_validation.revalidation.complete` authorization. Lease expiry is recovered on the next claim; attempts are bounded and exhausted jobs enter `dead_letter`. A worker whose lease has expired or been replaced cannot commit a result. Each successful claim also increments a durable monotonic `lease_generation`; completion checks both the lease owner and generation and performs a conditional update, fencing off stale workers even if an owner token is accidentally reused. Regression coverage also exercises simultaneous workers competing for one queued job and confirms that only one receives the execution lease. Each lifecycle journal record also stores the monotonic `lease_generation`, binding claims, expiries, and completions to the fencing generation. Expired leases are recovered in deterministic priority/creation order inside one `BEGIN IMMEDIATE` transaction. If a later expired job has a corrupted event journal, the recovery transaction rolls back all earlier lease transitions in that batch; a regression test verifies that original lease owners, statuses, expiry values, and error fields remain unchanged. Runner output is checked with strict JSON serialization inside the retry boundary, so invalid output follows the normal failure/retry path rather than leaving a running lease stranded.

`RuntimeContext.bind_scientific_revalidation_executor()` accepts only the queue already bound in that Runtime and a trusted bootstrap-supplied callable. Never expose the runner callback or approval reference to an Agent. `SecurityManager.HIGH_IMPACT_ACTIONS` includes `scientific_validation.revalidation.execute`, so the configured ApprovalProvider must verify the human approval reference on each claim.

Important limitations: this is a synchronous single-job executor, not a background scheduler; lease expiry is recovered when a later claim occurs; runner results are serialized with strict JSON (`allow_nan=False`) before durable completion updates, so non-finite or non-serializable values cannot be marked completed; SQLite provides local database coordination, not distributed multi-host locking; the current completion record stores the runner result but does not automatically append a scientific validation report to the protected validation-history store. The runner integration must perform authorized validation and history persistence before returning a success result. CI coverage:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_executor
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_scientific_revalidation_executor
```

## End-to-end scientific revalidation service

`scientific_revalidation_service.py` is the trusted runner adapter between the execution queue and the existing scientific model orchestrator. It accepts only a model ID from the queued plan, resolves the model through a deployment-owned `model_loader`, verifies the loaded model ID, runs `orchestrate_scientific_model_validation()`, and persists the complete report through the Runtime-bound `AuthorizedScientificValidationHistory` gateway. It returns the event ID, report digest, and event hash only after history persistence succeeds. A failed or unpersisted pipeline raises so the executor cannot mark the job completed.

Runtime wiring order:

1. Bind the authenticated Runtime Principal and healthy Kernel SecurityManager.
2. Bind `SQLiteScientificValidationHistory` through `bind_scientific_validation_history_access()`; configure append/read/verify policies.
3. Bind the trusted model loader and optional Knowledge Graph through `bind_scientific_revalidation_service()`.
4. Bind the SQLite Queue through `bind_scientific_revalidation_queue()` with enqueue/read policies.
5. Bind the Executor through `bind_scientific_revalidation_executor(queue=..., runner=runtime.resolve('scientific_revalidation_service'))`.
6. Call `execute_next(approval_reference=...)` only from a trusted operator-controlled execution path. SecurityManager must have an ApprovalProvider that verifies the reference for the exact principal/action/resource.

The service does not accept model definitions, code, runner callbacks, or authorization claims from queue payloads. It does not assert physical truth; the underlying validator's documented bounded checks and limitations remain in force. A report with validation findings can still be a successfully completed validation run if its pipeline and history persistence completed; `validation_status` preserves the findings. A pipeline failure or history persistence failure is not marked completed.

Tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_service
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_scientific_revalidation_service
```


## End-to-end scientific revalidation pipeline

`test_scientific_revalidation_e2e.py` exercises the durable revalidation queue,
SAEL execution-approval boundary, atomic execution lease, trusted scientific
validation service, authorized validation-history facade, and history integrity
verification in one workflow. It also verifies that a denied execution does not
claim the queued job or invoke the runner.

The end-to-end test uses a deterministic authorization test double. Production
Runtime Principal identity and SecurityManager wiring remain covered by the
separate Runtime integration tests. A passing test does not establish empirical
or physical truth; it establishes only the software workflow contract for the
supplied model and values.

Run:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_e2e
```

## Atomic scientific revalidation batch enqueue

`SQLiteScientificRevalidationQueue.enqueue_plan()` now validates the complete plan, rejects duplicate model IDs, and obtains SAEL enqueue authorization for every model before opening the write transaction. All job rows and their initial journal events are inserted in one SQLite transaction, so a denied model or database/uniqueness failure cannot leave a partially enqueued batch. Existing idempotency semantics remain model-scoped: replaying the same key and identical model plan returns the existing job, while reuse with changed plan content fails closed. Enqueueing remains planning-only and never grants execution authority. Plan payloads are serialized with strict JSON (`allow_nan=False`), so NaN and Infinity values are rejected before authorization or database writes; this keeps the durable plan hash and stored representation standards-compliant and deterministic.

Regression coverage includes denial on a later model in a multi-model plan and duplicate model IDs. This is atomic within the configured SQLite database; it does not provide distributed transaction semantics across databases or hosts.

Run:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_queue
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_scientific_revalidation_queue
```


## Backward-compatible revalidation journal migration

The revalidation queue schema migration adds `lease_generation INTEGER NOT NULL DEFAULT 0` to existing event tables without rebuilding or rewriting historical rows. The verifier accepts the pre-fencing SHA-256 event payload format only for generation-zero records, preserving legacy event hashes byte-for-byte; events with a non-zero fencing generation must use the current digest format that includes `lease_generation`. This keeps old hash-chain links verifiable while binding newer lease lifecycle records to their fencing generation. Reopening an already migrated database is idempotent and does not add journal rows or alter historical hashes.

Regression coverage constructs a database with the pre-migration schema and a valid legacy hash, initializes the current queue, verifies the chain, checks the default generation, and reopens the database to confirm row-count and hash stability. This migration preserves the existing chain; it does not provide an external trust anchor against an attacker who can rewrite the entire SQLite database.

Run:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_queue
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_executor
```


## Versioned scientific revalidation journal schema

The SQLite queue now tracks its schema in `scientific_revalidation_schema_metadata` (singleton row, integer `schema_version`). The current schema version is exposed as `SQLiteScientificRevalidationQueue.SCHEMA_VERSION` (version 2). A database without metadata is treated as an unversioned legacy database and is upgraded additively. Schema DDL, legacy event-hash backfill, and schema-version advancement run under one `BEGIN IMMEDIATE` transaction, so a failed/interrupted migration does not advertise a partially applied version and can be retried. Reopening an upgraded database is idempotent. A database declaring a schema version newer than the running code supports is rejected before journal mutation; the implementation never silently downgrades or rewrites a future schema. Historical generation-zero hashes remain verified using their legacy canonical payload, while non-zero lease generations use the current digest format.

Regression tests cover legacy upgrade, version persistence, idempotent reopen, and rejection of a future schema version without changing its version marker.



Migration reliability regression coverage now includes an injected schema-version write failure (asserting transactional rollback of the DDL and version marker) and six simultaneous initializers (asserting serialized, successful initialization with one supported schema version).


## Immutable scientific revalidation journal checkpoints

Schema version 3 adds `scientific_revalidation_integrity_checkpoints`. A trusted caller can create a checkpoint only after the complete per-job event chain verifies. Each checkpoint records the job ID, event sequence, chain-head hash, schema version, timestamp, and a canonical SHA-256 checkpoint digest. A unique key prevents duplicate checkpoints for the same job/head sequence; database triggers reject UPDATE and DELETE. `verify_integrity_checkpoints(job_id=...)` verifies the complete event chain, checkpoint digest, checkpoint-to-event head binding, supported schema version, and monotonically increasing checkpoint sequence. A later event does not invalidate an earlier checkpoint: verification proves that the earlier anchored head remains in the current valid chain, and a new checkpoint can be added for a later head.

Checkpoint creation requires the distinct SAEL action `scientific_validation.revalidation.queue.checkpoint`; verification uses the existing queue-read authorization. Configure a narrow policy for the checkpoint action. These checkpoints are tamper-evident within the retained SQLite database, not an independent trust anchor: an operator able to replace the entire database or remove its triggers can rewrite both journal and checkpoints. Production deployments should export checkpoint digests to separately administered append-only storage or a signing service.

Tests cover checkpoint creation, verification after later appends, immutable-row enforcement, and refusal to checkpoint empty or corrupted journals.


## External integrity checkpoint anchoring

The queue can export verified local checkpoints to a separately administered append-only store through adapter callbacks. `publish_external_integrity_anchor(job_id=..., anchor_writer=...)` requires the SAEL action `scientific_validation.revalidation.queue.anchor.publish`, verifies/creates the local checkpoint, emits a deterministic versioned record and validates the store receipt's anchor ID and SHA-256 digest. The adapter is responsible for durable append-only retention and authenticated transport. `verify_external_integrity_anchor(job_id=..., event_sequence=..., anchor_reader=...)` requires `scientific_validation.revalidation.queue.anchor.verify`, retrieves the remote record by deterministic key, checks its self-digest, and compares it byte-for-byte at the canonical data level with the local checkpoint.

This is an integration boundary, not a built-in cloud service or digital-signature implementation. A production adapter must use a separately administered WORM/append-only store or signing service, protect credentials outside this repository, and return authenticated receipts. SHA-256 detects record alteration but does not prove who published it; for public-key authenticity, deploy a signing adapter (e.g. KMS/HSM-backed Ed25519) and verify its signature in the adapter before treating the remote receipt as trusted. Configure narrow SAEL policies for the publish and verify actions.

Tests cover publish/verify round trip, missing remote anchors, remote tampering, and invalid writer receipts.


## Ed25519-signed external integrity anchors

The queue now supports an authenticated external-anchor path alongside the existing unsigned adapter for compatibility. `publish_signed_external_integrity_anchor(job_id=..., key_id=..., signing_key=..., anchor_writer=...)` requires the SAEL action `scientific_validation.revalidation.queue.anchor.sign`, signs the canonical versioned anchor record with Ed25519, and sends the record with `signature_algorithm`, `key_id`, and Base64 signature to the external append-only adapter. The private key is injected by trusted deployment code and is never persisted or serialized by the queue. The caller should keep it in a KMS/HSM or equivalent protected key service.

`verify_signed_external_integrity_anchor(..., public_key_resolver=...)` requires the anchor-verify SAEL action, validates the canonical record digest, resolves the public key by key ID, verifies the Ed25519 signature, and only then compares the record with the local immutable checkpoint. It fails closed for missing keys, unsupported algorithms, malformed signatures, invalid signatures, digest mismatch, or local/remote mismatch. Public keys are raw 32-byte Ed25519 encodings. The existing root `requirements.txt` already declares `cryptography>=42.0.0`; no new dependency file or private-key storage was added.

This proves authenticity only when the public-key resolver is itself trusted and key IDs are governed by a controlled registry. Production must define key rotation/revocation, pin trusted public keys, protect signer access, and use an independently administered append-only store. The unsigned publication method remains for compatibility and must not be treated as publisher-authenticated.

Tests cover signed publish/verify, wrong-key rejection, signature tampering, and malformed signature encoding.


## Ed25519 signing-key lifecycle registry

`scientific_revalidation_key_registry.py` provides a SQLite-backed trust registry for Ed25519 public keys. It stores public keys only; private keys remain in deployment-controlled KMS/HSM or secret-management infrastructure. `register_key()`, `rotate_key()`, and `revoke_key()` require distinct SAEL actions. Rotation atomically registers the replacement and revokes the prior key; key identity fields are immutable and lifecycle events are append-only. `resolve_active_public_key()` is suitable as the resolver callback for signed-anchor verification and refuses missing or revoked keys.

Revocation policy is deliberately fail-closed: verification using the active-key resolver rejects signatures from a key after revocation, including historical signatures. This is appropriate for suspected compromise but does not preserve historical validity across routine rotation. If historical acceptance is required, a future policy must add independently trusted signing-time evidence (for example a trusted timestamp plus a signed revocation effective-time record); a self-reported `created_at` field is not sufficient. The registry is a local trust-store implementation, not a distributed consensus service. Production deployments must protect the database, authorize lifecycle actions narrowly, back up and audit it, and protect private-key operations outside this repository.

Tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_key_registry
```


## TSA-bound signed external integrity anchors

`scientific_revalidation_tsa_binding.py` composes the existing Runtime TSA
provider and freshness verifier with the queue's Ed25519 signed-anchor
callbacks. It does not introduce another TSA provider, key registry, or nonce
store. Configure `TsaBoundExternalAnchorAdapter` with the trusted
`HttpTimestampAttestationProvider`, a `RuntimeCheckpointFreshnessVerifier`
bound to the existing `TimestampAuthorityKeyRegistry` and durable remote
nonce replay store, and the deployment-owned append-only writer/reader.

Pass `adapter.write` as `anchor_writer` to
`publish_signed_external_integrity_anchor()`. The adapter requests a TSA
attestation over SHA-256 of the canonical signed-anchor payload concatenated
with its Ed25519 signature, then stores the TSA authority ID, key version,
timestamp, nonce, policy version, and TSA signature beside the anchor. Pass
`adapter.read` as `anchor_reader` to
`verify_signed_external_integrity_anchor()`. The adapter fails closed for a
missing/malformed attestation, invalid TSA signature, wrong checkpoint
imprint, stale/future timestamp, key-version/revocation or compromise-policy
failure, nonce replay, and nonce-store outage. Only after TSA verification
does it return the original signed record to the queue's existing publisher
signature and local-checkpoint verification.

Example wiring (deployment-owned objects and storage callbacks are injected):

```python
adapter = TsaBoundExternalAnchorAdapter(
    anchor_writer=worm_store.append,
    anchor_reader=worm_store.read,
    timestamp_provider=tsa_provider,
    freshness_verifier=runtime_freshness_verifier,
)
queue.publish_signed_external_integrity_anchor(
    job_id=job_id, key_id=signing_key_id,
    signing_key=anchor_signing_key, anchor_writer=adapter.write,
)
result = queue.verify_signed_external_integrity_anchor(
    job_id=job_id, event_sequence=sequence,
    anchor_reader=adapter.read, public_key_resolver=anchor_key_registry.resolve_active_public_key,
)
```

The TSA adapter verifies timestamp authenticity and freshness; the queue
continues to verify publisher authenticity and exact local checkpoint binding.
Both layers are required. Production startup must still enforce the existing
RuntimeBuilder security dependency checks so the verifier uses the configured
TSA registry and remote anti-replay store. This adapter is a callback
composition boundary, not a cloud WORM implementation or proof that the
underlying scientific model is physically true.

Tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_tsa_binding
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_tsa_provider
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_tsa_security
```


### Historical TSA trust and compromise recovery

The TSA-bound anchor tests now exercise the actual
`TimestampAuthorityKeyRegistry` through `RuntimeCheckpointFreshnessVerifier`
and `TsaBoundExternalAnchorAdapter`, rather than relying only on a pinned
public-key test double. They cover routine key revocation after an attestation
was signed (historical verification remains valid when the TSA registry's
version-bound validity window permits it), rejection of attestations signed
after revocation, and root-authorized compromise quarantine.

The compromise policy is explicit and version-scoped:

- `REJECT_ALL` rejects all attestations from the compromised key version,
  including timestamps that predate the discovery time.
- `PRESERVE_PRE_COMPROMISE` accepts only attestations whose TSA-signed
  timestamp is strictly earlier than the independently root-authorized
  `effective_at` time. Attestations at or after that time are rejected.
- Both policies still enforce the key's registration/revocation validity
  window and cryptographic TSA signature. The compromise ledger itself is
  root-signed, append-only, and checked by `verify_integrity()`.

This policy does not independently prove that a timestamp was honestly issued
before a key compromise; that depends on TSA trust, protected root-key custody,
and trustworthy timestamp evidence. A local test suite demonstrates software
policy enforcement, not a production TSA certification or an external
independent time source.

Run:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_revalidation_tsa_binding
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_tsa_security
```


## Independent recovery-authorization audit checkpoints

`IndependentWitnessService` can export a signed recovery-authorization audit-head checkpoint with `create_recovery_audit_checkpoint()`. The checkpoint binds the verified event count, current hash-chain head, generation timestamp, and witness key ID/version. `verify_recovery_audit_checkpoint()` verifies the signature through the configured key registry's historical version-aware verification method, so later routine key rotation does not by itself invalidate a previously signed checkpoint.

The checkpoint is a portable evidence object intended for publication to an independently controlled immutable store or witness. Exporting it does not itself publish it externally, provide rollback protection, or prove that an external copy exists. Production deployments must persist the checkpoint outside the witness database and compare restored local audit heads against that independently retained value.

Run tests:

```bash
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_independent_witness_service
```


### External recovery-audit checkpoint comparison

`IndependentWitnessService.verify_local_audit_against_external_checkpoint()` verifies the checkpoint signature through the configured historical key registry, verifies the local append-only audit chain, and then requires an exact event-count and head-hash match. This strict equality is intended for restore validation against a retained snapshot checkpoint; it deliberately fails closed if the local audit has advanced since that checkpoint. Deployments should publish a fresh checkpoint after each accepted audit batch or implement a separately authenticated checkpoint lineage before allowing later heads.

This method does not publish to remote storage. The checkpoint must be retained outside the witness database under independent administrative and failure domains. A valid signature alone does not prove freshness or that the external store has not rolled back; deployments must also protect the external store's version/sequence metadata.


 
### External checkpoint publication contract

IndependentWitnessService.publish_recovery_audit_checkpoint() accepts an independently operated store adapter implementing put_if_newer(checkpoint) and get_latest(). Publication is accepted only when the store confirms the write and a read-back returns the exact signed checkpoint; the signature is verified before and after publication. The adapter's put_if_newer operation must provide atomic monotonic/CAS semantics across writers. The repository currently defines this adapter contract and service-side verification, not a production remote storage backend. A deployment must implement the contract over independently administered immutable/versioned storage and protect its sequence metadata against rollback.

IndependentWitnessService.verify_latest_external_audit_checkpoint() retrieves the retained checkpoint and compares it against the local verified audit chain. It fails closed when no checkpoint exists or the local chain differs.



### SQLite external checkpoint reference adapter

The existing service includes SQLiteExternalCheckpointStore, a reference implementation of the external-store compare-and-swap contract. It serializes writers with BEGIN IMMEDIATE, persists the latest signed checkpoint, rejects lower event counts, rejects same-count/different-head equivocation, and supports read-back after process restart. It also permits an identical checkpoint to be re-submitted idempotently.

This is a development/single-host reference adapter only. SQLite on the same host is not an independent trust domain and does not provide remote WORM guarantees, independent backup custody, or protection against an administrator rewriting both databases. Production must replace it with independently administered remote storage with atomic conditional writes and rollback-resistant version metadata.


### PostgreSQL external checkpoint adapter and recovery execution state

`PostgreSQLExternalCheckpointStore` implements the external checkpoint-store contract using an injected DB-API connection factory. Its atomic conditional UPSERT accepts only a strictly newer sequence with a different audit head; a follow-up read classifies stale submissions, exact idempotent retries, and same-sequence equivocation. The table must be provisioned separately by a migration identity, and the application connection should use verified TLS and least-privilege credentials. Live concurrency coverage is opt-in through `BRAHMA_TEST_POSTGRES_DSN`; unit tests alone do not establish production database availability or operational hardening.

The recovery execution ledger now has explicit durable states: `EXECUTION_STARTED`, `EXECUTED`, and `REQUIRES_RECONCILIATION`. Tests cover process/service restart persistence and global idempotency-key uniqueness. This ledger is a state-transition primitive, not yet a complete protected restore facade: callers must not treat `begin_recovery_execution()` as having verified witness attestation, external checkpoint freshness, or TSA policy. The restore operation must remain blocked until a dedicated orchestration boundary performs all those checks and invokes the executor without a bypass path.


### Recovery execution authorization-expiry gate

Before transitioning a consumed recovery authorization into `EXECUTION_STARTED`, the witness service now re-checks its persisted `expires_at` against the execution-start timestamp. A consumed approval therefore cannot be held indefinitely and started after its authorization window has closed. This is a narrow authorization-lifecycle gate; it does not replace the planned orchestration that verifies the signed witness attestation, external checkpoint equality, and TSA freshness immediately before invoking a restore executor.


### Protected recovery orchestration boundary (initial)

`IndependentWitnessService.execute_protected_recovery()` is an initial orchestration boundary. It binds the signed Witness attestation to the canonical recovery-bundle digest and checkpoint sequence, verifies the attestation through the configured historical key registry, then requires injected external-checkpoint and TSA-freshness verifiers to return exactly `True` before the durable execution-start transition. Only after those gates does it invoke the injected executor and persist a SHA-256 digest of the returned result. Executor exceptions and invalid result types move the started operation to `REQUIRES_RECONCILIATION`.

The external-checkpoint and TSA callbacks are trusted integration adapters; this method does not itself establish their remote trust roots, TLS configuration, nonce persistence, or freshness semantics. Deployments must inject independently validated implementations and ensure callers cannot invoke the underlying restore executor through an alternate path. The executor must support idempotency-key semantics because a process can crash after the external restore side effect but before the local completion record commits. Such an ambiguous outcome must be reconciled, never blindly retried. Unit tests cover gate ordering, fail-closed behavior, and executor-failure quarantine; they do not constitute production recovery certification.


### Protected recovery orchestration bypass regression coverage

The recovery orchestration tests now explicitly verify that a false TSA freshness result and a Witness attestation sequence mismatch both prevent executor invocation and leave no durable execution-start record. These tests validate the orchestrator's gate ordering and fail-closed behavior. They do not prove that every repository caller is forced through this method; repository-wide executor call-site inventory and deployment-level access control remain required before claiming direct-executor bypass prevention.


### Recovery Witness timestamp boundary

The protected recovery orchestrator rejects a Witness attestation whose `witnessed_at` field is not a non-negative integer or is later than the orchestrator's supplied execution time. This prevents a future-dated signed attestation from being treated as valid historical evidence. The timestamp is still not an independent trusted clock by itself: deployments must supply a trustworthy `now` value and enforce TSA token time, nonce replay, and allowed-age policy in the TSA freshness adapter.


### Runtime execution-path inventory for protected recovery (2026-12)

A source-level inventory of the current Runtime entry point found two distinct agent execution paths in `ENGINEERING/RUNTIME/runtime.py`:

- Protected mode requires a booted Runtime, checks that the exact Agent object is registered for its UID, then delegates to `_protected_boot_manager.execute_agent(...)`.
- Compatibility mode requires a running Kernel, initializes the Orchestrator, and delegates to `orchestrator.execute_pipeline(agent)`.

The inspected `ENGINEERING/CORE/IMPLEMENTATION` directory contains the Independent Witness recovery state/orchestration service, but no dedicated recovery restore executor or recovery-specific Runtime facade was found in that directory listing. The Runtime agent-dispatch path is not itself a recovery restore API, so it must not be described as an already-enforced recovery boundary. This inventory is scoped to the inspected Runtime entry point and Core implementation directory; it is not a proof that no restore-capable call site exists elsewhere in the repository.

**Integration decision:** do not route recovery through generic `Runtime.execute(agent, observation, objective)`. A future recovery facade must accept a typed recovery request, invoke the protected Witness orchestration, and own the only deployment-authorized restore capability. The underlying restore adapter should not be exposed to Agents or general Runtime services. Until that facade and a repository-wide call-site audit exist, direct-executor bypass prevention remains open.


### Typed Protected Recovery Facade (initial implementation)

`RecoveryExecutionRequest` is an immutable typed request carrying authorization ID, recovery bundle, idempotency key, trusted execution timestamp, and signed Witness attestation. `ProtectedRecoveryFacade` accepts only this exact request type and delegates exclusively to `IndependentWitnessService.execute_protected_recovery()`, keeping the restore callable behind the facade's private object interface. Regression tests cover rejection of untyped dictionaries and successful delegation through the Witness orchestration.

This is an application-level boundary, not a Python sandbox or a complete capability-isolation mechanism. Python callers with process-level access can introspect objects or import the service module. Production deployment must keep the facade and restore adapter in a separately permissioned service/process, avoid exporting restore credentials/callables to Agent contexts and RuntimeServices, and complete repository-wide restore call-site inventory before claiming bypass prevention.


### Recovery IPC authentication and replay protection (initial)

`RecoveryIPCAuthenticator` adds an authenticated service-envelope primitive for a future isolated recovery process. Envelopes bind the trusted principal name, issued-at timestamp, unique nonce, and complete payload under HMAC-SHA256. The verifier enforces a configured age window, rejects unknown principals and tampering, and atomically consumes each (principal, nonce) pair in a SQLite replay ledger.

This is a transport-neutral authentication primitive, not yet a complete IPC server or deployment boundary. HMAC credentials must be provisioned only to separately permissioned trusted services; never share them with Agents or Runtime tool contexts. Production must use authenticated transport (prefer mutually authenticated TLS for remote IPC, or OS peer-credential checks plus a protected local socket for same-host IPC), secret-manager custody, key rotation/revocation, bounded nonce retention, rate limiting, and a trusted clock. The nonce ledger's SQLite durability and backup/restore behavior must be assessed for the target deployment. The HMAC client signing helper is for trusted service integration/tests only and must not be exposed to untrusted callers.


### Protected Recovery IPC dispatch bridge (initial implementation)

`ProtectedRecoveryIPCHandler` now accepts an authenticated envelope, delegates principal/signature/expiry/nonce verification to `RecoveryIPCAuthenticator`, enforces an exact allowlisted payload schema, converts the payload into an immutable `RecoveryExecutionRequest`, checks that its execution timestamp matches the authenticated transport time, and delegates to `ProtectedRecoveryFacade`. Tests cover typed dispatch, unexpected-field rejection, and clock mismatch.

This remains a transport-neutral dispatch bridge. It is not a Unix-domain socket/TCP server and does not verify OS peer credentials or mTLS identity. A production transport must authenticate the operating-system or certificate principal before handler invocation, map that identity to the HMAC principal, protect key custody, and prevent direct access to the restore executor. The current HMAC helper and in-process handler tests do not prove process isolation or end-to-end IPC security.


### Linux Unix-domain socket recovery transport (initial implementation)

`UnixRecoveryIPCServer` now provides a local newline-delimited JSON transport for `ProtectedRecoveryIPCHandler`. On Linux it reads peer credentials using `SO_PEERCRED` and accepts only explicitly configured UIDs. It applies a bounded request frame, uses a private socket mode (`0600`), refuses to replace a pre-existing non-socket filesystem path, and removes its socket path on explicit close. Integration tests exercise an allowed peer UID, rejected UID, oversized frame, and non-socket path protection.

This is a Linux-specific initial transport, not a complete hardened production daemon. It relies on filesystem ownership/mode and peer UID (not per-GID policy). It now bounds each client read with configurable `client_timeout_seconds` (default 5 seconds) and caps active client handler threads with `max_concurrent_clients` (default 8); excess connections are closed rather than queued for unbounded worker creation. The in-flight shutdown regression test sends a newline-delimited frame; its test fixture must use a single escaped newline (`\\n` in Python source) so the handler receives a complete JSON line before the drain assertion. The server uses non-daemon bounded handler threads and `server_close()` waits for active handlers to finish; call `shutdown()` from a thread other than `serve_forever()`, then `server_close()` for orderly draining. A handler blocked in external application code can still delay shutdown until that code returns, so handlers must have their own bounded downstream timeouts. IPC credential audit anchoring reuses the existing `IndependentWitnessService` Ed25519 signing key and external checkpoint store contract. `create_ipc_key_audit_checkpoint()` first verifies the credential hash chain, then signs an `IPC_CREDENTIAL_AUDIT_HEAD` checkpoint. `publish_ipc_key_audit_checkpoint()` verifies, publishes with monotonic `put_if_newer`, reads back exact equality, and verifies again. `verify_local_ipc_audit_against_external_checkpoint()` checks checkpoint signature, stream type, event count, and head hash. Recovery-authorization checkpoints and IPC-credential checkpoints share the signed checkpoint envelope schema but are type-separated; an IPC verifier rejects a recovery-audit checkpoint. This is an adapter-level integration: actual independent remote custody, KMS custody, deployment credentials, and live PostgreSQL infrastructure remain deployment responsibilities. The IPC credential lifecycle also appends `REGISTERED`, `ROTATED`, and `REVOKED` events to `recovery_ipc_audit_events`. Each event is SHA-256 chained to the prior event and `verify_key_audit_chain()` checks sequence continuity, previous-hash links, and event hashes. This is tamper-evident against accidental or partial row modification, not independently immutable against an attacker who can rewrite the entire SQLite database; production trust requires periodic signed external checkpoints and independent custody. HMAC principal lifecycle now has a durable SQLite metadata registry with monotonic key versions, key fingerprints (never raw key material), rotation and revocation events, and persistent revocation checks. `rotate_principal_key()` expects the replacement key to be provisioned in an external KMS/secret manager first; after rotation, processes still configured with the old key fail startup fingerprint validation. Every authenticated request re-reads durable version/revocation state so separate authenticator processes fail closed after rotation/revocation. The authenticator serializes in-process key rotation and re-checks key version, revocation, and key fingerprint inside the same SQLite writer transaction that consumes the nonce, preventing a request verified against an obsolete key from racing a concurrent revocation/rotation. Separate authenticator processes observe durable lifecycle changes on each request. Tests cover cross-process stale-key rejection and confirm raw key material is not persisted. This metadata ledger is not itself a secret manager or tamper-proof audit store; external KMS rollout must still coordinate secret distribution before activating the new version. It still has no systemd socket activation or dedicated structured audit sink. Deploy with a dedicated service UID, a parent directory owned by that service and mode `0700`, strict service manager sandboxing, and HMAC credentials stored outside Agent/Runtime processes. The HMAC envelope verification remains mandatory after OS peer authentication. Review socket startup race handling and add process-level deployment tests before production use.


### Joint recovery-security readiness reconciliation

`IndependentWitnessService.reconcile_recovery_security_state()` now provides a fail-closed readiness check across the two separately signed audit streams: `IPC_CREDENTIAL_AUDIT_HEAD` and `RECOVERY_AUTHORIZATION_AUDIT_HEAD`. It requires both checkpoints, verifies each Ed25519 signature through the historical key registry, enforces the exact stream type, rejects future-dated or stale checkpoints, re-verifies both local hash chains, and requires each local event count and head hash to equal its externally retained signed checkpoint. The two checkpoint generation times must also be within the configured maximum snapshot skew.

A fully verified and aligned state returns `READY`. A verified pair whose snapshot timestamps exceed the allowed skew returns `REQUIRES_RECONCILIATION`; missing checkpoints, invalid signatures, wrong stream types, stale/future timestamps, local chain corruption, or local/external head mismatch raise a blocking error. Defaults are a 300-second maximum checkpoint age and 30-second maximum snapshot skew; callers must supply a trustworthy `now` value and tune these windows to their operational publication cadence.

The method verifies the supplied signed checkpoint objects; it does not itself retrieve them from a remote store, establish independent custody, or prove that the store's history cannot be rolled back. Production callers must fetch both checkpoints from independently administered stores and protect their monotonic metadata. Tests cover matching readiness, missing evidence, stale/future evidence, cross-stream substitution, local ledger tampering, and mismatched checkpoint snapshots.

Run:

```bash
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_independent_witness_service
```


### Protected Recovery execution gate integration

Protected recovery now requires a fourth trusted callback, `joint_security_reconciliation_verifier(bundle, attestation, now)`, after Witness attestation, external recovery-checkpoint verification, and TSA freshness verification, and before the durable `EXECUTION_STARTED` transition. The callback must return a mapping whose `status` is exactly `READY`; missing, non-mapping, `BLOCKED`, `REQUIRES_RECONCILIATION`, or any unknown result fails closed and the restore executor is not invoked. The typed `ProtectedRecoveryFacade` requires and forwards this verifier, so callers cannot silently omit the joint audit gate through that boundary.

The verifier adapter is responsible for retrieving both independently retained checkpoint objects and calling `reconcile_recovery_security_state()` with the configured trusted key registry and a trustworthy current timestamp. The core orchestration deliberately does not fabricate checkpoint inputs or silently fetch them from an untrusted location. The gate is evaluated before the durable execution-start record, so a failed readiness check leaves the protected recovery operation unstarted.

The reconciliation API is an instance method because it verifies this service instance's local IPC and recovery-authorization ledgers. This corrects the earlier static-method declaration mismatch.


### Repository-wide recovery bypass regression guard

Added AST-based CI regression checks to the Independent Witness test suite. The checks scan production Python modules under `ENGINEERING/` for direct calls to `execute_protected_recovery`, references to the private `_restore_executor` capability, and injected `restore_executor` parameters outside the trusted Witness implementation. They also assert that the only internal orchestration delegation is made from the typed facade's `execute()` method and that the public Runtime module does not import or retain recovery executor capabilities.

These are source-level guardrails, not a security sandbox: dynamic imports, reflection, native extensions, code outside the scanned tree, or compromised deployment credentials are not contained by an AST test. The trusted recovery service still requires a separately permissioned process, OS-enforced IPC peer identity, least-privilege filesystem/database access, and deployment-level controls. No claim is made that the repository now has a concrete restore backend or that all privileged OS-level bypasses are prevented.


### Isolated recovery service daemon entrypoint (Linux initial deployment boundary)

Added `ENGINEERING/CORE/IMPLEMENTATION/recovery_service_daemon.py` as a systemd-friendly process entrypoint. It loads a trusted handler factory from `BRAHMA_RECOVERY_FACTORY=module:callable`, obtains the socket path and explicit allowed peer UID list from deployment environment, and starts the existing `UnixRecoveryIPCServer`. It supports bounded request size, client timeout, and concurrent-client configuration. SIGTERM/SIGINT stop accepting new connections; server close waits for bounded in-flight handlers before removing the socket.

The factory module must be installed in a root-owned, non-writable deployment location and load signing keys/HMAC credentials from an approved secret provider. Environment configuration is assumed to be controlled by the service manager; it must not be supplied by Agents, Runtime prompts, or user-controlled process launchers. The daemon does not itself provision credentials, create a separate Linux account, change filesystem ownership, install systemd units, or establish mount/network namespaces. Those remain explicit deployment tasks. Linux `SO_PEERCRED` is the supported transport; Windows service/Named Pipe support is not implemented.

Tests cover factory-spec validation, mandatory deployment configuration, UID parsing, socket permissions, and daemon construction. This is an initial process entrypoint, not a claim of complete production isolation.


### Linux systemd recovery-service hardening

Added deployment template `DEPLOYMENT/systemd/brahma-recovery.service`. It runs the daemon as the dedicated `brahma-recovery` account, uses a separate `brahma-recovery-clients` group for approved IPC clients, creates restricted runtime/state directories, applies a restrictive umask, and enables systemd sandbox controls including `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, private temporary/devices, kernel/control-group protections, empty Linux capability sets, and AF_UNIX-only networking. The socket is explicitly configured as mode `0660`; the daemon permits only `0600` or `0660`.

Deployment prerequisites: provision the service account and client group through the host configuration-management system; install the repository/package under a root-owned read-only path; create `/etc/brahma/recovery-service.env` with root-only access; provision the trusted factory and secrets through a separate secret manager; and ensure only the intended Runtime identity belongs to the client group. The unit is a hardening template and has not been installed or exercised on a production Linux host. Validate every `ReadWritePaths`, Python import path, database location, and secret-provider socket against the actual deployment before enabling it. Do not grant Runtime access to the service's state directory or signing keys.

For group-based socket access, the daemon now accepts an explicit socket mode of `0600` or `0660`, configured using `BRAHMA_RECOVERY_SOCKET_MODE`. It rejects world-accessible modes such as `0666`. The systemd unit restricts network address families to `AF_UNIX`, since recovery IPC is local-only. These controls provide a host deployment boundary only when account/group membership, parent directory ownership, service files, and environment configuration are administered by a trusted host operator.


### Two-process Unix Recovery IPC integration tests

Added Linux-only multiprocessing integration tests that start the Unix recovery IPC server in a child process and connect from the test runner as a separate client process. The allowed current UID must reach the request handler and receive its response; a UID deliberately absent from the server allow-list must receive a peer-identity rejection before handler dispatch. The child process is stopped through an event, joined, and checked for a clean exit; a timeout fallback terminates a stuck test child.

These tests exercise the actual AF_UNIX socket and kernel-provided `SO_PEERCRED` UID check across a process boundary. They use a minimal probe handler and do not yet exercise the full HMAC-authenticated `ProtectedRecoveryIPCHandler`, the daemon factory, the systemd sandbox, separate provisioned Linux service accounts, or an actual restore executor. The `os.getuid()+1` case is an allow-list rejection simulation, not a real second OS account. A deployment acceptance test must run Runtime and Recovery under separately provisioned UIDs and validate the installed systemd unit on a Linux host.


### Authenticated two-process recovery IPC integration

The recovery IPC server now accepts an injectable clock dependency (defaulting to the system clock) so request freshness checks can be exercised deterministically without weakening production defaults. Added a separate-process integration fixture that runs the real `UnixRecoveryIPCServer`, `RecoveryIPCAuthenticator`, and `ProtectedRecoveryIPCHandler` over an AF_UNIX socket. The tests send a signed HMAC envelope from the test/client process, verify typed request construction and dispatch to a recording facade, replay the same nonce and expect rejection, and tamper with a signed payload and expect signature rejection.

The integration uses a recording facade rather than a production restore executor. It proves transport + peer UID + HMAC + schema/typed dispatch + persistent nonce replay handling across a process boundary; it does not prove real restore execution, external checkpoint/TSA/Witness gates, actual separate Linux service accounts, or systemd sandbox enforcement. Existing peer-UID allow-list tests remain separate. Production key material must still be provisioned outside source control and only into the trusted service identity.


### Crash-safe recovery startup reconciliation

Added `IndependentWitnessService.quarantine_incomplete_recovery_executions(now=...)`. At service startup it atomically enumerates durable `EXECUTION_STARTED` rows and moves every unresolved operation to `REQUIRES_RECONCILIATION`, preserving authorization ID, bundle digest, idempotency key, and original start time for operator review. It never replays the restore operation. Repeated startup scans are idempotent, and completed `EXECUTED` records remain unchanged.

The operation is exposed through `ProtectedRecoveryFacade.reconcile_on_startup()` and `ProtectedRecoveryIPCHandler.reconcile_on_startup()`. The daemon factory must call this hook successfully before constructing/opening the IPC listener; a missing hook or invalid result fails startup closed. Added tests for multiple interrupted operations, completed-operation preservation, idempotent subsequent startup, invalid clock/reason, and refusal to complete an operation after it has been quarantined.

This is conservative crash handling: a process crash after the external restore has actually completed but before `EXECUTED` is committed will also be quarantined. It deliberately requires an independent operator/reconciliation workflow to establish the real-world restore outcome. Exactly-once side effects cannot be guaranteed by a local SQLite transaction alone; a production restore backend must support durable idempotency or a queryable operation receipt before any safe automated recovery/retry policy is introduced.


### Evidence-gated recovery outcome reconciliation

Added `IndependentWitnessService.reconcile_recovery_execution()` for operations already in `REQUIRES_RECONCILIATION`. It accepts an independent backend receipt and an operator approval only through explicit verifier callbacks that must return exactly `True`. Both evidence objects are bound to the same authorization ID; the receipt must also match the persisted bundle digest and idempotency key and contain a non-future observation time.

A verified `EXECUTED` receipt with a valid result digest closes the quarantined state as `EXECUTED`. A verified `NOT_EXECUTED` receipt does **not** reopen the old authorization: it returns `REAUTHORIZATION_REQUIRED` while preserving the quarantined state. No automatic retry path is provided. Every accepted decision stores SHA-256 digests of the receipt and operator approval in a separate append-only hash-chained reconciliation audit table, with a verifier for that chain.

Security boundary: the verifier callbacks are trust anchors and must be implemented by independently authenticated backend-receipt verification and a cryptographically verified, role-authorized operator approval workflow. The current API does not itself define or provision those trust roots, and the hash chain is tamper-evident rather than immutable without external checkpointing. Until those verifiers and their keys are deployed, callers must fail closed and must not use permissive callbacks in production.


### Authenticated IPC test newline framing correction

The two-process HMAC IPC integration tests now send and read an actual LF frame delimiter (one newline byte), matching the Unix socket server's newline-delimited JSON protocol. A test-fixture escaping error had emitted the two-character sequence backslash+n instead; the server correctly rejected the incomplete frame and closed the connection, which surfaced in CI as an empty-response JSON decode error. This correction is limited to test transport framing and does not relax server validation or change production IPC behavior. The targeted integration tests and full workflow must be rerun to establish the resulting status.


### Cryptographically verified dual-control recovery approval primitive

Added `Ed25519DualControlApprovalVerifier` as a concrete verifier for the operator-approval trust boundary used by recovery reconciliation. It accepts an allow-list of operator public keys provisioned by an independently administered trust source and verifies a canonical Ed25519-signed approval bound to the exact authorization ID and SHA-256 digest of the independent backend receipt. The approval schema requires a distinct requester and approver, an explicit `APPROVE_RECONCILIATION` decision, and a bounded validity interval. Unknown approvers, same-person approvals, receipt/authorization substitution, expired approvals, schema changes, and invalid signatures fail closed.

The verifier is a primitive, not a deployed identity/approval service: production must securely provision and rotate the trusted public-key allow-list, authenticate requester identity, protect approval signing keys, and call this verifier from the existing `operator_approval_verifier` callback. The requester identity field is asserted by the signed approval but must be independently authenticated by the issuing workflow; this class does not establish identity on its own. Added tests cover valid signatures, separation of requester/approver, receipt binding, expiry, and signature tampering. Full CI is required before treating this milestone as validated.


### Dual-control signature tampering regression correction

The first full test run for the Ed25519 dual-control approval primitive found one test-design issue: the tampering test changed the signed decision to `DENY`, which correctly triggered the earlier policy-validation guard before signature verification. The regression test now mutates the signed `approval_id` while preserving a permitted decision, ensuring the test reaches and exercises the signature-integrity check itself. This is a test-only correction; the verifier's fail-closed policy checks are unchanged.


### Integrated receipt-bound dual-control reconciliation

Added `reconcile_recovery_execution_with_dual_control` as the signed-approval entry point for the recovery reconciliation state machine. It computes the canonical SHA-256 digest of the exact independent receipt, verifies the approval with `Ed25519DualControlApprovalVerifier` against that digest, authorization ID, and current time, and delegates to the existing reconciliation transaction only after the receipt and approval gates pass. The legacy callback-based method remains available for existing test/integration adapters; production callers requiring dual control should use the new entry point and supply an independently provisioned trusted approver key set. Added integration tests for a valid signed approval and for receipt-substitution rejection while preserving quarantine state. This does not itself deploy operator identity authentication or key custody; those remain external trust dependencies.


### Dual-control integration test import correction

The first CI run after adding the signed receipt-bound reconciliation integration reported one test error: the positive-path test referenced `hashlib.sha256` without importing `hashlib` in the test module. The production reconciliation implementation and the receipt-substitution negative-path test were not implicated. Added the missing standard-library import; rerun the full workflow to verify the positive path and PostgreSQL checkpoint suite together.


### Durable operator identity-key lifecycle and revocation

Added `SQLiteOperatorKeyLifecycleRegistry` as a persistent trust-store adapter for Ed25519 operator public keys. It supports registration, monotonically versioned rotation, explicit revocation, validity windows, SHA-256 key fingerprints, and a hash-chained lifecycle audit ledger. The dual-control approval verifier can now resolve the approver key from this registry at verification time, so a revoked or out-of-window key cannot authorize a new reconciliation. Tests cover register/resolve/rotate/revoke, lifecycle audit verification, registry-backed signature verification, and rejection after revocation.

Security boundary: this component manages public-key trust records; it does not authenticate the human operator, protect private signing keys, or make its local SQLite database tamper-proof against a privileged host administrator. Production deployment must bind operator IDs to an independently authenticated identity provider, keep private keys in a separate protected signing service/HSM, and administer/backup the registry independently. CI must pass before this change is considered validated.


### Authenticated operator identity assertion and replay protection

Added `AuthenticatedEd25519DualControlApprovalVerifier`, an identity-aware extension of the receipt-bound dual-control verifier. It requires a signed identity assertion from an explicitly trusted issuer, checks issuer, subject, audience, validity interval and a bounded assertion lifetime, requires the assertion subject to equal the approval approver, and binds the assertion to the exact canonical approval digest. A durable SQLite uniqueness constraint consumes each issuer/token ID once, preventing replay across verifier instances sharing the replay database. The verifier validates the operator's approval signature against the current active key in `SQLiteOperatorKeyLifecycleRegistry` and rejects invalid identity, key revocation, receipt substitution, and assertion replay. Regression tests cover valid identity, replay, and subject substitution.

This is an adapter contract for an external IdP, not a complete OIDC/SAML implementation. Production must verify the issuer's key-discovery/rotation process out of band, map immutable IdP subjects to provisioned operator IDs, secure and independently back up the replay database, protect the issuer signing key, and use trusted synchronized time. The approval signer must include `approval_sha256` in the signed identity assertion. Full CI remains the acceptance gate.


### OIDC RS256 identity-token verification and JWKS rotation

Added `OIDCOperatorIdentityApprovalVerifier` as an OIDC ID-token verification adapter. It accepts an out-of-band trusted issuer, JWKS URI, audience, and a configuration provider that retrieves the issuer's discovery/JWKS metadata over validated TLS. It enforces RS256 only, validates RSA signing keys (minimum 2048-bit modulus), matches the configured issuer and JWKS URI to discovery metadata, selects exactly one key by `kid`, and consults the configuration provider for each verification so key rotation is observed. It validates `iss`, `sub`, `aud`/ `azp`, `iat`, `nbf`, `exp`, bounded token lifetime and clock skew, then binds the immutable subject to the approval approver and the ID token to the exact approval SHA-256. The operator's separate Ed25519 signature and receipt binding remain mandatory. A durable unique issuer/JTI ledger rejects token replay. Added generated-key tests for valid tokens, replay, and issuer-claim substitution.

This is a verifier core, not a full OIDC relying-party deployment: discovery/JWKS fetching, TLS validation, cache policy, issuer onboarding, subject-to-operator provisioning, nonce/state flow for interactive login, and operational monitoring must be supplied by a hardened identity integration service. The verifier does not fetch arbitrary token-provided URLs. Full CI is the acceptance gate.


### Zero-Trust Recovery Approval Gateway and immutable OIDC subject mapping

Added `SQLiteOIDCSubjectBindingRegistry` to map the immutable pair (OIDC issuer, OIDC subject) to a stable BRAHMA operator ID. Existing mappings cannot be silently reassigned; conflicting subject/operator bindings fail closed, and revocation disables resolution. `OIDCOperatorIdentityApprovalVerifier` optionally resolves OIDC subjects through this registry and, when mapping is enabled, confirms that the mapped BRAHMA operator has an active Ed25519 signing key before accepting the approval.

Added `ZeroTrustRecoveryApprovalGateway` as the policy entry point for recovery reconciliation. It requires the requester identity from the authenticated API principal, matches it to the signed approval requester, rejects self-approval and unsupported decisions, and delegates only through the OIDC-backed dual-control verifier and independent receipt verifier. Tests cover immutable subject mapping, revocation, mapped operator verification, requester impersonation rejection, and self-approval rejection.

Trust boundary: the gateway does not authenticate HTTP sessions itself; the hosting API must derive `authenticated_requester_id` from verified server-side credentials, never from a request body. The SQLite subject registry is a local adapter and needs independent administration, backups, and access control in production. Full CI is the acceptance gate.


### OIDC mapped-operator regression correction

The new mapped-subject integration test initially created an immutable OIDC subject-to-operator mapping but did not provision the corresponding BRAHMA operator's Ed25519 public key in the separate operator key registry. The verifier correctly failed closed because a mapped identity without an active signing key cannot approve recovery. Updated the test fixture to provision the mapped operator key explicitly; no production trust check was weakened. CI rerun required.
