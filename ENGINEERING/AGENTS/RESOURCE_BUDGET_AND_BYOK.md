# Agent Resource & Cost Management

## Scope and terminology

The current quota is a **request-unit budget**, not an exact Gemini token meter, currency billing meter or user identity system. It is a conservative free-service guardrail.

- Default free allowance: 5 units per UTC day (`BRAHMA_AGENT_FREE_DAILY_UNITS`).
- Single-specialist workflow: 1 unit.
- Multi-agent workflow: 3 units.
- Units are reserved atomically before provider execution. Failed attempts are not refunded, preventing retry loops from bypassing the allowance.
- Usage is isolated by the authenticated principal identifier. In the current bootstrap API all browser clients authenticate as the same `web-agent-client` principal, so the free allowance is **shared by all clients using that API credential**. It is not yet a per-person account quota. Do not claim otherwise.
- A BYOK request uses the caller-supplied Google AI Studio key for that request and does not consume the server free allowance. Provider billing, model quotas and key validity remain controlled by Google.

## API

- `GET /v1/usage` — authenticated free usage balance and UTC reset time.
- `POST /v1/agent-team/run` — reserves units before execution; optional `X-Google-API-Key` header selects a caller-supplied key for this request.
- Insufficient free units return HTTP 429 with `code=FREE_BUDGET_EXHAUSTED`, remaining/required units, reset time and BYOK availability.

The user key is not persisted or written to audit events. The browser holds it in page memory and clears the input after submission. Only use the BYOK path over HTTPS. The server constructs a request-scoped Gemini client; it does not replace the shared server client.

## Security and privacy

- Never place Google provider keys in public HTML, source control, browser local/session storage, logs or audit metadata.
- Configure server-side `GOOGLE_API_KEY` only in protected deployment secrets.
- Configure `BRAHMA_AGENT_FREE_DAILY_UNITS` to tune the deployment's shared free request allowance.
- The current API key bootstrap maps all browser users to one principal. A production public service needs real user authentication, per-account quotas, abuse protection, account recovery and privacy policy before claiming individual free plans.
- Request units are intentionally not described as tokens or money. Accurate provider cost reporting requires provider usage metadata, model-specific prices and a billing reconciliation design.

## Dashboard

The Agent Team section in `index.html` displays live free usage after backend connection, refreshes it at connection, and shows units consumed on successful requests. When the server returns the free-budget-exhausted code, the page opens the BYOK key panel. The personal key is sent to the backend only as `X-Google-API-Key` over HTTPS, then used only for that request. It is not saved in browser storage.

The website's existing three-request knowledge preview is a separate static-site feature. It is not the backend Gemini free allowance. The backend quota applies only to requests sent to the connected API.

## Tests

Run:

    python -m unittest \
      ENGINEERING.AGENTS.test_resource_budget \
      ENGINEERING.AGENTS.test_approval_engine \
      ENGINEERING.AGENTS.test_authority_audit \
      ENGINEERING.AGENTS.test_collaboration_engine \
      ENGINEERING.AGENTS.test_team_runtime -v

The CI workflow compiles agent modules and runs the safety suite.

## Deployment configuration

- Set `BRAHMA_AGENT_API_KEY` and `BRAHMA_AGENT_ADMIN_KEY` as different random secrets, each at least 32 characters.
- Set `GOOGLE_API_KEY` in server secrets if the service offers its shared free allowance.
- Optionally set `BRAHMA_AGENT_FREE_DAILY_UNITS=5`.
- Keep `BRAHMA_AGENT_AUDIT_DB` on persistent protected storage.
- Configure exact HTTPS website origins in `BRAHMA_AGENT_ALLOWED_ORIGINS`.
- Ensure CORS permits `X-Google-API-Key` only because the BYOK feature is enabled; the API must never log that header.
