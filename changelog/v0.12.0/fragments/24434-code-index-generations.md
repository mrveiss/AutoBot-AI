---
type: fix
scope: backend
issue: 24434
---
A full codebase analysis now writes each source into a new collection and switches to it only when the run
completed, so repeated analyses no longer slow down on deleted entries. A failed run leaves the last complete
result in place. The old shared collection stays until its removal is approved.
