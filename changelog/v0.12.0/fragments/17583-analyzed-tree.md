---
type: fix
scope: backend
issue: 17583
---
The dependency analysis and the architecture report now say which tree they read: its kind (deployed code_source, repository checkout, install or plain directory) and its commit when one is known, never a filesystem path.
