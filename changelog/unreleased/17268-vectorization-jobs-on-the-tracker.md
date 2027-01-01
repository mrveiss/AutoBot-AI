---
type: refactor
scope: knowledge
issue: 17268
---

Vectorization jobs are kept on the one progress tracker. Job records written before the update are no longer read and expire within an hour.
