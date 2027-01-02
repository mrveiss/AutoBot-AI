---
type: fix
scope: slm
issue: 14383
---
Several unreachable nodes no longer hold up health checks, rollbacks and role checks for the whole fleet. Each round of automatic restarts now stops starting new ones after a set time (`AUTOBOT_REMEDIATION_PASS_BUDGET_S`, 120 seconds by default), and the rest wait for the next round, longest waiting first. In a large outage a node now also reaches the limit that asks for a person, and one failing check no longer skips the others.
