---
type: security
scope: data-storage
issue: 23984
---
A bulk cleanup of stored files or old backup folders is written to the audit trail before anything is removed and again when it is done; without the first record it is refused. Files attached to chats can no longer be removed in bulk: like every other deleted attachment, they go only after an approval.
