---
type: fix
scope: backend
issue: 19898
---
Stopping a process group that survives SIGKILL is no longer reported as a success. The startup coordinator keeps the record of what may still be running, refuses to start a second copy, and `--stop` now stops the recorded components it can tell are its own and reports the others. Records written before this update are never stopped automatically: check what they name once and stop it by hand.
