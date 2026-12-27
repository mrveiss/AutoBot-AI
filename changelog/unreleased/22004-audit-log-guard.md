---
type: feat
scope: security
issue: 22004
---
The database itself now refuses to change or delete stored audit log entries. The protection comes with a migration and takes effect by itself after a complete check of the audit log has come out clean; deleting a user or an organisation still works. The role that owns the tables can still remove the protection. The SLM's own database gets the same triggers, but they are not switched on there yet.
