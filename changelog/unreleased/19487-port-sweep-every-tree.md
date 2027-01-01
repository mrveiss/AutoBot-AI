---
type: fix
scope: ssot
issue: 19487
---
The service-port guard now reads every tree, repository-root scripts, unit files and environment files. The SLM console takes the new NPU worker's default port from the generated port constants instead of writing it three times.
