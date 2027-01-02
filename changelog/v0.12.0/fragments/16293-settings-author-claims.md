---
type: fix
scope: backend
issue: 16293
---
A settings change by a session without a username is recorded by its user id, never as the internal service.
