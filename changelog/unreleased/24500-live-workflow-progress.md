---
type: fix
scope: backend
issue: 24500
breaking: false
---
The workflow automation service now publishes step and end events for its workflows on `workflow:{id}`, so the automation dashboard can follow a run. The channel of such a workflow is readable by the same people as its status: its owner or an administrator. An error raised after a step finished no longer marks that step failed, and a socket sign-in keeps the token's subject.
