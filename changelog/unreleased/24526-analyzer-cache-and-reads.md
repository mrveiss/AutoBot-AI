---
type: refactor
scope: code-analysis
issue: 24526
---
The code analyzers share one Redis result cache and one file reader. Source files are read off the event loop, and a Redis fault is warned about once per run.
