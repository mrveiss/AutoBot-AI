---
type: fix
scope: slm
issue: 23746
---
While a copy that the SLM started is still writing a directory, an update takes no snapshot of it, starts no second copy into it and waits before it restarts a service from it. A copy that passes the limit is stopped first; if it cannot be stopped, the restart goes on and the steps say so. A stalled transfer ends by itself. The steps say "rolled back" only when the earlier files were restored. The interpreter install is stopped at its time limit, and the file that permits it is now accepted by sudo.
