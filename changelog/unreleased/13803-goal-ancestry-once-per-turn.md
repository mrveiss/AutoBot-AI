---
type: perf
scope: backend
issue: 13803
---
A chat turn of a session bound to a work item now reads the binding once and the goal chain in one query, reuses the chain for a short time, and warns once, not every turn, while the lookup keeps failing.
