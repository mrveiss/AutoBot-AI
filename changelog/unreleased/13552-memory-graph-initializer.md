---
type: fix
scope: infrastructure
issue: 13552
---
The memory graph initializer now creates the indexes the backend reads, through the backend's own code; its `--migrate` option is off (#13840). Documents an older version seeded under `memory:graph:*` are left where they are.
