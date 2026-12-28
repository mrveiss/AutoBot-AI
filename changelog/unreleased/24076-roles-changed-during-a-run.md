---
type: fix
scope: slm
issue: 24076
---
A role that is assigned to a node, or removed from it, while a deployment runs there stays that way: the deployment changes only its own roles. Two deployments to the same node run one after the other.
