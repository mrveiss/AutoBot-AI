---
type: feat
scope: security
issue: 22004
---
The database itself now refuses to change or delete stored audit log entries. The protection comes with a migration and switches itself on after a complete check of the audit log has come out clean. Deleting a user or an organisation still works, and so does restoring a whole backup. Rolling the migration back leaves the protection on. The database role that owns the tables can still remove it; the next complete check that comes out clean then records which part is missing. The SLM's own database gets the same triggers, but they are not switched on there yet.
