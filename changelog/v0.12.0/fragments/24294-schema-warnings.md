---
type: fix
scope: backend
issue: 24294
---
A connector source stored with a metadata warning gets its checkpoint. The warning is listed apart from the errors, and a run with warnings only is a success.
