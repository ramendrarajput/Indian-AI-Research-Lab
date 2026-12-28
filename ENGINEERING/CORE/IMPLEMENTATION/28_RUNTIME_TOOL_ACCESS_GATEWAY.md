# Runtime Tool Access Gateway

## Contract

`tool_access_gateway.py` provides a minimal Runtime-owned dispatch boundary. Trusted bootstrap code constructs immutable `ToolBinding` entries; Agent callers can select only a registered `tool_id` and provide bounded payload data. They cannot supply or replace a handler.

Immediately before dispatch, `ToolAccessGateway.invoke()` calls the injected `AgentCapabilityService.verify_for_use()` with the authenticated Agent ID and the binding's exact action/resource. That service rechecks token signature/scope, live Runtime session, and current Kernel SAEL policy. Unknown tools and failed authorization are denied before handler invocation.

## Security properties

- Tool registry is copied into an immutable mapping at construction.
- Tool ID, action, resource, Agent ID, and capability token are validated.
- The handler is selected only from trusted Runtime composition; it is never accepted as an invocation argument.
- Capability verification occurs immediately before side-effect dispatch.
- Payload is passed as a read-only top-level mapping.
- Unknown tools and verification errors fail closed.

## Scope and limitations

This first increment is a synchronous in-process gateway contract. It does not provide OS process isolation, hard timeouts, deep immutability of nested payload objects, automatic payload size limits, durable per-call audit, or automatic wiring into every existing Agent method. Agent implementations must not receive raw backend handles or call side-effecting libraries directly. Production integration must route all external effects through this gateway and add deployment-specific audit, payload schemas/limits, tracing, and supervised worker isolation.

Focused tests: `test_tool_access_gateway.py`. The tests use a fake capability service to verify dispatch ordering and denial behavior; they do not replace the real capability-service and SAEL integration suite.

## Protected Runtime integration increment

The protected Runtime can now bind the gateway after AgentCapabilityService has been initialized:

- RuntimeContext.bind_tool_access_gateway(bindings=...) requires the live capability service, healthy Kernel SecurityManager, and signed Session Registry.
- Trusted bootstrap supplies tool bindings; Agent-controlled code cannot register handlers through this API.
- RuntimeContext.bind_agent_tool_access(agent_id=...) creates an Agent-scoped facade.
- In protected BootManager.execute_agent(), the facade is attached to orchestration context as context.tool_access only when a gateway was configured at trusted boot.
- The facade derives tool action/resource from the trusted registry, issues a short-lived capability for that exact scope, and the gateway verifies it again immediately before dispatch.

This keeps generic agent.execute authorization distinct from per-tool authorization. An Agent can call context.tool_access.invoke(tool_id=..., payload=...) when the protected Runtime has configured the gateway. Compatibility Runtime does not bind this facade.

The focused tests verify Agent identity binding, exact action/resource capability issuance, unknown-tool rejection before issuance, and rejection of non-canonical Agent IDs. They use a fake capability service; production cryptographic behavior remains covered by existing capability-service tests.

**Limitations:** this is still an in-process facade. It does not sandbox arbitrary Agent Python code, prevent direct use of libraries or leaked backend handles, enforce deep payload immutability/size limits, or provide a durable per-tool audit record. Production composition must avoid giving Agents raw side-effect handles and must add supervised process isolation for untrusted code.

 
## Payload integrity hardening

Tool invocation payloads are now copied and recursively frozen before a trusted handler receives them. Accepted values are JSON-like scalars, finite numbers, string-keyed mappings, lists, and tuples. Nesting beyond 32 levels, non-string object keys, non-finite numbers, and arbitrary Python objects are rejected before dispatch. This prevents a handler from mutating caller-owned nested structures through the gateway contract.

This is an in-process integrity measure, not a security sandbox. Python object-capability boundaries still depend on not exposing the gateway, capability service, or privileged backend handles to untrusted Agent code. Do not treat name-mangled attributes or frozen wrappers as process isolation.


## Sealed Runtime execution gateway bootstrap

`RuntimeExecutionGateway` is distinct from the per-tool `ToolAccessGateway`. It dispatches only pre-registered operation IDs through `SecureAgentExecutor`, which applies the Emergency Stop, Kernel SAEL, budget, and durable replay gates.

Protected BootManager now accepts a deployment-constructed `runtime_execution_gateway` and binds it to RuntimeContext only after StartupSequence has made the exact Kernel SecurityManager healthy. Binding is denied unless the operation registry is sealed and the gateway confirms it uses that exact SecurityManager. The gateway and its handlers are never constructed from Agent-controlled input.

