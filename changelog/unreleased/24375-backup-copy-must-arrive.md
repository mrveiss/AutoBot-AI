---
type: fix
scope: slm
issue: 24375
---
A backup is shown as completed only when its file is on the server and equals the original; a failed or damaged copy is shown as failed, with the reason. An older backup without a file on the server says so in the list, when it is checked and when it is restored, and no longer counts as one of the backups to keep. A backup in an earlier storage directory can still be checked, restored and deleted.
