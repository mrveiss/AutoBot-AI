---
type: fix
scope: slm
issue: 24427
---
A backup is held while it is deleted or pruned, until its file and entry are gone: a restore asked for meanwhile answers that the backup is being deleted, and a delete that arrives while a restore of it is being accepted is refused. Retention removes one backup at a time, so a database error or a stop leaves at most one entry without its file, and it removes a backup over the count only while that many newer ones are still there. Removing a backup file and creating the storage directory no longer block the server.
