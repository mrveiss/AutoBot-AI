---
type: fix
scope: backup
issue: 24151
---
The node backup (`backup-node-data.yml`) holds the transcriber's database, taken with SQLite's backup API, and its recordings, from the store the backend uses and any other place that still has one; before, it left out the current store and its recordings. A copy that fails, or that holds less than the backup before it, marks the backup and fails the run. Before anything is written, a run is refused when the parts copied without compression cannot fit, and warns when the uncompressed estimate of all parts does not fit. Retention now removes an old folder only when at least `backup_keep_complete` (default 2) newer complete backups of that node exist. `verify-backup-restore.yml` reports row counts and missing recordings and fails on a backup whose PostgreSQL or Redis dump failed and on one without a transcriber part unless `allow_no_transcriber_part` is set. The new `restore-transcriber-store` playbook puts back what was lost and never overwrites data. `ansible/utils/backup.sh` is documented as a hand-run tool. Backups made before this do not hold the current store.
