# PROJECT BRAHMA — RUNTIME SESSION

> *"The Runtime lives continuously. A Session represents one bounded interaction within that Runtime."*

**Project BRAHMA**
**Core Runtime Session**

---

# Purpose

This document defines the architectural concept of the **Runtime Session** in Project BRAHMA.

A Runtime Session represents an isolated, managed interaction between one execution source and the Runtime.

It establishes:

* execution isolation,
* user interaction boundaries,
* conversational continuity,
* workflow continuity,
* security boundaries,
* resource ownership,
* session lifecycle.

The Session is the Runtime's unit of interaction.

---

# Relationship with Previous Documents

The Runtime architecture progresses as:

```text id="rts01"
Runtime Philosophy

↓

Runtime Architecture

↓

Runtime Context

↓

Runtime Environment

↓

Runtime Container

↓

Runtime State

↓

Runtime Session

↓

Runtime Pipeline
```

The Runtime State describes operational condition.

The Runtime Session describes operational interaction.

---

# Fundamental Principle

> **Every interaction with the Runtime occurs inside exactly one Runtime Session.**

No request exists without a session.

No workflow executes outside a session.

---

# Definition

A Runtime Session is an isolated execution boundary that groups multiple related operations into one continuous interaction.

The Runtime may contain many Sessions simultaneously.

Each Session remains independent.

---

# Why Runtime Sessions Exist

Without Runtime Sessions:

* conversations cannot continue,
* workflows cannot resume,
* permissions become ambiguous,
* memory becomes mixed,
* users interfere with one another.

Sessions guarantee interaction isolation.

---

# Runtime Session Philosophy

Project BRAHMA follows one immutable rule:

> **The Runtime owns execution. The Session owns continuity.**

Execution may last milliseconds.

A Session may last minutes, hours, or days.

---

# Runtime Session Position

```text id="rts02"
Runtime

↓

Runtime Session

↓

Runtime Context

↓

Execution
```

Contexts exist inside Sessions.

Sessions exist inside the Runtime.

---

# Runtime Session Responsibilities

Every Session provides:

* interaction continuity,
* execution grouping,
* security identity,
* conversational memory,
* workflow persistence,
* resource ownership,
* cancellation boundary.

The Session never performs execution.

---

# Runtime Session Lifecycle

Every Session follows one lifecycle.

```text id="rts03"
Created

↓

Authenticated

↓

Active

↓

Idle

↓

Resumed

↓

Closing

↓

Closed

↓

Archived
```

Sessions never skip lifecycle stages.

---

# Runtime Session States

Each Session exists in one state.

```text id="rts04"
Created

↓

Active

↓

Idle

↓

Paused

↓

Expired

↓

Closed
```

Only one Session state exists at any moment.

---

# Runtime Session Components

Each Session contains:

```text id="rts05"
Runtime Session

│

├── Session ID

├── User Identity

├── Security Context

├── Runtime Contexts

├── Active Workflows

├── Active Agents

├── Session Memory

├── Session Metadata

├── Session Policies

└── Session Lifetime
```

Each component owns one responsibility.

---

# Session Identity

Every Session possesses:

* Session ID
* Creation Time
* Session Owner
* Session Type

Identity remains immutable.

---

# Session Types

Project BRAHMA supports multiple Session types.

Examples:

```text id="rts06"
User Session

API Session

Workflow Session

Research Session

Background Session

System Session

Agent Collaboration Session
```

Every Session follows the same architectural rules.

---

# Session Security

Each Session owns one Security Context.

Examples include:

* authenticated user,
* service account,
* administrator,
* autonomous agent.

Permissions remain Session-scoped.

---

# Runtime Contexts Inside a Session

One Session may contain multiple Runtime Contexts.

Example:

```text id="rts07"
Session

│

├── Context 1

├── Context 2

├── Context 3

└── Context 4
```

Contexts are temporary.

Sessions persist longer.

---

# Workflow Association

Sessions may contain multiple workflows.

Example:

```text id="rts08"
Session

↓

Research Workflow

↓

Investment Workflow

↓

Planning Workflow
```

Workflows remain independent while sharing Session continuity.

---

# Agent Association

Multiple agents may collaborate inside one Session.

Example:

```text id="rts09"
Session

↓

Planner Agent

↓

Research Agent

↓

Coding Agent

↓

Review Agent
```

Agents communicate through the Runtime.

---

# Session Memory

Session Memory stores temporary knowledge.

Examples:

* conversation history,
* temporary variables,
* intermediate workflow results,
* user preferences during the session.

Long-term Memory is managed separately.

---

# Session Metadata

