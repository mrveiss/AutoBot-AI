---
type: fix
scope: backend
issue: 24082
---
With several backend workers, one of them makes the daily knowledge backup; before, each worker wrote it into the same file. The backup status is the same from every worker and is kept when the backend restarts. Two backups never share a file.
