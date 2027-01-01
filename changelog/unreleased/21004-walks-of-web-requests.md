---
type: perf
scope: backend
issue: 21004
---
Several file walks behind web requests now use the shared discovery and exclusion rules, read the tree once, and run off the event loop. A tree whose own path contains a skipped name is no longer read as empty.
