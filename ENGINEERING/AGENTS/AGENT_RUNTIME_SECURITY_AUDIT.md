# BRAHMA Agent Runtime & Orchestration Security Audit

**Branch:** `agentic-ai/execution-authorization-gate`  
**Audit scope:** Runtime public facade, protected BootManager, Agent capability service, Orchestrator, orchestration context/pipeline, and Master Agent Architecture.  
**Status:** Source-level audit; findings require regression tests and follow-up implementation. Not a penetration test or production certification.

## Executive summary

BRAHMA already has meaningful protected-runtime building blocks: trusted bootstrap inputs, signed Runtime session validation, a Runtime-bound capability service, explicit SAEL authorization, and fail-closed execution when no authorizer is configured. The protected BootManager path issues an Agent-scoped capability and passes it to the Orchestrator; the Orchestrator verifies capability, session, and policy before entering the EXECUTION stage.

The audit found enforcement gaps that should be closed before describing Agent execution as comprehensively capability-secured.

## Findings

### AR-01 — Authorization is stage-scoped, not side-effect-scoped

**Evidence:** Orchestrator.execute_pipeline() calls agent.reason(), agent.plan(), agent.reflect(), and agent.learn() directly. Explicit capability and SAEL checks occur in _authorize_execution() only at the EXECUTION stage.

**Risk:** The architecture assumes reasoning/planning/reflection/learning are cognition-only. Python Agent implementations can perform network, filesystem, database, or tool side effects from any of these methods. The Orchestrator does not technically prevent those side effects.

**Required action:** Separate pure cognition from effects. Route every tool, network, filesystem, memory mutation, and inter-agent dispatch through Runtime-owned capability-checked gateways. Add hostile-Agent tests whose non-execution methods attempt side effects; deny calls without the appropriate capability.

### AR-02 — One broad capability covers the entire Agent execute call

**Evidence:** BootManager.execute_agent() issues one token with action agent.execute and the configured Runtime execution resource. AgentCapabilityService revalidates token scope, live Runtime session, and current SAEL policy. The Orchestrator checks it before execution and installs a cooperative cancellation checkpoint.

**Risk:** This authorizes entry into agent.execute() as a whole. It does not prove that individual tools/actions invoked inside that method are each checked against their own action/resource scopes. A broad executor can become a confused-deputy boundary if it exposes powerful tools directly.

**Required action:** Complete a Runtime-owned Tool/Action Gateway. Each invocation must declare canonical tool ID, action, resource, requesting Agent ID, task/correlation ID, and bounded input digest. Verify live capability and SAEL policy immediately before dispatch. Add cross-Agent, cross-tool, cross-resource, revoked-session, and policy-change tests.

### AR-03 — Cooperative cancellation is not a sandbox

**Evidence:** authorization_checkpoint is attached to OrchestrationContext; the Orchestrator calls raise_if_cancelled() immediately before and after agent.execute(). Long-running Agent code must voluntarily call the checkpoint to observe revocation during execution.

**Risk:** Arbitrary Agent code can ignore the cooperative checkpoint, block indefinitely, or perform side effects after revocation. This is not process isolation, preemption, or a hard execution deadline.

**Required action:** Run untrusted or third-party Agent/tool implementations in a separately supervised process/container with OS-level identity, resource limits, bounded IPC, kill/timeout handling, and revocation-aware dispatch. Treat in-process cooperative checks as defense-in-depth only.

### AR-04 — Shared orchestration context needs an explicit data contract

**Evidence:** OrchestrationContext carries observation, objective, reasoning, planning, execution, reflection, learning, memory, knowledge, environment, constraints, metadata, and knowledge_gateway. fork_for_task() deep-copies most mutable state but intentionally shares cancellation_token, cancellation_check, and knowledge_gateway.

**Risk:** Task forks do not express per-Agent field visibility or write ownership. Sharing the gateway is acceptable only if every gateway operation independently authenticates the calling Agent/task and applies policy. A shared facade reference must not imply shared authority.

**Required action:** Define immutable task envelopes and per-Agent context projections. Bind gateway calls to authenticated Agent/task identity, not mutable context claims. Add tests for cross-Agent context leakage and unauthorized memory/knowledge access.

### AR-05 — Compatibility Runtime is a distinct trust mode

**Evidence:** Runtime has a protected path when constructed with protected_boot_manager; its compatibility path boots RuntimeKernel directly and follows a different execution route. Orchestrator defaults to no authorizer and denies execution unless explicitly configured.

**Risk:** The two modes have materially different bootstrap guarantees. Callers must not mistake a compatibility Runtime for a protected Runtime.

**Required action:** Add tests proving compatibility mode cannot perform protected side effects, and expose an explicit Runtime security mode/health report. Production deployments requiring privileged actions must reject compatibility mode at the service boundary.

## Positive controls observed

- Protected BootManager requires the complete trusted bootstrap set rather than silently constructing partial security state.
- Runtime-bound capability issuance checks live session state and current Kernel SAEL policy.
- Capability use rechecks signature/scope, live session, and current policy.
- Orchestrator denies execution if no authorizer exists or if the decision is not explicitly allowed.
- Protected Runtime verifies the exact registered Agent instance before delegation to BootManager.
- Task forks fail closed if mutable state cannot be safely deep-copied.

## Recommended implementation sequence

1. Tool/Action Gateway contract: make every external side effect pass through a narrow Runtime-owned gateway.
2. Agent identity propagation: bind authenticated Agent ID, task ID, orchestration ID, Principal ID, Runtime session, and correlation ID in a trusted immutable invocation context.
3. Per-tool capability enforcement: verify exact action/resource immediately before dispatch; never pass raw credentials or unrestricted backend handles to Agents.
4. Adversarial regression suite: hostile reasoning/planning/reflection/learning methods; cross-Agent and cross-resource attempts; revoked session during execution; policy change; gateway denial; replay.
5. Process isolation: define IPC protocol and supervised worker boundary for untrusted Agents and plugins.
6. Multi-Agent delegation: only after the gateway exists, implement task assignment, bounded delegation, result validation, cancellation propagation, and shared-memory mediation.

## Universal Intelligence design constraint

BRAHMA should scale intelligence through specialization and collaboration, not by giving every Agent ambient authority. The universal execution contract should be:

`Objective → Plan → Task Envelope → Scoped Capability → Tool Gateway → Verified Result → Reflection → Governed Learning`

Agents may propose plans and collaborate. Only Runtime-owned gateways may perform side effects. Memory and Knowledge remain Runtime-owned services exposed through policy-enforcing facades. Learning must store reviewed evidence, not silently promote arbitrary Agent output into trusted knowledge.

---

**Project BRAHMA — Indian AI Research Lab**  
*Architecture becomes software here.*