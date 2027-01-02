---
type: perf
scope: ci
issue: 23051
---
Two tests no longer keep whole-repository parse trees or every read of a file in memory, so a CI test worker grows far less while it runs them.
