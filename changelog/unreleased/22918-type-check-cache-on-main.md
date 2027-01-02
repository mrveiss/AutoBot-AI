---
type: perf
scope: ci
issue: 22918
---
The main branch now runs the type check once a day and keeps its incremental cache, which hosted landing stacks can read. A new landing branch could not read the cache another branch had saved.
