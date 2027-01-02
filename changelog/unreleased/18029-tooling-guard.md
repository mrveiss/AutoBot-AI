---
type: fix
scope: tooling
issue: 18029
---
The pre-push hook prints the Python interpreter and version it is about to use. When no suitable interpreter exists, the message lists every place searched and how to fix it.
