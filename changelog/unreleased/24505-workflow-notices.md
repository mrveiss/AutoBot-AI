---
type: fix
scope: backend
issue: 24505
breaking: false
---
The workflow builder now receives the automation service's notices (a step waiting for confirmation, a rejection, a failure, completion, pause, resume, a plan to approve) over its session connection. Only the workflow's owner or an administrator gets them, and a notice carries no command output or error text.
