---
type: perf
scope: backend
issue: 24129
---
Watching the live log of a process no longer reads the whole log file twice a second, so a large log does not slow the backend down for everyone.
