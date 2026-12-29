---
type: fix
scope: backend
issue: 24122
---
Progress of a long-running operation, and how it ended, is now sent to the open progress sockets of that operation. A socket that stops reading does not slow the operation down.
