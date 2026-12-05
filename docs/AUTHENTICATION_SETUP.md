# Project BRAHMA — Authentication Setup

The Runtime uses a local SQLite identity store and standard-library cryptography.
No default user or password is created automatically.

## 1. Configure secrets

Generate independent random keys (at least 32 random bytes each) and store them in your
deployment secret manager or protected environment variables. Example generation command:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Run it separately for each key; never reuse one key for authentication, approvals and audit.

- `BRAHMA_AUTH_SIGNING_KEY`: signs access JWTs.
- `BRAHMA_APPROVAL_SIGNING_KEY`: signs short-lived, one-time approval references.

Never commit these values, print them, or send them to an LLM. Do not reuse
provider API keys as BRAHMA signing keys.

Optional database path variables:

- `BRAHMA_AUTH_DB` (default `data/identity.sqlite3`)
- `BRAHMA_SECURITY_AUDIT_DB` (default `data/security_audit.sqlite3`)
- `BRAHMA_APPROVAL_DB` (default `data/security_approvals.sqlite3`)
- `BRAHMA_AUTH_POLICY_FILE` (optional JSON array of explicit allow rules; no grants exist by default)

## 2. Create the first account from a trusted operator-only bootstrap

There is deliberately no public self-registration endpoint and no default admin.
Use a protected one-time administration script or Python console on the host:

```python
import os
from ENGINEERING.CORE.IMPLEMENTATION.identity_auth import IdentityAuthService

auth = IdentityAuthService(
    os.getenv("BRAHMA_AUTH_DB", "data/identity.sqlite3"),
    signing_key=os.environ["BRAHMA_AUTH_SIGNING_KEY"],
)
auth.create_user(
    "operator",
    "replace-with-a-unique-password-of-at-least-12-characters",
    permissions=["app.access", "security.permission_change"],
)
```

Grant only the permissions required. Do not expose this bootstrap operation
through an agent, chat prompt, browser client, or public API.

## 3. Configure explicit authorization rules

Create a protected policy file outside source control, for example:

```json
[
  {
    "principal_id": "user:REPLACE_WITH_REAL_USER_ID",
    "action": "memory.read",
    "resource": "memory:public"
  }
]
```

Set `BRAHMA_AUTH_POLICY_FILE` to this file. Rules are exact-match unless a trusted bootstrap policy deliberately uses a wildcard. Do not grant wildcard permissions to agents or ordinary users.

## 4. Authenticate and authorize

```python
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuthorizationRequest

pair = auth.authenticate("operator", supplied_password)
principal = auth.principal_from_access_token(pair.access_token)

# SecurityManager must have the same auth.verify_access_token callback.
decision = runtime.security_manager.require(
    AuthorizationRequest(
        principal=principal,
        action="memory.read",
        resource="memory:public",
    )
)
```

Access tokens expire in 15 minutes by default and validate issuer, audience, type, signature and time claims; they can be immediately revoked by JWT ID. Refresh tokens are opaque, stored only as SHA-256 hashes, and rotated on every refresh. Treat both tokens
as secrets. Keep refresh tokens server-side or in a platform-protected secure
storage mechanism; do not put them in URLs or browser localStorage.

## 5. Current limitations

The local authentication provider, Streamlit login gate, token rotation/revocation,
per-username throttling, SQLite audit and signed approval verification are
implemented in this branch. This is not a production identity platform.
OAuth/OIDC, MFA, password reset, IP/device rate limiting, managed secret vault,
signing-key rotation, remote tamper-evident audit, authenticated human approval
UI, and full wrapping of every legacy execution path still require deployment
integration. SQLite audit is durable local storage, not tamper-proof.

Before production: restrict database filesystem permissions, use encrypted
backups and TLS, deploy secret management and key rotation, add gateway rate
limiting and MFA, integrate enforcement at every protected execution boundary,
and run independent security testing.

## Execution-boundary enforcement adapters

Authentication alone does not protect a side effect. Before exposing an existing
tool, memory engine or event publisher to an agent, wrap it with the guards in
`ENGINEERING.CORE.IMPLEMENTATION.security_boundary`:

```python
from ENGINEERING.CORE.IMPLEMENTATION.security_boundary import (
    ExecutionGuard, SecuredTool, SecuredMemory, SecuredEventPublisher
)

guard = ExecutionGuard(runtime.security_manager)
calculator = SecuredTool(
    existing_calculator, guard,
    action="tool.run", resource="tool:calculator",
)
private_memory = SecuredMemory(
    existing_memory, guard, namespace="private",
)
events = SecuredEventPublisher(
    existing_event_publisher, guard, namespace="agent",
)

# A verified principal must come from the configured identity provider.
principal = runtime.identity_auth.principal_from_access_token(access_token)
result = calculator.execute(2, 3, principal=principal)
notes = private_memory.recall("project notes", principal=principal)
```

The adapter performs authorization immediately before delegating to the wrapped
component. Do not pass the raw underlying tool/memory/publisher to an untrusted
agent if you expect the wrapper to enforce access. Use a distinct resource
namespace per tenant or security domain. Add explicit permission and policy
entries for each action/resource pair.

## Approval issuance boundary

The runtime verifier is `SignedApprovalProvider`. The separate
`TrustedApprovalIssuer` is an operator-side primitive and must remain inside
a trusted administrative process. Do not inject it into agent context, tool
registries, prompts, plugins or public endpoints. A human approval interface,
operator authentication, dual control and approval notifications still need
to be supplied by the deployment.

## Password and token lifecycle

Login throttling is applied per normalized username in the local SQLite store.
Deployments must additionally rate-limit by IP/device at the reverse proxy or
API gateway, because username-only throttling cannot stop distributed attacks.
JWTs validate issuer, audience, type, signature, not-before, issue and expiry
times. Permission and password changes invalidate existing access tokens using the credential-version claim and revoke refresh sessions. Expired token rows
can be cleaned with `prune_expired_tokens()`.


## Streamlit application login

The main `app.py` entry point now calls
`ENGINEERING.UI.authentication.require_authenticated_user()` before rendering
application pages. It stores access and refresh tokens in server-side
`st.session_state`, rotates refresh tokens, revokes both tokens on sign-out,
and requires the explicit `app.access` permission. There is no public
self-registration or default account. Create users from a trusted host-side
administrator process and grant `app.access` only to approved users.
