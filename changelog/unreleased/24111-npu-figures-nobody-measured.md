---
type: fix
scope: monitoring
issue: 24111
---
NPU figures the worker did not report are shown as not reported. They were filled in with made-up defaults, such as a 5.42x speedup, and alerts, the performance score and the exported metrics used them.