Metadata may include:

```text id="rts10"
Language

Time Zone

Client

Region

Device

Project

Experiment
```

Metadata remains descriptive.

---

# Session Policies

Policies govern Session behavior.

Examples:

* timeout,
* inactivity period,
* resource limits,
* execution quotas,
* security restrictions.

Policies remain configurable.

---

# Session Lifetime

Session lifetime differs from execution lifetime.

Example:

```text id="rts11"
Session

↓

Request 1

↓

Request 2

↓

Workflow

↓

Agent

↓

Request 3
```

Many executions occur within one Session.

---

# Session Isolation

Sessions remain completely isolated.

Isolation includes:

* memory,
* permissions,
* workflows,
* variables,
* execution state.

One Session cannot access another without explicit authorization.

---

# Session Recovery

Sessions may survive interruptions.

Example:

```text id="rts12"
Active

↓

Disconnect

↓

Persist

↓

Reconnect

↓

Resume
```

Recovery preserves continuity.

---

# Runtime State Integration

Runtime State tracks Session state.

Examples:

* Active
* Idle
* Expired
* Closed

State and Session remain synchronized.

---

# Event Integration

Every Session publishes lifecycle events.

Examples:

* Session Created
* Session Authenticated
* Session Resumed
* Session Expired
* Session Closed

Events travel through the Event Bus.

---

# Registry Integration

Active Sessions may register temporary Runtime resources.

Registration automatically disappears when the Session ends.

---

# Security Integration

Every Session is protected by Runtime Security.

Security validates:

* authentication,
* authorization,
* session ownership,
* session expiration.

---

# Observability Integration

Every Session generates telemetry.

Examples:

* duration,
* request count,
* workflow count,
* agent activity,
* resource consumption.

Session analytics improve Runtime understanding.

---

# Failure Handling

If a Session fails:

* active executions terminate safely,
* state is preserved when possible,
* memory is persisted according to policy,
* recovery may be attempted.

Failure remains isolated.

---

# Runtime Session Constraints

A Runtime Session must never:

* execute business logic,
* resolve dependencies,
* schedule execution,
* bypass security,
* own global Runtime state.

Its responsibility is interaction continuity.

---

# Architectural Guarantees

Every Runtime Session guarantees:

* interaction isolation,
* execution continuity,
* security consistency,
* workflow persistence,
* deterministic lifecycle,
* Runtime compatibility.

---

# Relationship with Future Components

The Runtime Session interacts with:

```text id="rts13"
Runtime

Contexts

Memory

Agents

Workflows

Security

Observability

Lifecycle Manager
```

Sessions form the interaction boundary for every Runtime subsystem.

---

# Long-Term Vision

Project BRAHMA Runtime Sessions should eventually support:

* distributed sessions,
* cross-device continuation,
* collaborative multi-user sessions,
* persistent AI research sessions,
* autonomous laboratory sessions,
* long-lived scientific execution sessions.

Regardless of deployment model, interaction continuity remains governed by the Session.

---

# Final Principle

Requests are temporary.

Executions are temporary.

Contexts are temporary.

The Session provides continuity across all of them.

Project BRAHMA therefore defines the Runtime Session as the constitutional interaction boundary that preserves identity, continuity, security, and isolation throughout the lifetime of every Runtime interaction.

---

*"Execution performs work.

The Session preserves the journey."*

**Project BRAHMA**
**Core Runtime Session**

---

# Runtime Lease Authentication and Revocation (2026-12-06)

The Runtime Session architecture now has a first implementation of a
cryptographically verified session lease registry in
`ENGINEERING/CORE/IMPLEMENTATION/runtime_session_registry.py`.

A session UUID is an identifier, not authentication. Admission to the trusted
session registry requires a `RuntimeSessionLease` signed by the configured
trusted control-plane issuer. The Runtime verifies the signature with an
injected public-key verifier; the signing private key must remain outside the
Runtime process.

The lease binds:
- issuer,
- immutable session ID,
- authenticated Principal ID,
- issue time,
- expiry time.

The registry rejects untrusted issuers, invalid signatures, future-issued or
expired leases, leases exceeding the configured maximum lifetime, and duplicate
session IDs. `assert_active()` checks exact session/Principal binding. Expiry
is persisted as `EXPIRED`; explicit revocation is persisted as `REVOKED` and
cannot be reversed through the registry API.

