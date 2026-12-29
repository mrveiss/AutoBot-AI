---
type: fix
scope: slm
issue: 20489
---
The full and data backups of `ansible/utils/backup.sh` also include the transcriber's recordings and database when the backend's `.env` file places them outside the backend's data folders. Backups grow by the size of the recordings, which are then stored a second time on the backup host.
