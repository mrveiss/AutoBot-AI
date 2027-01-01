---
type: fix
scope: backend
issue: 24470
breaking: false
---
The chat's `/secrets` commands and the Secrets page share one implementation: the same administrator check, rate limit, ownership, audit records and delete rule. In the chat, a typed value is saved as typed and the history holds it masked.