This increment establishes typed Runtime ownership and fail-closed bootstrap binding. It does not yet route every Agent operation through the gateway; that remains a separate integration milestone. The gateway's own constructor already verifies that its SecureAgentExecutor is bound to the exact EmergencyStopController and budget ledger.


### Full dependency identity requirement

Gateway binding now requires the sealed gateway to verify exact object identity for all three enforcement dependencies: the Runtime Kernel `SecurityManager`, the injected `EmergencyStopController`, and the injected `Agent Budget Ledger`. BootManager rejects gateway configuration unless the controller itself confirms it is bound to the exact supplied ledger. RuntimeContext repeats the full identity check before publishing any of these references. This prevents a sealed gateway backed by a different stop controller or budget ledger from being accepted as part of this Runtime.


### RuntimeBuilder dependency wiring

`RuntimeBuilder` now receives the deployment-constructed sealed operation gateway, its EmergencyStopController, and its Agent Budget Ledger as one dependency group. It rejects partial or mismatched configuration before constructing the Runtime. BootManager passes that same group into RuntimeBuilder; after StartupSequence initializes the Kernel SecurityManager, RuntimeContext performs the final exact-identity check and publishes the protected binding. This keeps operation registration outside Agent control and prevents silently constructing a Runtime with incomplete gateway dependencies.


### Protected Agent execution dispatch

`BootManager.execute_agent()` now denies protected execution unless the Runtime's sealed `RuntimeExecutionGateway` is bound to both RuntimeContext and its Orchestrator. In the gateway-enabled Orchestrator path, the Agent supplies only a structured plan containing an `operation_id` and JSON `arguments`; it never supplies a callable. The trusted gateway resolves the operation ID to its bootstrap-registered handler and forwards it to `SecureAgentExecutor`. The Runtime Principal and orchestration context are supplied by trusted bootstrap. Malformed plans fail closed. The legacy direct `agent.execute()` path remains available only to standalone/non-Runtime Orchestrator use; protected BootManager execution cannot reach it without the gateway.


### Runtime execution gateway enforcement regression tests

The real Runtime execution gateway suite verifies that a registered handler is never invoked when its budget grant is exhausted or when the Emergency Stop Controller has cancelled the orchestration. These tests exercise the gateway with the real SecureAgentExecutor, SQLite budget ledger, and Emergency Stop Controller rather than mocked enforcement dependencies.


### Delegation expiry and audit verification

The durable delegation registry now checks the validity window of every grant in a resolved lineage using the UTC Unix clock. An expired child or expired ancestor invalidates descendant resolution even if the descendant's own expiry has not elapsed. The registry also exposes a read-only verified audit-head digest so trusted Runtime monitoring can checkpoint the append-only hash chain without direct database access. Deterministic tests cover expired child grants, expired ancestors, and audit-head changes after revocation.


### Delegation lineage expiry query correction

The recursive lineage query now returns each ancestor's serialized grant record as well as its status. This is required for `resolve_active()` to validate every ancestor's `issued_at` and `expires_at`; without the serialized field the expiry check would fail at runtime. Recovery regression coverage now asserts the fail-closed restore boundary when durable lineage validation fails.


### Recovery authorization denial test expectation

The restore path distinguishes an explicit fresh-authorization denial from a durable restore/recovery failure. The regression test now asserts the authorization-denial message for the former; it continues to verify that no Runtime context is created and the orchestration remains stopped.


### Full-lineage validation before Runtime orchestration binding

`bind_orchestration()` now validates the complete delegation chain in the same SQLite transaction used to establish the immutable orchestration identity binding. Every ancestor must exist, remain active, and be within its issued/expiry validity window. This closes a gap where a child grant could otherwise be newly bound after an ancestor was revoked or expired. Regression tests cover revoked-root and expired-root binding denial.


### Child delegation requires a live complete ancestor lineage

`register_child()` now resolves the full persisted parent-to-root chain inside its write transaction. Every ancestor must exist, be active, and be within its `issued_at`/`expires_at` window before a child grant can be persisted. This prevents an active-looking intermediate parent from delegating after an older ancestor has expired or been revoked. A deterministic expired-root delegation test covers this case. Existing `EmergencyStopController.assert_running()` already revalidates each bound grant through the registry on execution checkpoints, so a revoked ancestor denies a registered descendant at its next checkpoint; this is cooperative cancellation, not forcible termination of arbitrary external work.


### Recovery rollback covers unregistered factory contexts

Recovery now tracks every context returned by the trusted context factory, including a context whose orchestration identity is invalid or whose registration fails before it is added to the controller. On any restore failure, all factory-created contexts receive cooperative cancellation, then every partial in-memory registration and parent/child link is rolled back. A regression test supplies a factory returning the wrong persisted identity and verifies the context is cancelled and no context remains registered.
