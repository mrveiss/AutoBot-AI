---
type: fix
scope: backend
issue: 24122
---
A resumed long-running operation now runs instead of staying queued. Cancelling an operation that has already ended leaves it as it is.
