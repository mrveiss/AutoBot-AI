---
type: security
scope: knowledge
issue: 19144
---
The direct accelerated search applies the research quarantine in its store query and serves only hits it could check, and cached claim verdicts no longer outlive a knowledge write. A read that includes quarantined facts is served only once its audit entry is committed; the system's own scheduled backup is the exception, and logs a warning if its entry is lost. Reverting a fact to an earlier version is an ordinary update of its content and descriptive metadata: who may see it, its category, its quarantine state and its review status stay as they are.
