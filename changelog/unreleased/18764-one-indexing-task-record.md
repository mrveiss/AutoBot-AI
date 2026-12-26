---
type: fixed
scope: codebase-analytics
issue: 18764
---
`/index/current`, `/stats` and `/index/status/{id}` now read the same shared task record, so a running index shows its real progress everywhere and an ended one is reported with its status and error. A finished task's record can no longer be rewritten, and a crashed or cancelled run keeps its progress and start time. A run that stopped reporting (`abandoned`) is reported as ended by all three routes.
