---
type: refactor
scope: core
issue: 19730
---
Twelve names that looked like shared settings but mean something else are renamed, for example `SprintStatus.CLOSED` to `SPRINT_CLOSED`. Stored values, environment variables and manifest keys are unchanged, and the guard no longer records any exempt assignment.
