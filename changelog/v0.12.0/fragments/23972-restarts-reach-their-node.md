---
type: fix
scope: slm
issue: 23972
---
The SLM's automatic restarts reach a node whose host name differs from its node ID. They were sent to a name that is not in the inventory, so nothing was restarted.
