# BRAHMA Runtime Execution Identity Propagation — Dispatch Trace

**Branch:** `agentic-ai/execution-authorization-gate`  
**Date:** 2026-12-31  
**Scope:** Source trace from Orchestrator authorization to RuntimeExecutionGateway dispatch.  
**Status:** Verified source-level finding; no implementation or security guarantee is claimed by this note.

## Finding AR-10 — Orchestrator drops verified Agent/task identity at gateway dispatch

### Trace

1. `Orchestrator.execute_pipeline()` receives the Agent object plus `capability_token`, `task_id`, and `delegation_token`.
2. Before entering the execution stage, `_authorize_execution()` obtains the Agent UID from `agent.identity.uid`, calls `agent_capability_service.assert_registered_agent(agent)`, and verifies the capability against the Agent, action, resource, and task. When delegation is enabled, it also supplies the signed delegation token to capability verification.
3. The Orchestrator installs a cooperative authorization checkpoint that rechecks stop state, registered Agent identity, capability/delegation validity, session activity, and SAEL authorization.
4. At the actual gateway call, however, `Orchestrator.execute_pipeline()` invokes `gateway.execute()` with only `operation_id`, `execution_id`, `context`, `principal`, and `arguments`. It does not forward the verified Agent object/UID, task ID, or delegation token.
5. `RuntimeExecutionGateway.execute()` canonicalizes operation arguments and forwards the registered handler to `SecureAgentExecutor.execute()`. Its request fingerprint currently contains operation ID and arguments only.

### Impact

The Orchestrator has verified Agent/task authority at its own gate, but the Runtime operation gateway and durable executor do not receive a cryptographically or registry-verifiable representation of that identity. The context contains orchestration/task fields, but those are mutable application context and are not a substitute for a Runtime-issued, independently validated invocation envelope.

This is a concrete identity-propagation break between the authorization gate and the side-effect dispatch boundary. It also explains why simply adding Agent/task columns to the journal would be unsafe: values copied from caller-controlled context could create misleading attribution.

### Required implementation boundary

- Introduce a Runtime-owned issuer/verifier for an immutable invocation envelope. The issuer must only mint it after checking the exact registered Agent object, active signed delegation lineage, task scope, authenticated Principal, and active Runtime session.
- The Orchestrator must pass that opaque envelope to the gateway after its authorization gate. A caller-created dataclass or dictionary must not be accepted as proof.
- The gateway must verify the envelope against live Runtime registries and policy immediately before dispatch; it must not trust copied IDs or a prior check alone.
- Bind operation ID, canonical arguments digest, Agent ID, task ID, orchestration ID, Principal ID, Runtime session ID, and delegation grant ID/digest into the durable execution request fingerprint.
- Persist the verified attribution in the execution journal using a backward-compatible migration. Legacy rows without attribution must remain explicitly unattributed.
- Add tests proving valid protected dispatch, arbitrary envelope rejection, exact-object Agent substitution rejection, task/grant/session substitution rejection, cross-context replay denial, and revocation between envelope issuance and dispatch with zero handler calls.

### Compatibility and safety

Existing direct gateway tests construct a gateway without a Runtime Agent Registry or delegation service. They are useful for operation-registry and executor unit coverage, but they do not prove protected Agent-bound dispatch. Keep these tests clearly scoped as lower-level executor tests or migrate protected integration tests to a trusted Runtime fixture. Do not silently treat legacy context fields as authenticated identity.

### Source evidence reviewed

- `ENGINEERING/AGENTS/ORCHESTRATION/orchestrator.py` — `_authorize_execution()` and the EXECUTION-stage gateway call.
- `ENGINEERING/AGENTS/ORCHESTRATION/runtime_execution_gateway.py` — gateway invocation contract and request fingerprint.
- `ENGINEERING/AGENTS/ORCHESTRATION/orchestration_context.py` — mutable task/orchestration context and task-fork behavior.
- `ENGINEERING/CORE/IMPLEMENTATION/boot_manager.py` — trusted Agent registration, task resolution, capability issuance, and Orchestrator setup.
- `ENGINEERING/CORE/IMPLEMENTATION/agent_capability_service.py` — exact registered Agent checks and active delegation verification.

**Next engineering gate:** design and test the Runtime-owned envelope issuer/verifier before changing the gateway API or journal schema. Do not claim protected multi-Agent side-effect attribution until the end-to-end tests pass.
