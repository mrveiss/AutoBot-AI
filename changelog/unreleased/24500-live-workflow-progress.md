---
type: fix
scope: backend
issue: 24500
breaking: false
---
The workflow automation service now publishes step and end events for its workflows on `workflow:{id}`, so the automation dashboard can follow a run. The channel of such a workflow is readable by the same people as its status: its owner or an administrator. An error raised after a step finished no longer marks that step failed, and a socket sign-in keeps the token's subject.

The workflow builder now receives the automation service's notices (a step waiting for confirmation, a rejection, a failure, completion, pause, resume, a plan to approve) over its session connection. Only the workflow's owner or an administrator gets them, and a notice carries no command output or error text. (#24505)
