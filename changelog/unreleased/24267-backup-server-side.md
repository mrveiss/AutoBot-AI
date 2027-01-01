---
type: fix
scope: slm
issue: 24267
---
A pending backup can no longer be deleted while its job may still start (one left pending by a restart still can), and working out a backup's checksum no longer stalls the SLM.
