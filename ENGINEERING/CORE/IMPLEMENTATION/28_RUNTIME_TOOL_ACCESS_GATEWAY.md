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