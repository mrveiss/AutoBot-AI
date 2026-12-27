---
type: fix
scope: backend
issue: 23835
---
The project state report counts API calls, server errors and user interactions again. The counters were never written to Redis, so the figures were zero.
