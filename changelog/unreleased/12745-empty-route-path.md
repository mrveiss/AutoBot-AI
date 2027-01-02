---
type: fix
scope: analytics
issue: 12745
---
Codebase analytics lists routes declared with an empty path, and gives a route of an included router every parent router's prefix, so calls to these routes are no longer reported as missing endpoints. A file with several routers gives each route its own router's prefix, and "/api" counts as already present only as a whole path segment.
