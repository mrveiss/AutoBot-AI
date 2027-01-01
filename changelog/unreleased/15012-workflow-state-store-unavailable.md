---
type: fix
scope: backend
issue: 15012
---
When Redis is unreachable, a workflow now fails to start with an error that says the workflow state store is unavailable. Before, the log showed only an internal error about a missing object, and the workflow was left marked as started.
