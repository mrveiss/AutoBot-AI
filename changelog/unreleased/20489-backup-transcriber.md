---
type: fix
scope: slm
issue: 20489
---
The full and data backups of `ansible/utils/backup.sh` include the transcriber's recordings and database, from the folders the backend's `.env` file names, readable by their owner only. A database copy that fails SQLite's check is kept aside and the run reports it. Backups grow by the size of the recordings, which are then stored a second time on the backup host.
