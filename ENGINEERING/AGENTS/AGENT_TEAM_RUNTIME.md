# BRAHMA Specialist Agent Team Runtime

**Status:** Initial executable backend integration (text-only, controlled; not production security certification).

## What this adds

The website specialist roster now has a corresponding Python runtime service built on existing BRAHMA components:

- GeminiAgent / UniversalAgent for the cognitive cycle;
- OrchestrationRouter for capability-based specialist selection;
- InMemory for per-agent, per-run working memory;
- SecurityManager for authenticated API permission checks.

The runtime creates a specialist identity, objective, capability and context for each request. It supports one primary specialist and an optional independent Research Agent review. The Gemini provider remains replaceable behind the existing UniversalAgent implementation.

## Intent routing (updated)

Both the website and Python runtime use weighted domain-intent matching rather than the former first-keyword-wins rule. Specific phrases (for example, "quantum circuit", "debug Python", "investment portfolio", "lesson plan", or Hindi equivalents) carry more weight than generic verbs such as "explain" or "help". The runtime converts the winning domain to a capability and lets the existing OrchestrationRouter select the specialist. An explicit agent selection overrides automatic routing.

Current regression cases cover:
- Python/API debugging -> Software Engineering Agent;
- quantum-circuit explanation -> Science Agent, not Education Agent;
- Hindi/Hinglish Python debugging -> Software Engineering Agent;
- investment/tax questions -> Finance Agent;
- symptom questions -> Health Information Agent;
- generic ambiguous requests -> Research Agent.

The routing system selects one primary agent. Multi-domain collaboration is not automatic: the optional reviewer is explicitly enabled with `collaborate=true`.

## Bounded multi-agent collaboration (new)

The optional collaboration workflow is exposed through the authenticated API:

- Request field: `workflow: "multi_agent"` (default remains `"single"`).
- The Research Agent planner proposes 2-3 focused subtasks as JSON.
- The engine validates every subtask against the fixed 12-agent allowlist, title/task length bounds and maximum task count.
- Specialist subtasks execute sequentially; no parallel fan-out is permitted.
- A separate Research Agent review pass checks the combined outputs for gaps, contradictions, unsupported claims and safety issues.
- The response contains the goal, ordered specialist outputs, final review and explicit `bounded_sequential_text_only` execution policy.

The website exposes this through the optional **Multi-agent workflow** checkbox. It only works when the separately deployed BRAHMA Agent API is connected. Without that backend, the checkbox cannot run multi-agent execution.

### Safety and cost boundaries

- Maximum 3 specialist subtasks plus one final reviewer call per request (planner + 3 specialists + reviewer; fewer calls when the plan has fewer tasks).
- No shell, filesystem, browser, email, financial transaction, device or arbitrary external tools.
- No self-escalation: planner can select only IDs in the hard-coded allowlist.
- No external side effects; the workflow returns text analysis only.
- Malformed plans, unknown agent IDs, empty outputs and over-limit requests fail closed.
- The workflow is sequential and bounded, but it does not yet have a durable audit store, user-specific budgets, approval signatures or cancellation of provider calls.

### Collaboration tests

Run both suites from repository root:

    python -m unittest ENGINEERING.AGENTS.test_team_runtime ENGINEERING.AGENTS.test_collaboration_engine -v

The committed GitHub Actions workflow `.github/workflows/agent-team-tests.yml` completed successfully on 2026-12-29: Python module compilation and the bounded-collaboration plus authority/audit unit-test suites passed. This verifies those CI checks only; it does not verify live Gemini credentials, production deployment, API/browser integration, or all existing repository tests.

## Execution authority and audit (new)

The authenticated API now has an audit-backed authority boundary:

- SQLite audit events are append-only through database triggers and linked by a SHA-256 hash chain.
- Task content is not stored in the audit payload; only its SHA-256 digest, character count, workflow and bounded execution policy are recorded.
- The execution-enabled switch is stored in the same SQLite database so an emergency stop survives service restarts and is observed by other API workers sharing that database.
- Before each task, the service verifies the audit chain and checks the persisted execution switch. A failed integrity check or emergency stop blocks execution.
- Admin-only endpoints use a separate `BRAHMA_AGENT_ADMIN_KEY` (minimum 32 characters):
  - `GET /v1/authority/status`
  - `POST /v1/authority/emergency-stop`
  - `POST /v1/authority/resume`
- The status endpoint reports audit integrity and whether execution is enabled. Resume verifies the audit chain before re-enabling execution.

### Required environment configuration

    BRAHMA_AGENT_ADMIN_KEY=generate_a_separate_32_plus_character_secret
    BRAHMA_AGENT_AUDIT_DB=/secure/persistent/path/brahma_agent_audit.sqlite3
    BRAHMA_AGENT_EXECUTION_ENABLED=true

