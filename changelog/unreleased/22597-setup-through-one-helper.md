---
type: refactor
scope: backend
issue: 22597
---
Most one-time setups of shared clients, caches, engines and stores now go through the common single-flight helpers: concurrent first callers wait for one setup, and a caller that is cancelled no longer stops it for the others.
