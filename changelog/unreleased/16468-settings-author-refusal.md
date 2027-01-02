---
type: fix
scope: backend
issue: 16468
---
A settings request from an admin session with no identity claim at all is refused instead of being recorded as the internal service.
