---
type: refactor
scope: backend
issue: 24122
---
The long-running operation routes are written once, in the module that is served. Each of them asks for a login, and the operation manager builds no routes of its own.
