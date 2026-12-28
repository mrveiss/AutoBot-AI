---
type: security
scope: backend
issue: 23177
---
An integration secret is used only for the host it was saved for. A CI/CD secret must name that host in `allowed_host` (a name without a scheme means https); until it does, the CI/CD routes refuse it with a message saying so.
