---
type: refactor
scope: backend
issue: 18180
---
Synchronous commands in the backend now share one runner and one result mapping, and command output keeps bracket text such as "[HEAD]". Code execution and the system task handlers no longer block the server while a command runs.
