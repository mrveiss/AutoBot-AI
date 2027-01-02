---
type: fix
scope: services
issue: 24221
---
GET /vms/status answers from the SLM node registry with the state each node reports, and 503 when the registry cannot be read.