The SQLite registry provides durable local state for processes sharing the
same trusted database. It is not distributed consensus, and it does not yet
provide remote lease renewal, control-plane availability monitoring, key
rotation orchestration, or atomic enforcement at every Runtime execution
boundary. The authenticated OrchestrationCoordinator currently requires a session
registry when created through `from_runtime_context()`. It validates the
session/Principal binding during coordinator construction, revalidates the
lease and SAEL authorization before each agent task, and installs a
cooperative authority check into the task context. The task context checks
authority before agent execution and again after the agent returns; agents
that call cooperative checkpoints can detect revocation while running.
The coordinator also binds durable task records to the Runtime session and
Principal when a task state store is configured.

This integration protects the coordinator-managed agent execution path; it
does not prove that every Runtime subsystem, direct agent invocation, device
side effect, or non-cooperative long-running operation is protected. A
post-return check can prevent a revoked task from being reported successful,
but cannot undo side effects already performed. Keep these boundaries explicit
until the remaining Runtime entry points are audited and integrated.

Focused tests:
```bash
python -m unittest -v ENGINEERING.CORE.IMPLEMENTATION.test_runtime_session_registry
```

## Durable session lifecycle audit trail (2026-12-06)

The signed Runtime Session Registry now records registration, expiry, and
revocation in `runtime_session_events`. Lifecycle state mutation and its audit
event are committed in the same SQLite transaction. Events retain the session
and Principal IDs, event timestamp, lease digest, and revocation reason when
applicable. `list_events(session_id=...)` returns the ordered local history.

SQLite triggers reject UPDATE and DELETE statements against the event
table, including ordinary writes made outside the registry API. This is
defense-in-depth against accidental mutation, not tamper-proof storage: a
database administrator can remove triggers or modify the database file.
Deployments that need stronger audit integrity must export events to a
separately controlled, append-only audit sink and protect the SQLite file with
appropriate OS access controls. Expiry is recorded on the first active-state
check after the lease's expiry time, not by a background timer.

### Audit concurrency and schema-upgrade checks

Regression tests cover recreation of the audit table and immutability triggers
when absent, and concurrent revocation attempts producing one successful state
transition and one revocation event. Concurrent expired-session checks are also
covered: callers observe the session as inactive while exactly one expiry event
is persisted. These tests validate local SQLite
behavior; they do not establish distributed coordination across independent
database files or hosts. Revocation explicitly rolls back its state transition
if the corresponding audit insert fails; a regression test injects that failure
and checks that the session remains ACTIVE and no revocation event is written.
Expiry follows the same atomicity rule: if its audit insert fails, the state
transition rolls back and the exception propagates. A regression test verifies
that the session remains ACTIVE and no expiry event is recorded.

### Registration audit atomicity

Registration inserts the ACTIVE session record and its `SESSION_REGISTERED` audit event
inside one SQLite transaction. If the audit insert fails, the transaction rolls back
and the session record is not admitted. A regression test injects an audit-insert
failure and verifies that neither the session row nor a registration event remains.

### Registration error classification

A duplicate session ID is translated to a domain-level `ValueError`. Other SQLite
integrity failures—including an audit-trigger failure—are rolled back and re-raised
without being mislabeled as duplicate registration. This preserves actionable
failure information for callers while keeping the admission transaction atomic.

### Clock input validation

The injected Runtime Session clock is now required to return an integer Unix timestamp.
Boolean and floating-point values are rejected rather than silently coerced, preventing
ambiguous expiry comparisons and malformed audit timestamps. Registration, active-state
checks, and revocation all use the same validated clock boundary; focused regression
coverage exercises invalid clock outputs.

### Validated clock at the active-session checkpoint

The Runtime Session Registry routes `is_active()` through the same
`_current_time()` validator used by registration and revocation. Boolean and
floating-point clock values are rejected rather than coerced or silently
accepted. This keeps lease-expiry decisions consistent at the session
checkpoint. Regression coverage verifies invalid clock values are rejected
by registration, active-session checks, and revocation.

### Revocation clock validation

`revoke()` now validates the injected clock once at the beginning of every
revocation attempt, before opening the transaction. This includes no-op
attempts for unknown or already-finalized sessions. Invalid boolean or
non-integer timestamps therefore cannot be silently bypassed merely because
the target session does not transition. The validated timestamp is reused for
the revocation audit event, keeping the decision and event time consistent.
A regression test covers an unknown-session no-op with an invalid clock.

### Concurrent expiry and operator revocation

A regression test now races an expiry check against an operator revocation
after the lease has expired. SQLite's immediate write transaction serializes
the competing state transitions. The invariant is that the session ends in
one terminal state (`EXPIRED` or `REVOKED`) and the lifecycle audit contains
exactly one terminal event; it must never record both transitions for the
same active lease. Which transition wins is intentionally determined by
transaction order and is not promised to be deterministic.
