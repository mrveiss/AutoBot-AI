---
type: fix
scope: slm
issue: 24367
---
A Redis restore that fails no longer leaves Redis switched off: the backup is checked and copied while Redis still runs, and after any later failure Redis is started again on the data it had. Redis saves that data right before it is stopped, and the restore is refused when it can't. A restore is also refused when Redis uses an append-only file, which it would load instead of the restored data, and on a replica, which would take its master's data again. The result says whether Redis runs, on which data, and names every file that is left with what it may hold. A backup that is being restored is neither deleted nor pruned. A restore is refused while another one or a Redis backup of the same node runs, and a Redis backup during a restore is failed with that reason.
