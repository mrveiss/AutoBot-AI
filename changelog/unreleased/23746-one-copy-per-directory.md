---
type: fix
scope: slm
issue: 23746
---
An update no longer restarts a service, takes a snapshot or starts a second copy while an earlier copy is still writing the same directory, and a stalled transfer ends by itself. The steps say "rolled back" only when the earlier files were restored. The interpreter install is stopped at its time limit, and the file that permits it is now accepted by sudo.
