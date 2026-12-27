---
type: fix
scope: backend
issue: 23835
---
The project state report shows real API call and server error figures. Their counters were never written to Redis, so they stayed at zero.