Keep the SQLite file on persistent storage with restrictive filesystem permissions and backups. Do not expose the admin key to browser JavaScript or the public website.

### Audit and emergency-stop limitations

The ledger is tamper-evident, not tamper-proof: a host administrator able to alter the database and its triggers can rewrite it. For stronger assurance, export signed checkpoints to a separately controlled append-only service or object store. The stop state is shared by processes only when they use the same SQLite database file on storage with correct SQLite locking semantics. It is not a distributed kill switch across independent databases/regions. Emergency stop prevents new task admission; it does not cancel a Gemini request already in flight. The API records per-specialist completion metadata and task/output hashes; raw prompt and answer text are intentionally excluded from those audit events.

## API

Start the service from the repository root:

    uvicorn ENGINEERING.AGENTS.agent_team_api:app --host 127.0.0.1 --port 8765

Required server-side environment variables:

    GOOGLE_API_KEY=your_server_side_google_api_key
    BRAHMA_AGENT_API_KEY=generate_at_least_32_random_characters
    BRAHMA_AGENT_ALLOWED_ORIGINS=https://ramendrarajput.github.io

BRAHMA_AGENT_ALLOWED_ORIGINS must contain only exact website origins that should be allowed. Never put GOOGLE_API_KEY in browser code, HTML, JavaScript, GitHub Pages configuration or a public repository.

### Endpoints

- GET /health — basic process health only.
- GET /v1/agents — authenticated specialist catalogue.
- POST /v1/agent-team/run — authenticated specialist execution.

Example JSON request:

    {
      "task": "Explain how a Python async API should handle cancellation.",
      "agent_id": "engineering",
      "collaborate": true
    }

The API requires Authorization: Bearer <BRAHMA_AGENT_API_KEY>. The browser-side integration must keep that token in volatile page memory only; do not persist it in localStorage. Use HTTPS outside localhost.

## Authority and safety boundary

- The API key authenticates a single configured web client identity.
- SecurityManager checks explicit agent.execute / agent.list permission and policy.
- Specialist agents receive no shell, filesystem, browser, email, finance transaction, device or arbitrary tool permissions.
- The current Gemini executor produces text output only. It must not claim external side effects were performed.
- collaborate=true runs one independent reviewer after the primary agent; it does not create an unbounded agent swarm.
- Input length is bounded and a per-process request limiter is included.

## Known limitations

This is a controlled initial backend, not a fully autonomous production platform. It does not yet provide user accounts, per-user credentials, durable audit storage, distributed rate limiting, persistent memory, signed approvals, sandboxed tool execution, cancellation of an in-flight Gemini request, or deployment infrastructure. The in-memory limiter and audit trail are process-local. The browser page cannot execute this backend until the API is deployed and its URL, API token and CORS origin are configured.

## Tests

    python -m unittest ENGINEERING.AGENTS.test_team_runtime -v


Resource usage and user-supplied key handling are documented in `RESOURCE_BUDGET_AND_BYOK.md`.


## Website runtime connection and authentication (2026-12-30)

- The public website now authenticates its connection by calling `GET /v1/usage` with the Bearer token. A successful public `GET /health` response alone is not treated as proof that the token is valid.
- On successful authentication, the website marks the Runtime connected, displays the returned usage allowance, and labels specialist execution as using the server-side Gemini key.
- On authentication failure, the website clears the in-memory token and leaves Runtime disconnected. Users must enter the exact `BRAHMA_AGENT_API_KEY` configured in Render; never use `BRAHMA_AGENT_ADMIN_KEY` or `GOOGLE_API_KEY` as the browser Bearer token.
- Normal `POST /v1/agent-team/run` requests use the Bearer API key and do not require the Admin Key. The separate Admin Key is reserved for approval administration and authority controls such as emergency stop and resume.
- The website status text was corrected so a connected Runtime is not incorrectly shown as requiring a personal browser-side Gemini key. This is a UI/status correction; it does not change backend authorization or relax the emergency-stop control.
- After the website commit, reload GitHub Pages with a hard refresh (Ctrl+F5), reconnect using the existing API URL and exact API token, then test one specialist request. Browser-to-backend execution remains to be verified end-to-end after this change.


## Specialist execution diagnostics (2026-12-30)

- The website's remote specialist request now verifies that the Runtime is authenticated before dispatch and uses the explicitly selected specialist ID (or `auto` when automatic routing is selected).
- The request UI displays the selected agent while waiting, parses structured and non-JSON API errors, and applies a 120-second browser-side timeout with a clear message. A browser timeout does not guarantee that server-side model processing was cancelled; check backend logs before resubmitting.
- On a failed request, the website records a visible chat error rather than leaving the user with an apparently silent submission.
- This change does not bypass API authentication, alter admin authority, or remove emergency-stop controls. End-to-end execution with the live Gemini provider remains to be verified.

