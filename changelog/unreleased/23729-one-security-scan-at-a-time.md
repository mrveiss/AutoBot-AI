---
type: fix
scope: code-intelligence
issue: 23729
---
Reading the security score while a scan is queued or running no longer queues another one, and a failed scan is reported instead of being started again by each read.
