# Project BRAHMA — Security Engineering

Security is a first-class engineering mission of Project BRAHMA.

## Domains

- [AI Defensive Cybersecurity](AI_DEFENSE/README.md): defensive telemetry analysis, threat assessment and governed response research.
- [Kernel Security & Authority Enforcement](../CORE/KERNEL/18_SECURITY_AUTHORITY_ENFORCEMENT.md): authorization and authority boundary for protected Runtime operations.

## Engineering rule

Detection, authorization and response are separate responsibilities. A threat monitor may produce evidence-based assessments and recommendations; it must not grant itself authority or execute disruptive actions. Protected response operations must pass through the Kernel Security & Authority Enforcement Layer and the applicable human/operator approval policy.

All testing must be limited to BRAHMA-owned systems or environments with explicit authorization.