## Universal Cognitive Core — M1 plan validation hardening (2027-01-01)

The existing collaboration engine is the M1 cognitive-cycle foundation; this milestone hardens its planner contract rather than introducing a duplicate orchestrator.

- Planner output is limited to 12,000 characters before JSON parsing.
- The plan remains limited to 2-3 subtasks, 12 hard-coded specialist IDs, 120-character titles and 3,000 characters per task.
- Subtask titles must be unique after case-folding and whitespace normalization.
- Subtask task text must be distinct after case-folding and whitespace normalization.
- Combined subtask task text is capped at 6,000 characters.
- Specialist execution remains sequential and text-only; the independent reviewer still runs after all specialist outputs.
- These checks validate structure and boundedness, not factual correctness; live-model quality needs separate evaluation.

New regression tests cover duplicate titles, duplicate tasks, aggregate task-size limits and oversized planner output. Run:

    python -m unittest ENGINEERING.AGENTS.test_collaboration_engine -v


## M1 — Evidence provenance and verification metadata (2027-01-01)

- Every specialist step now exposes an evidence register entry with the specialist ID, source type (specialist_model_output), SHA-256 digest of the exact answer, and externally_verified=false.
- The response includes an explicit verification status: reviewed_not_independently_verified. This distinguishes a model reviewer pass from external factual verification.
- Reviewer instructions require separation of supported statements, agent assertions, assumptions and unknowns; identification of gaps, contradictions and unsupported claims; and explicit remaining uncertainty. The reviewer must not invent citations, measurements, sources or completed actions.
- Hashes provide output-integrity references only. They do not prove that a model statement is true, and no external source checking is implemented by this milestone.
- Regression tests assert provenance fields, hash shape and the non-verified status.


## M1 — Bounded adaptive revision loop (2027-01-01)

- Reviewer decisions use a strict JSON contract: accept or revise, rationale, and (for revise) one allowlisted specialist plus one focused task.
- The engine performs at most one targeted revision, then asks the reviewer to reassess once.
- If the second review still requests revision, the result is returned with review_status=revision_limit_reached; no further agent call is made.
- Revision tasks are limited to an allowlisted specialist and 3,000 characters. Malformed decisions, unknown IDs and invalid tasks fail closed.
- This is a bounded model-directed correction cycle, not proof of factual correctness. No tools, external side effects, new permissions or approval bypass are introduced.
- Regression tests cover accept, one revision, stop-after-one-revision, unknown specialist rejection and malformed reviewer output.

 
## M1 — Persistent episodic experience memory (2027-01-01)

The first memory slice reuses the existing tamper-evident SQLite AuditLedger rather than creating a duplicate database or memory subsystem.

- Each authenticated run computes an exact SHA-256 task digest and recalls up to five completed runs with the same digest.
- Recall returns metadata only: workflow, completion status, selected agent and subtask count. Prompt text and model answers are never returned.
- Completed-run audit events include the task digest and review status, enabling exact-match episodic recall.
- API response includes experience_memory with shared API-client scope and flags confirming raw prompts are not stored and semantic similarity is not used.
- The current API uses one shared web-agent-client identity. Memory is therefore shared across requests using that API credential, not isolated per human account. Per-user memory requires real user authentication and tenant scoping before semantic or content memory is enabled.
- This is prior execution metadata, not autonomous model learning or proof that an earlier approach was successful. User feedback, quality labels, relevance scoring and poisoning-resistant semantic retrieval remain future work.
- Regression tests cover exact-hash matching, metadata-only recall, non-matching hashes and invalid inputs.


## M1 — Explicit run-quality feedback (2027-01-01)

- Added authenticated POST /v1/experience/feedback for one bounded quality signal per completed run.
- Accepted ratings are helpful/unhelpful; categories are accuracy, relevance, completeness, safety or other. No free-text feedback is stored.
- Feedback is appended to the existing hash-chained audit ledger and can be recalled as metadata for an exact task-hash match.
- Feedback cannot alter a prior run, permissions, agent instructions or execution policy. It is an evaluation signal only; no automatic model training or policy adaptation occurs.
- A run must already have a run_completed event, and duplicate feedback for the same run is rejected.
- The API currently authenticates a shared web-agent-client credential, not individual people. Feedback therefore represents a credential-holder signal and is not personal-user-isolated.
- Tests cover completed-run requirement, duplicate prevention, bounded categories, and recall of quality metadata.


