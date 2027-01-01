---
type: fix
scope: backend
issue: 19898
---
Stopping a process group that survives SIGKILL is no longer reported as a success. The startup coordinator keeps the record of what is still running, refuses to start a second copy, and `--stop` now stops the recorded components.
