---
type: fix
scope: ci
issue: 15345
---
The informational backend type check no longer stops at once on a duplicate module: mypy now leaves out the link to itself inside the backend folder.