## M1 — Memory trust labels and poisoning-resistant recall (2027-01-01)

- Exact-task episodic recall attaches an explicit trust_state to each recalled experience.
- No feedback => unrated_unverified. Helpful feedback => positive_feedback_unverified. Unhelpful feedback => negative_feedback_unverified.
- Unhelpful accuracy or safety feedback is marked negative_feedback_review_required for human review.
- Every recalled item explicitly sets may_be_used_as_verified_knowledge=false. A single feedback signal never upgrades model output into verified knowledge.
- Recall remains exact SHA-256 matching, metadata-only and capped at 20 (API uses five). Results are ordered by most recent matching completed run.
- No automatic training, agent prompt injection, permission changes or self-modifying policy is introduced. This is a trust-labeling and review-flagging control, not a complete poisoning detector.
- Tests cover positive, negative safety and unrated memory trust states.


## M1 — Metadata relevance ranking and feedback conflict flags (2027-01-01)

- Exact-task experiences are ranked with a deterministic 0–100 metadata score: baseline 50, helpful feedback +10, unhelpful feedback -10, unhelpful accuracy/safety feedback an additional -15, and recency penalty of 2 points per older position capped at 10 positions.
- Mixed helpful and unhelpful feedback among exact-task runs marks every recalled experience conflicting_feedback_review_required. Conflicting feedback is not averaged into trusted knowledge.
- Each result includes the score, its explicit metadata-only basis, and a conflict flag. The verified-knowledge flag remains false for every item.
- This is exact-hash ranking, not semantic similarity, duplicate-answer detection, or factual contradiction detection. No raw answers are stored, so content-level contradiction detection is intentionally not claimed.
- Tests cover backward-compatible recall assertions, helpful-vs-unhelpful ranking, recency, and conflicting-feedback quarantine labels.


## M1 — Audited experience lifecycle governance (2027-01-01)

- Added explicit experience lifecycle states: active, quarantined and deactivated.
- Authenticated-admin endpoints: POST /v1/experience/governance and GET /v1/experience/governance/{run_id}. Both verify the hash chain before acting.
- Only completed runs can be governed. Every state change appends an immutable memory_governance_changed event containing previous state, new state, reason and authenticated-admin actor label.
- Quarantined experiences can be released to active only through another explicit admin decision with a reason. Deactivated is terminal; it cannot be reactivated through this API.
- Default state is active for legacy completed experiences. No content is promoted to verified knowledge; all recalled records continue to carry may_be_used_as_verified_knowledge=false.
- This governs metadata-only episodic records. It does not delete raw prompts or model outputs because those are not stored by this ledger, and it is not a verified knowledge registry.
- Tests cover quarantine/release, terminal deactivation, invalid state/unknown run and hash-chain integrity.


## M1 — Memory quarantine enforcement and verified knowledge registry (2027-01-01)

- Normal exact-task episodic recall excludes quarantined and deactivated experiences; only active records can be returned to the agent execution path.
- Added admin-only POST /v1/knowledge/verified and GET /v1/knowledge/verified endpoints. Both verify audit-chain integrity before operating.
- Knowledge entries require a title, statement, source reference, evidence summary, and future ISO review date. Approval is an explicit authenticated-admin action.
- The append-only audit event stores the approved statement, source/evidence metadata, approver label, review date and SHA-256 content digest.
- Registry listing is admin-only. The agent runtime does not yet consume this registry; approved entries are not silently injected into prompts or memory recall.
- This initial registry is append-only. Versioned correction, expiry enforcement and review workflow are future work; review_due is metadata and does not automatically expire entries.
- Tests cover exclusion of quarantined/deactivated episodic records, explicit approval, listing and invalid review dates.


## M1 — Verified knowledge lifecycle and versioning (2027-01-01)

- Knowledge corrections append a new knowledge_entry_updated event with incremented version; prior approved versions remain in the hash-chained audit ledger.
- Admin-only PUT /v1/knowledge/verified performs a versioned correction. POST /v1/knowledge/verified/status supports suspended and revoked states.
- The registry resolves the latest state per entry. Suspended and revoked entries are never marked verified; revoked is terminal.
- Approved entries whose review_due date has passed are returned as stale with verified_knowledge=false. Staleness is computed at read time; no destructive expiry job is used.
- Only current status approved is marked verified_knowledge=true. Registry access remains admin-only; the agent runtime still does not automatically retrieve or inject registry content.
- Tests cover append-only version history and suspension/revocation. Automated wall-clock expiry behavior is documented and should be exercised in a future deterministic clock-injected test.

- Deterministic review-date tests inject a reference date, avoiding wall-clock flakiness and avoiding direct database mutation in tests.
