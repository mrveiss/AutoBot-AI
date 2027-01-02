---
type: fix
scope: analytics
issue: 12745
---
Codebase analytics lists routes declared with an empty path, so calls to a router's prefix are no longer reported as missing endpoints. A file with several routers gives each route its own router's prefix.
