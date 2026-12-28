---
type: fix
scope: frontend
issue: 21142
---
The workflow runner shows a workflow that has not started as waiting and no longer as running. When a start was accepted but its status could not be read, the runner offers Cancel and no second Start, and Refresh reads the open workflow as well as the list.
