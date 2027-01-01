---
type: fix
scope: backend
issue: 24183
---
A source of a knowledge connector that changes after a run that ended early is read again by the next run. Before, it kept its old text until it changed once more.
