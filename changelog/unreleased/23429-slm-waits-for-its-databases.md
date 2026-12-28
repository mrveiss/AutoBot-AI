---
type: fix
scope: slm
issue: 23429
---
The SLM waits at startup for a database that is still coming up, as the backend does, and stops at once when the password is refused. A problem with AutoBot's own users database is only reported.
