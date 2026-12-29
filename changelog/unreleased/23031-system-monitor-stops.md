---
type: fix
scope: backend
issue: 23031
---
Stopping system resource monitoring now ends its background loop before returning, instead of leaving it to finish its wait. Starting it again straight away no longer runs two loops.
