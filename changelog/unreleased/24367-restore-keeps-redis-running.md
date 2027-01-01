---
type: fix
scope: slm
issue: 24367
---
A Redis restore that fails no longer leaves Redis switched off: the backup is checked and copied while Redis still runs, and after any later failure Redis is started again on the data it had. A restore is refused when Redis uses an append-only file, which it would load instead of the restored data. A backup that is being restored is neither deleted nor pruned, and a second restore to the same node is refused.
