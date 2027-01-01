---
type: fix
scope: frontend
issue: 21143
---
The org chart offers contact delete and agent pause, resume, terminate and heartbeat only to an owner or admin of the company, which is what the server accepts. A platform administrator with no membership is no longer offered actions that were refused.
The org chart's notice that your permissions could not be read has a Retry. A failed org chart request no longer hides the CEO controls or the list of members.
The assignee list is loaded again after a partial failure, and says it may be incomplete.
