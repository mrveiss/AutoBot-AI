---
type: fix
scope: backend
issue: 24470
pr: 0000
breaking: false
---
The chat's `/secrets` commands now follow the Secrets page: they need a signed-in administrator and go through the same routes, with the same rate limit, ownership, audit records and delete rule. The chat history and logs keep a typed secret value masked, and no model sees the command.
