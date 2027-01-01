---
type: fix
scope: backend
issue: 24142
---
A knowledge backup or export fails when the facts cannot be read; before, it was written with 0 facts and reported as made. A daily backup that failed is made again after 15 minutes (`AUTOBOT_BACKUP_RETRY_SECONDS`) instead of the next night.
