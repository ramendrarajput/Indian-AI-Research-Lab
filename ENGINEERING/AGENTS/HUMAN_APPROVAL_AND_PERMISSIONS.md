# Human Approval & Permission Delegation

This milestone introduces scoped human approvals and least-privilege permission profiles.

## Permission model

Every specialist profile grants reasoning, drafting, analysis and proposing an action only. No specialist receives shell, filesystem-write, Git commit, deployment, browser-control, email-send, financial-transaction, device-control or arbitrary external API permissions.

The API exposes `GET /v1/permissions` to authenticated website clients.

## Human approval API

- `POST /v1/approvals` — authenticated client creates a proposed-action approval request.
- `GET /v1/approvals?status=pending` — admin lists approval requests.
- `POST /v1/approvals/{approval_id}/decision` — admin approves, rejects or revokes an unused approval.

All admin routes require the separate `X-Admin-Key` header backed by `BRAHMA_AGENT_ADMIN_KEY` (minimum 32 characters). The admin secret must never be placed in public HTML, JavaScript, browser storage or a public repository.

Action types are allowlisted and risk-classified server-side: filesystem write, code commit, deployment, external API, email send, financial transaction, device control and other. Approval expiry is 5 minutes to 24 hours. Approvals are scoped to exact specialist, action type and action-summary SHA-256 digest. An approved grant can be consumed once by a future trusted action adapter; revoked, rejected, expired, mismatched or already consumed grants fail closed.

## Important current boundary

**An approval is not an execution capability today.** The current specialist API remains text-only and has no side-effect tools. The `consume()` method is a gate for a future separately reviewed action adapter; no current API endpoint calls it or executes the proposed action. A human approval cannot grant a specialist tools it does not possess.

## Browser dashboard

The Agent Team section in `index.html` provides a request form and admin review panel. The normal API bearer token creates requests; the separate admin key lists and decides them. Secrets remain in page memory only and are cleared when the page is reloaded. The website must be served over HTTPS and the API CORS allowlist must include the exact website origin. The dashboard also exposes live permission-profile inspection, authority status, emergency-stop and resume controls. These controls call the authenticated admin endpoints and require a connected backend; they are not local demo toggles.

## Test and CI

Run from repository root:

    python -m unittest \
      ENGINEERING.AGENTS.test_approval_engine \
      ENGINEERING.AGENTS.test_authority_audit \
      ENGINEERING.AGENTS.test_collaboration_engine \
      ENGINEERING.AGENTS.test_team_runtime -v

GitHub Actions workflow `.github/workflows/agent-team-tests.yml` compiles the agent modules and runs these suites on agent-team changes.

## Production deployment checklist

- Set separate random 32+ character `BRAHMA_AGENT_API_KEY` and `BRAHMA_AGENT_ADMIN_KEY`.
- Configure `GOOGLE_API_KEY` only on the backend.
- Set exact HTTPS origins in `BRAHMA_AGENT_ALLOWED_ORIGINS`.
- Set `BRAHMA_AGENT_AUDIT_DB` to persistent storage with restrictive OS permissions and backups.
- Keep admin controls behind a trusted admin network or stronger identity provider; the shared admin key is a bootstrap mechanism, not a full multi-user identity system.
- Do not add a real side-effect adapter until it has separate least-privilege credentials, idempotency, rollback, human approval consumption, durable audit, rate/budget limits and security review.
