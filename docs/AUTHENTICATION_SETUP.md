# Project BRAHMA — Authentication Setup

The Runtime uses a local SQLite identity store and standard-library cryptography.
No default user or password is created automatically.

## 1. Configure secrets

Generate independent random keys (at least 32 bytes each) and store them in your
deployment secret manager or protected environment variables:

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
    permissions=["security.permission_change"],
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

Access tokens expire in 15 minutes by default and can be immediately revoked by JWT ID. Refresh tokens are opaque, stored only as SHA-256 hashes, and rotated on every refresh. Treat both tokens
as secrets. Keep refresh tokens server-side or in a platform-protected secure
storage mechanism; do not put them in URLs or browser localStorage.

## 5. Current limitations

This branch supplies local password authentication, access-token verification,
refresh rotation, account disablement, SQLite audit persistence and signed
single-use approval references. It is not a complete public web authentication
server. An API/Streamlit login adapter, CSRF protections, login throttling,
password reset/MFA, OAuth/OIDC, managed key vault and operator approval UI are
not included. SQLite audit is durable but not tamper-evident. Access JWTs can
remain usable until their short expiry unless the account is disabled; immediate
per-token access-token denylisting is a follow-up requirement.

Before production: restrict database filesystem permissions, use encrypted
backups and TLS, deploy secret management and key rotation, add rate limiting
and MFA, integrate enforcement at every protected execution boundary, and run
independent security testing.
