---
type: fix
scope: slm
issue: 24076
---
A role that is assigned to a node, or removed from it, while a deployment runs there stays that way: the deployment changes only its own roles. Two deployments to the same node run one after the other. Undoing a deployment keeps the roles that the node had before it, those that a later run there needs, and those that somebody has assigned to it since. A blue-green deployment that is rolled back by hand while it still runs is undone once, and a clean-up that fails is named on the deployment.
