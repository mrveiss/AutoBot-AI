---
type: fix
scope: backup
issue: 24204
---
The full and data backups of `ansible/utils/backup.sh` copy the folder the backend really stores its data in, with conversation files, workspaces, the knowledge store and every database; before, they copied a folder that does not exist and reported success. The folders come from the backend's settings, a copy can be read by its owner only, and a missing folder or damaged copy fails the run. The backend's keys are left out on purpose: keep `secrets.key` somewhere else. Backups made with earlier versions do not hold this data.
