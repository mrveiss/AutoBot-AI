---
type: fix
scope: slm
issue: 24367
---
A Redis restore that fails no longer leaves Redis switched off: the backup is checked and copied while Redis still runs, and after any later failure Redis is started again on the data it had. Redis saves that data right before it is stopped, and the restore is refused when it can't. A restore is also refused when Redis uses an append-only file, which it would load instead of the restored data, and on a replica, which would take its master's data again. A backup that is being restored is neither deleted nor pruned, and a second restore to the same node is refused.
